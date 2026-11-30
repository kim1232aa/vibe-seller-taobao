"""Collect and persist Taobao/Tmall/1688/Douyin item details and records."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser.collect_publish_session import (
    StoreBrowserStartError,
    resolve_action_session,
)
from app.browser.manager import browser_manager
from app.collect_publish_repo import (
    find_collected_item_by_source,
    get_collected_item,
    list_collected_items,
    list_publish_records,
    published_stores_by_collected_ids,
    serialize_collected_detail,
    serialize_collected_summary,
    upsert_collected_item,
)
from app.config import WEB_BROWSER_SLUG
from app.database import get_db
from app.main_3_4.cdp_driver import DEFAULT_CDP_TIMEOUT_MS, CdpSucaiDriver
from app.main_3_4.repository import store_platforms
from app.main_3_4.session_provider import resolve_session_for_store
from app.models.store import Store
from app.models.user import User
from app.taobao_collect import (
    artifacts as collect_artifacts,
    detail as collect_detail,
    douyin_capture,
    models as collect_models,
    product_params as collect_product_params,
    rpa as collect_rpa,
    selection as collect_selection,
)
from app.taobao_collect.collect_service import CollectService
from app.taobao_collect.platforms import collect_douyin_detail
from app.taobao_collect.urls import ItemUrlError, parse_item_url
from app.taobao_publish.upload_gate import UploadCooldown

logger = logging.getLogger(__name__)

collect_router = APIRouter(prefix='/api/collect', tags=['collect'])


class CollectItemRequest(BaseModel):
    """Paste a link, a bare id, or both. Link wins when both are set."""

    url: str | None = None
    item_id: str | None = None
    store_id: str | None = None
    use_mtop: bool = False
    fetch_desc: bool = True


class CollectItemOut(BaseModel):
    record_id: str
    platform: str
    item_id: str
    source_url: str
    canonical_url: str
    store_id: str | None
    store_name: str | None
    collected_at: str
    detail: dict[str, Any]
    published_stores: list[dict[str, Any]]


@collect_router.post('/item', response_model=CollectItemOut)
async def collect_item(
    body: CollectItemRequest = Body(default_factory=CollectItemRequest),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> CollectItemOut:
    """Resolve a link/id, collect full detail, and persist a record."""
    raw = (body.url or body.item_id or '').strip()
    if not raw:
        raise HTTPException(
            status_code=400, detail='请提供商品链接（url）或商品 ID（item_id）'
        )
    try:
        parsed = parse_item_url(raw)
    except ItemUrlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    stores = await _select_candidate_stores(
        db, platform=parsed.platform, store_id=body.store_id
    )
    web_port = (
        browser_manager.get_cdp_port(WEB_BROWSER_SLUG)
        if not stores
        and not body.store_id
        and parsed.platform in ('1688', 'douyin')
        else None
    )
    if (
        not stores
        and web_port is None
        and not (
            parsed.platform == 'douyin' and parsed.extra.get('goods_detail')
        )
    ):
        if parsed.platform == '1688':
            msg = '没有配置可用店铺或浏览器会话，无法打开 1688 页面采集（1688 无需淘宝店铺）'
        elif parsed.platform == 'douyin':
            msg = '没有配置可用店铺或浏览器会话，无法打开抖音页面采集（也可粘贴含 goods_detail 的分享链接）'
        else:
            msg = '没有配置淘宝/天猫店铺，无法打开浏览器采集'
        raise HTTPException(status_code=400, detail=msg)

    service = CollectService()
    target_url = (
        parsed.raw_url
        if parsed.raw_url.startswith(('http://', 'https://'))
        else parsed.canonical_url
    )
    last_error: str | None = None

    for store in stores:
        try:
            opened, cleanup = await _open_collect_session(
                store,
                platform=parsed.platform,
                route_url=target_url,
                db=db,
                store_selected=bool(body.store_id),
            )
        except StoreBrowserStartError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if opened is None or opened.driver is None:
            last_error = f'店铺 {store.name} 没有可用的浏览器会话'
            continue
        try:
            page = _page_from_driver(opened.driver)
            if page is None:
                last_error = f'店铺 {store.name} 的会话没有可用的页面'
                continue
            cookies = await _cookies_from_driver(opened.driver)
            if body.use_mtop and parsed.platform in ('taobao', 'tmall'):
                try:
                    data = await service.detail_via_mtop(
                        parsed.item_id, cookies or {}
                    )
                except collect_detail.DetailError as exc:
                    logger.info(
                        'mtop collect fell back to page detail for %s via %s: %s',
                        parsed.item_id,
                        store.name,
                        exc,
                    )
                    outcome = await service.detail(
                        page,
                        parsed.item_id,
                        platform=parsed.platform,
                        source_url=target_url,
                        cookies=cookies,
                        fetch_desc=body.fetch_desc,
                    )
                    if not outcome.ok or not isinstance(outcome.detail, dict):
                        last_error = outcome.error or str(exc)
                        continue
                    data = outcome.detail
            else:
                outcome = await service.detail(
                    page,
                    parsed.item_id,
                    platform=parsed.platform,
                    source_url=target_url,
                    cookies=cookies,
                    fetch_desc=body.fetch_desc,
                )
                if not outcome.ok or not isinstance(outcome.detail, dict):
                    last_error = outcome.error or f'采集失败 ({outcome.kind})'
                    continue
                data = outcome.detail
            return await _persist_and_respond(
                db,
                platform=parsed.platform,
                item_id=parsed.item_id,
                source_url=target_url,
                canonical_url=parsed.canonical_url,
                detail_data=data,
                store=store,
            )
        except UploadCooldown as exc:
            raise HTTPException(
                status_code=429,
                detail=f'采集频率受限，冷却中（约 {exc.remaining_s:.0f}s）：{exc}',
            ) from exc
        except collect_detail.DetailError as exc:
            last_error = str(exc)
            logger.info('collect via %s failed: %s', store.name, exc)
        except Exception as exc:
            last_error = f'{type(exc).__name__}: {exc}'
            logger.info('collect via %s failed: %s', store.name, last_error)
        finally:
            if cleanup is not None:
                await cleanup()

    if web_port is not None:
        opened, cleanup = await _open_direct_cdp_session(
            web_port,
            label='web',
            platform=parsed.platform,
            route_url=target_url,
        )
        if opened is not None and opened.driver is not None:
            try:
                page = _page_from_driver(opened.driver)
                cookies = await _cookies_from_driver(opened.driver)
                outcome = await service.detail(
                    page,
                    parsed.item_id,
                    platform=parsed.platform,
                    source_url=target_url,
                    cookies=cookies,
                    fetch_desc=body.fetch_desc,
                )
                if outcome.ok and isinstance(outcome.detail, dict):
                    return await _persist_and_respond(
                        db,
                        platform=parsed.platform,
                        item_id=parsed.item_id,
                        source_url=target_url,
                        canonical_url=parsed.canonical_url,
                        detail_data=outcome.detail,
                        store=None,
                    )
                last_error = outcome.error or f'采集失败 ({outcome.kind})'
            finally:
                if cleanup is not None:
                    await cleanup()

    if parsed.platform == 'douyin' and parsed.extra.get('goods_detail'):
        data = await collect_douyin_detail(
            '', parsed.item_id, source_url=target_url
        )
        return await _persist_and_respond(
            db,
            platform=parsed.platform,
            item_id=parsed.item_id,
            source_url=target_url,
            canonical_url=parsed.canonical_url,
            detail_data=data,
            store=None,
        )

    raise HTTPException(
        status_code=502,
        detail=last_error or '采集失败：没有可用的浏览器会话',
    )


@collect_router.get('/records')
async def list_collect_records(
    q: str | None = Query(None),
    platform: str | None = Query(None),
    store_id: str | None = Query(None),
    published_store_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List persisted collected items along with published-store badges."""
    items, total = await list_collected_items(
        db,
        q=q,
        platform=platform,
        store_id=store_id,
        published_store_id=published_store_id,
        limit=limit,
        offset=offset,
    )
    pub_map = await published_stores_by_collected_ids(db, items)
    return {
        'total': total,
        'limit': limit,
        'offset': offset,
        'items': [
            serialize_collected_summary(it, pub_map.get(it.id, []))
            for it in items
        ],
    }


@collect_router.get('/records/{record_id}')
async def get_collect_record(
    record_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Fetch one persisted collected item with full detail & publish logs."""
    item = await get_collected_item(db, record_id)
    if item is None:
        raise HTTPException(status_code=404, detail='采集记录不存在')
    pub_map = await published_stores_by_collected_ids(db, [item])
    records = await list_publish_records(db, collected_item_id=item.id)
    return serialize_collected_detail(item, pub_map.get(item.id, []), records)


@collect_router.get('/by-url')
async def get_collect_record_by_url(
    url: str = Query(..., min_length=1),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Look up a collected item and its published stores by source URL/ID."""
    platform: str | None = None
    item_id: str | None = None
    lookup_url = url.strip()
    try:
        parsed = parse_item_url(lookup_url)
        platform = parsed.platform
        item_id = parsed.item_id
        lookup_url = parsed.canonical_url
    except ItemUrlError:
        pass
    item = await find_collected_item_by_source(
        db, platform=platform, item_id=item_id, url=lookup_url
    )
    if item is None and lookup_url != url.strip():
        item = await find_collected_item_by_source(db, url=url.strip())
    if item is None:
        raise HTTPException(status_code=404, detail='该链接暂无采集记录')
    pub_map = await published_stores_by_collected_ids(db, [item])
    records = await list_publish_records(
        db,
        collected_item_id=item.id,
        source_item_id=item.item_id,
        source_platform=item.platform,
    )
    return serialize_collected_detail(item, pub_map.get(item.id, []), records)


async def _persist_and_respond(
    db: AsyncSession,
    *,
    platform: str,
    item_id: str,
    source_url: str,
    canonical_url: str,
    detail_data: dict[str, Any],
    store: Store | None,
) -> CollectItemOut:
    record = await upsert_collected_item(
        db,
        platform=platform,
        item_id=item_id,
        source_url=source_url,
        canonical_url=canonical_url,
        detail=detail_data,
        collect_store_id=store.id if store else None,
        collect_store_name=store.name if store else None,
    )
    pub_map = await published_stores_by_collected_ids(db, [record])
    return CollectItemOut(
        record_id=record.id,
        platform=record.platform,
        item_id=record.item_id,
        source_url=record.source_url,
        canonical_url=record.canonical_url,
        store_id=record.collect_store_id,
        store_name=record.collect_store_name,
        collected_at=record.collected_at,
        detail=serialize_collected_detail(record, pub_map.get(record.id, []))['detail'],
        published_stores=pub_map.get(record.id, []),
    )


async def _select_candidate_stores(
    db: AsyncSession, *, platform: str, store_id: str | None
) -> list[Store]:
    if store_id:
        row = await db.get(Store, store_id)
        if row is None:
            raise HTTPException(status_code=404, detail='指定店铺不存在')
        return [row]
    all_stores = list((await db.execute(select(Store))).scalars())
    preferred: list[Store] = []
    taobao_tmall: list[Store] = []
    others: list[Store] = []
    for st in all_stores:
        plats = set(store_platforms(st))
        if platform == '1688' and (plats & {'1688', 'ali1688'}):
            preferred.append(st)
        elif platform == 'douyin' and (plats & {'douyin', 'jinritemai'}):
            preferred.append(st)
        elif platform in ('taobao', 'tmall') and (plats & {'taobao', 'tmall'}):
            preferred.append(st)
        if plats & {'taobao', 'tmall'}:
            taobao_tmall.append(st)
        else:
            others.append(st)
    ordered = preferred + taobao_tmall
    if platform in ('1688', 'douyin'):
        ordered = ordered + others
    seen: set[str] = set()
    out: list[Store] = []
    for st in ordered:
        if st.id not in seen:
            seen.add(st.id)
            out.append(st)
    return out


async def _open_direct_cdp_session(
    port: int,
    *,
    label: str,
    platform: str,
    route_url: str | None,
) -> tuple[Any, Any]:
    driver = None
    capture = None
    try:
        driver = await CdpSucaiDriver.connect(
            cdp_port=port, timeout_ms=DEFAULT_CDP_TIMEOUT_MS
        )
        if platform == 'douyin':
            capture = douyin_capture.DouyinPackCapture().attach(driver.page)
        if route_url:
            await driver.open_page(route_url)
    except Exception as exc:
        if capture is not None:
            capture.detach()
        if driver is not None:
            try:
                await driver.close()
            except Exception:
                pass
        logger.info(
            'collect CDP open failed for %s (%s): %s', label, platform, exc
        )
        return None, None

    async def _cleanup() -> None:
        if capture is not None:
            capture.detach()
        await driver.close()

    return type('_Opened', (), {'driver': driver})(), _cleanup


async def _open_collect_session(
    store: Store,
    *,
    platform: str,
    route_url: str,
    db: AsyncSession | None = None,
    store_selected: bool = False,
) -> tuple[Any, Any]:
    """Open a browser session for collection.

    Taobao/Tmall use ``resolve_session_for_store`` (Qianniu login verified).
    Only an explicitly selected Taobao/Tmall store may be started here; a
    store bound to an external browser is never replaced by a managed one.
    1688/Douyin must NOT be blocked by Taobao seller cookie checks: connect
    directly over CDP when a port exists, else fall back cleanly.
    """
    if platform in ('taobao', 'tmall'):
        if not store_selected:
            return await resolve_session_for_store(store, route_url=route_url)
        return await resolve_action_session(
            store,
            route_url=route_url,
            resolver=resolve_session_for_store,
            start_db=db,
        )
    await browser_manager.refresh_external_session(store)
    port = browser_manager.get_cdp_port(store.id)
    if port is None:
        return await resolve_session_for_store(store, route_url=route_url)
    return await _open_direct_cdp_session(
        port, label=store.name, platform=platform, route_url=route_url
    )


class CollectRecipeRunRequest(BaseModel):
    """Run (or dry-run compile) a declarative collection recipe."""

    recipe_id: str
    store_id: str | None = None
    start: str | None = None
    end: str | None = None
    params: dict[str, Any] | None = None
    auto_params: bool = True
    product_id_limit: int = 10
    run_id: str | None = None
    timeout_ms: int = 120_000
    dry_run: bool = False
    recipes_dir: str | None = None


@collect_router.get('/recipes')
async def list_collect_recipes(
    platform: str | None = Query(None),
    domain: str | None = Query(None),
    verified_only: bool = Query(False),
    recipes_dir: str | None = Query(None),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List bundled (and optional external) declarative collection recipes."""
    try:
        items = collect_selection.list_recipes(recipes_dir=recipes_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if platform:
        want_plat = platform.strip().lower()
        items = [
            m
            for m in items
            if str(m.get('platform') or '').lower() == want_plat
        ]
    if domain:
        want_dom = domain.strip()
        items = [m for m in items if want_dom in (m.get('domains') or ())]
    if verified_only:
        items = [m for m in items if m.get('verified') is True]
    return {
        'total': len(items),
        'items': items,
        'stats': collect_selection.recipe_stats(
            (platform or 'taobao').strip().lower(), items
        ),
    }


async def _cdp_send_from_driver(driver: Any) -> tuple[Any, Any]:
    """Return ``(send_fn, cdp_session_to_detach)`` from driver or page."""
    direct = getattr(driver, 'send', None)
    if callable(direct):
        return direct, None
    page = _page_from_driver(driver)
    page_send = getattr(page, 'send', None)
    if callable(page_send):
        return page_send, None
    ctx = getattr(page, 'context', None)
    new_cdp = getattr(ctx, 'new_cdp_session', None)
    if callable(new_cdp):
        session = await new_cdp(page)
        return session.send, session
    return None, None


@collect_router.post('/recipes/run')
async def run_collect_recipe(
    body: CollectRecipeRunRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Compile and optionally execute a declarative recipe via CDP."""
    try:
        loaded = collect_selection.load_recipe(
            body.recipe_id, recipes_dir=body.recipes_dir
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if loaded is None:
        raise HTTPException(
            status_code=404, detail=f'采集配方不存在：{body.recipe_id}'
        )
    recipe_platform = str(loaded['meta'].get('platform') or 'taobao').lower()
    raw = loaded['raw']

    def compile_recipe(params: dict[str, Any] | None):
        return collect_rpa.compile_execution(
            raw,
            start=body.start,
            end=body.end,
            params=params,
            run_id=body.run_id,
        )

    try:
        compiled = compile_recipe(body.params)
    except collect_models.RpaError as exc:
        if (
            body.dry_run
            or not body.auto_params
            or not collect_product_params.can_resolve_product_params(
                recipe_platform,
                loaded['meta'],
                exc,
                body.params,
            )
        ):
            raise HTTPException(400, f'[{exc.code}] {exc}') from exc
        compiled = None

    if body.dry_run and compiled is not None:
        return {
            'ok': True,
            'dry_run': True,
            'code': '',
            'recipe_id': compiled['recipe_id'],
            'window': compiled['window'],
            'ops_count': len(compiled['ops']),
            'declared_artifacts': compiled['declared_artifacts'],
            'postprocess': compiled['postprocess'],
            'ops': compiled['ops'],
        }

    stores = await _select_candidate_stores(
        db, platform=recipe_platform, store_id=body.store_id
    )
    if not stores:
        raise HTTPException(
            status_code=400,
            detail=f'没有配置 {recipe_platform} 可用店铺，无法执行配方',
        )

    timeout_ms = max(1_000, min(int(body.timeout_ms or 120_000), 600_000))
    if compiled is None:
        entry_url = collect_product_params.PRODUCT_LIST_PAGES[recipe_platform]
    else:
        entry_url = next(
            (
                str(op['url'])
                for op in compiled['ops']
                if op.get('op') == 'goto' and op.get('url')
            ),
            'https://myseller.taobao.com/home.htm',
        )
    last_error: str | None = None
    for store in stores:
        try:
            opened, cleanup = await _open_collect_session(
                store,
                platform=recipe_platform,
                route_url=entry_url,
                db=db,
                store_selected=bool(body.store_id),
            )
        except StoreBrowserStartError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if opened is None or opened.driver is None:
            last_error = f'店铺 {store.name} 没有可用的浏览器会话'
            continue
        cdp_session = None
        try:
            send, cdp_session = await _cdp_send_from_driver(opened.driver)
            if send is None:
                last_error = f'店铺 {store.name} 的会话不支持 CDP transport'
                continue
            store_plan = compiled
            if store_plan is None:
                try:
                    ids = await collect_product_params.fetch_product_ids(
                        send,
                        recipe_platform,
                        limit=collect_product_params.product_id_limit(
                            raw, body.product_id_limit
                        ),
                        timeout_ms=min(12000, timeout_ms),
                    )
                except collect_models.RpaError as exc:
                    last_error = f'[{exc.code}] {exc}'
                    continue
                try:
                    store_plan = compile_recipe({
                        **(body.params or {}),
                        'productIds': ids,
                    })
                except collect_models.RpaError as exc:
                    raise HTTPException(400, f'[{exc.code}] {exc}') from exc
            result = await collect_rpa.run_ops(
                store_plan, send=send, timeout_ms=timeout_ms
            )
            return {
                'ok': result.ok,
                'dry_run': False,
                'code': result.code,
                'recipe_id': result.recipe_id,
                'step_id': result.step_id,
                'error': result.error,
                'store_id': store.id,
                'store_name': store.name,
                'final_url': result.final_url,
                'window': result.window,
                'outputs': result.outputs,
                'artifacts': result.artifacts,
                'artifact_status': collect_artifacts.artifact_status(result),
                'steps': result.steps,
            }
        finally:
            if cdp_session is not None:
                detach = getattr(cdp_session, 'detach', None)
                if callable(detach):
                    try:
                        await detach()
                    except Exception:
                        pass
            if cleanup is not None:
                await cleanup()

    raise HTTPException(
        status_code=502,
        detail=last_error or '执行配方失败：没有可用的浏览器会话',
    )


def _page_from_driver(driver: Any) -> Any:
    page = getattr(driver, 'page', None)
    return page if page is not None else driver


async def _cookies_from_driver(driver: Any) -> dict[str, str] | None:
    getter = getattr(driver, 'get_cookies', None)
    if not callable(getter):
        return None
    try:
        raw = getter()
        if hasattr(raw, '__await__'):
            raw = await raw
    except Exception:
        return None
    if not isinstance(raw, (list, tuple)):
        return None
    out: dict[str, str] = {}
    for row in raw:
        if isinstance(row, dict) and row.get('name') and row.get('value'):
            out[str(row['name'])] = str(row['value'])
    return out or None
