"""Routes for read-only competitor watching (F2) and JD/Kuaishou collect (F4).

Two routers live here so the main agent can wire them in one place:

* ``competitor_router`` (``/api/competitor``) — watch a peer shop, scan its
  public listing slowly, store local snapshots, diff two scans.
* ``cross_platform_collect_router`` (``/api/collect``) — collect a JD or
  Kuaishou item through the user's real browser and persist it into the SAME
  ``collected_items`` table the existing collect/publish-preview flow reads.

Neither router writes anything to a marketplace. A challenge stops the work and
asks for a human; nothing here forges a signature or calls an internal API.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser.manager import browser_manager
from app.collect_publish_repo import (
    get_collected_item,
    published_stores_by_collected_ids,
    serialize_collected_detail,
    upsert_collected_item,
)
from app.competitor import (
    CompetitorService,
    ScanPolicy,
    ShopUrlError,
    SnapshotStore,
    parse_shop_input,
)
from app.competitor.benchmark_routes import benchmark_subrouter
from app.competitor.policy import ShopPacer
from app.config import WEB_BROWSER_SLUG
from app.database import get_db
from app.main_3_4.cdp_driver import DEFAULT_CDP_TIMEOUT_MS, CdpSucaiDriver
from app.main_3_4.repository_helpers import store_platforms
from app.main_3_4.session_provider import resolve_session_for_store
from app.models.store import Store
from app.models.user import User
from app.taobao_collect import jd_capture, kuaishou_capture, platforms
from app.taobao_collect.detail import DetailError
from app.taobao_collect.human_takeover import (
    HumanRun,
    TakeoverRequest,
    classify_page_access,
    require_human,
)
from app.taobao_collect.urls import ItemUrlError

logger = logging.getLogger(__name__)

competitor_router = APIRouter(prefix='/api/competitor', tags=['competitor'])
competitor_router.include_router(benchmark_subrouter)
cross_platform_collect_router = APIRouter(prefix='/api/collect', tags=['collect'])

RISK_NOTICE = (
    '频繁扫描同行可能触发风控，请控制频率。本功能只读访客可见的公开商品列表，'
    '遇到滑块/验证/登录会暂停并等待人工处理，不会自动绕过。'
)

_service: CompetitorService | None = None


def get_service() -> CompetitorService:
    """Process-wide service (one pacer so the per-shop gap is shared)."""
    global _service
    if _service is None:
        _service = CompetitorService(
            store=SnapshotStore(), pacer=ShopPacer(ScanPolicy.from_env())
        )
    return _service


def reset_service() -> None:
    """Drop the cached service (tests / policy reload)."""
    global _service
    _service = None


class AddShopRequest(BaseModel):
    """A peer shop link or shop id, plus an optional human label."""

    input: str
    label: str = ''


class ScanRequest(TakeoverRequest):
    """One read-only scan; ``max_pages`` can only lower the policy cap."""

    store_id: str | None = None
    max_pages: int | None = None


class PolicyRequest(BaseModel):
    """Pacing limits; values faster than the safety floor are clamped."""

    min_interval_s: float | None = None
    max_pages: int | None = None
    page_gap_s: float | None = None
    challenge_cooldown_s: float | None = None


class CrossPlatformCollectRequest(TakeoverRequest):
    """A JD / Kuaishou item link (or bare id + platform) to collect read-only."""

    url: str | None = None
    item_id: str | None = None
    store_id: str | None = None
    platform: str | None = None
    price_unit: str = 'yuan'


@competitor_router.get('/policy')
async def get_policy(
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return the active limits, the safety floors, and the risk notice."""
    service = get_service()
    return {
        'policy': service.policy.as_dict(),
        'risk_notice': RISK_NOTICE,
        'env': {
            'min_interval_s': 'COMPETITOR_SCAN_MIN_INTERVAL_S',
            'max_pages': 'COMPETITOR_SCAN_MAX_PAGES',
            'page_gap_s': 'COMPETITOR_SCAN_PAGE_GAP_S',
            'challenge_cooldown_s': 'COMPETITOR_SCAN_CHALLENGE_COOLDOWN_S',
            'shop_entry_template': 'COMPETITOR_SHOP_ENTRY_TEMPLATE',
            'shop_page_param': 'COMPETITOR_SHOP_PAGE_PARAM',
        },
    }


@competitor_router.put('/policy')
async def put_policy(
    body: PolicyRequest = Body(default_factory=PolicyRequest),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Adjust limits for this process; env vars remain the durable default."""
    service = get_service()
    merged, notes = ScanPolicy.from_mapping(body.model_dump())
    service.pacer.set_policy(merged)
    return {
        'policy': service.policy.as_dict(),
        'notes': notes,
        'risk_notice': RISK_NOTICE,
    }


@competitor_router.get('/shops')
async def list_shops(
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List watched shops with their pacing / pause state."""
    service = get_service()
    records = await service.store.list_shops()
    return {
        'total': len(records),
        'risk_notice': RISK_NOTICE,
        'items': [
            {**r.as_dict(), 'pacing': service.pacer.snapshot(r.key)}
            for r in records
        ],
    }


@competitor_router.post('/shops')
async def add_shop(
    body: AddShopRequest = Body(...),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Register a peer shop from a link or a bare shop id."""
    try:
        ref = parse_shop_input(body.input)
    except ShopUrlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    service = get_service()
    record = await service.add_shop(body.input, label=body.label)
    return {
        'shop': record.as_dict(),
        'template_used': ref.template_used,
        'notes': (
            ['店铺页 URL 由未验证模板拼出，建议改粘贴店铺"所有宝贝"页完整链接']
            if ref.template_used
            else []
        ),
        'risk_notice': RISK_NOTICE,
    }


async def _pick_store(
    db: AsyncSession, store_id: str | None, *, platforms_want: set[str]
) -> Store | None:
    if store_id:
        row = await db.get(Store, store_id)
        if row is None:
            raise HTTPException(status_code=404, detail='指定店铺不存在')
        return row
    rows = list((await db.execute(select(Store))).scalars())
    for row in rows:
        if set(store_platforms(row)) & platforms_want:
            return row
    return rows[0] if rows else None


@competitor_router.post('/shops/{shop_key}/scan')
async def scan_shop(
    shop_key: str,
    request: Request,
    body: ScanRequest = Body(default_factory=ScanRequest),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Run one slow, read-only scan and return the snapshot plus its diff."""
    return await _scan_shop(
        shop_key, body, db, HumanRun.requested(request, user, body)
    )


async def _scan_shop(
    shop_key: str,
    body: ScanRequest,
    db: AsyncSession,
    human: HumanRun | None,
    *,
    resume: bool = False,
) -> dict[str, Any]:
    service = get_service()
    store = await _pick_store(
        db, body.store_id, platforms_want={'taobao', 'tmall'}
    )
    if store is not None and not {'taobao', 'tmall'}.intersection(store_platforms(store)):
        raise HTTPException(403, '公开同行店铺监控需要淘宝或天猫店铺。')
    if resume:
        if store is None:
            raise HTTPException(400, '没有可用的浏览器会话')
        if await service.resume(shop_key) is None:
            raise HTTPException(404, '未登记的同行店铺')

    def handoff(page, cleanup, reason):
        if human is None or store is None:
            return {}
        original = body.model_copy(update={'store_id': store.id})

        async def retry(new_db: AsyncSession):
            return await _scan_shop(
                shop_key, original, new_db, human, resume=True
            )

        access = classify_page_access(page, error=reason, kind='human_required')
        return human.blocked(page, cleanup, retry, access=access).model_dump(
            exclude={'ok', 'error'},
        )

    outcome = await service.scan(
        shop_key,
        store=store,
        max_pages=body.max_pages,
        on_challenge=handoff if human is not None else None,
    )
    if outcome.kind == 'not_found':
        raise HTTPException(status_code=404, detail=outcome.error)
    if outcome.kind == 'no_session':
        raise HTTPException(status_code=400, detail=outcome.error)
    if outcome.kind == 'cooldown':
        raise HTTPException(status_code=429, detail=outcome.error)
    return {**outcome.as_dict(), 'risk_notice': RISK_NOTICE}


@competitor_router.post('/shops/{shop_key}/resume')
async def resume_shop(
    shop_key: str,
    request: Request,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Human handled the challenge in the browser: lift the pause."""
    require_human(request, user, require_json=False)
    service = get_service()
    record = await service.resume(shop_key)
    if record is None:
        raise HTTPException(status_code=404, detail='未登记的同行店铺')
    return {'shop': record.as_dict(), 'risk_notice': RISK_NOTICE}


@competitor_router.get('/shops/{shop_key}/snapshots')
async def list_snapshots(
    shop_key: str,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List stored snapshots of one shop, newest first."""
    service = get_service()
    rows = await service.store.list_snapshots(shop_key)
    return {'total': len(rows), 'items': rows}


@competitor_router.get('/shops/{shop_key}/snapshots/{snapshot_id}')
async def get_snapshot(
    shop_key: str,
    snapshot_id: str,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return one full snapshot including its item rows."""
    service = get_service()
    found = await service.store.get_snapshot(shop_key, snapshot_id)
    if found is None:
        raise HTTPException(status_code=404, detail='快照不存在')
    return found.as_dict()


@competitor_router.get('/shops/{shop_key}/diff')
async def diff_shop(
    shop_key: str,
    base: str | None = Query(None),
    target: str | None = Query(None),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Diff two snapshots (defaults to the two most recent)."""
    service = get_service()
    result = await service.diff(shop_key, base_id=base, target_id=target)
    if result is None:
        raise HTTPException(status_code=404, detail='该店铺还没有可对比的快照')
    return result


def _detect_cross_platform(
    raw: str, platform: str | None = None
) -> tuple[str, str, str, bool]:
    """Return ``(platform, item_id, canonical_url, template_used)``.

    A bare numeric id is ambiguous between JD and KS, so it needs an explicit
    ``platform``; a full link is attributed by its host.
    """
    want = (platform or '').strip().lower()
    if want and want not in ('jd', 'kuaishou'):
        raise HTTPException(
            status_code=400, detail='platform 只能是 jd 或 kuaishou'
        )
    if raw.isdigit():
        if not want:
            raise HTTPException(
                status_code=400,
                detail='纯数字 ID 无法判断平台，请粘贴完整商品链接或指定 platform',
            )
        if want == 'jd':
            jd_ref = jd_capture.parse_jd_item_url(raw)
            return 'jd', jd_ref.sku_id, jd_ref.canonical_url, True
        ks_ref = kuaishou_capture.parse_kuaishou_item_url(raw)
        return 'kuaishou', ks_ref.item_id, ks_ref.canonical_url, True
    try:
        ref = jd_capture.parse_jd_item_url(raw)
        return 'jd', ref.sku_id, ref.canonical_url, False
    except ItemUrlError:
        pass
    try:
        ks_ref = kuaishou_capture.parse_kuaishou_item_url(raw)
        return (
            'kuaishou', ks_ref.item_id, ks_ref.canonical_url,
            ks_ref.url_template_used,
        )
    except ItemUrlError as exc:
        raise HTTPException(
            status_code=400,
            detail=(
                '只支持京东（item.jd.com）与快手小店（kwaixiaodian.com）'
                f'商品链接：{exc}'
            ),
        ) from exc


async def _open_cross_session(
    db: AsyncSession,
    *,
    store_id: str | None,
    platform: str,
    route_url: str,
    capture: Any,
) -> tuple[Any, Any]:
    """Open a visitor browser page with *capture* attached before navigation."""
    port = browser_manager.get_cdp_port(WEB_BROWSER_SLUG)
    store = None
    if port is None:
        store = await _pick_store(
            db, store_id, platforms_want={platform, 'taobao', 'tmall'}
        )
        if store is not None:
            port = browser_manager.get_cdp_port(store.id)
    if port is None and store is not None:
        opened, cleanup = await resolve_session_for_store(
            store, route_url=route_url
        )
        if opened is not None and getattr(opened, 'driver', None) is not None:
            page = getattr(opened.driver, 'page', None) or opened.driver
            capture.attach(page)
            return page, cleanup
        return None, None
    if port is None:
        return None, None
    driver = None
    try:
        driver = await CdpSucaiDriver.connect(
            cdp_port=port, timeout_ms=DEFAULT_CDP_TIMEOUT_MS
        )
        page = getattr(driver, 'page', None) or driver
        capture.attach(page)
        await driver.open_page(route_url)
    except Exception as exc:
        capture.detach()
        if driver is not None:
            try:
                await driver.close()
            except Exception:
                pass
        logger.info('cross-platform CDP open failed (%s): %s', platform, exc)
        return None, None

    async def _cleanup() -> None:
        capture.detach()
        await driver.close()

    return (getattr(driver, 'page', None) or driver), _cleanup


@cross_platform_collect_router.get('/cross-platform/support')
async def cross_platform_support(
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Describe what is supported and what is still unverified."""
    return {
        'platforms': [
            {
                'platform': 'jd',
                'label': '京东',
                'route': '真实浏览器被动监听页面自己发出的签名请求',
                'verified_fields': True,
                'notes': (
                    '2026 版 skuHeadVO/mainImageVO/colorSizeVO 字段已对照公开'
                    '被动拦截实现核实；2023 版 wareInfo 来自逆向笔记样本'
                ),
            },
            {
                'platform': 'kuaishou',
                'label': '快手小店',
                'route': '真实浏览器被动监听 componentized 详情响应',
                'verified_fields': False,
                'notes': (
                    '端点路径来自公开逆向记录，返回字段结构未验证；价格单位'
                    '默认按面值，发布前请人工核对'
                ),
            },
        ],
        'risk_notice': (
            '不伪造 h5st / __NS_hxfalcon / kww 签名，不绕过风控；'
            '遇到验证或登录限制会停止并提示人工处理。'
        ),
    }


@cross_platform_collect_router.post('/cross-platform/item')
async def collect_cross_platform_item(
    request: Request,
    body: CrossPlatformCollectRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Collect one JD/KS item read-only and persist a normal collect record."""
    return await _collect_cross_platform_item(
        body, db, HumanRun.requested(request, user, body)
    )


async def _collect_cross_platform_item(
    body: CrossPlatformCollectRequest,
    db: AsyncSession,
    human: HumanRun | None,
) -> dict[str, Any]:
    raw = (body.url or body.item_id or '').strip()
    if not raw:
        raise HTTPException(
            status_code=400, detail='请提供京东/快手商品链接（url）或商品 ID'
        )
    platform, item_id, canonical_url, template_used = _detect_cross_platform(
        raw, body.platform
    )
    if body.price_unit not in ('yuan', 'fen'):
        raise HTTPException(
            status_code=400, detail='price_unit 只能是 yuan 或 fen'
        )
    target_url = canonical_url
    capture = (
        jd_capture.JdDetailCapture()
        if platform == 'jd'
        else kuaishou_capture.KuaishouDetailCapture()
    )
    page, cleanup = await _open_cross_session(
        db, store_id=body.store_id, platform=platform,
        route_url=target_url, capture=capture,
    )
    if page is None:
        raise HTTPException(
            status_code=400,
            detail=(
                '没有可用的浏览器会话，无法打开商品页被动采集；'
                '请先在浏览器里启动一个会话（设置 → 浏览器，或 /api/browser/web/start）'
            ),
        )
    try:
        if platform == 'jd':
            data = await platforms.collect_jd_detail(
                page, item_id, source_url=target_url
            )
        else:
            data = await platforms.collect_kuaishou_detail(
                page, item_id, source_url=target_url,
                price_unit=body.price_unit,
            )
    except DetailError as exc:
        if human is not None:
            access = classify_page_access(page, error=str(exc))
            if access['human_required']:
                original = body.model_copy()

                async def retry(new_db: AsyncSession):
                    return await _collect_cross_platform_item(
                        original, new_db, human
                    )

                block = human.blocked(
                    page, cleanup, retry, access=access, error=str(exc)
                )
                if block.takeover_id:
                    capture.detach()
                    cleanup = None
                return block.model_dump()
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        logger.info('cross-platform collect failed (%s): %s', platform, exc)
        raise HTTPException(
            status_code=502, detail=f'{type(exc).__name__}: {exc}'
        ) from exc
    finally:
        if cleanup is not None:
            await cleanup()
    record = await upsert_collected_item(
        db,
        platform=platform,
        item_id=item_id,
        source_url=target_url,
        canonical_url=canonical_url,
        detail=data,
    )
    pub_map = await published_stores_by_collected_ids(db, [record])
    full = serialize_collected_detail(record, pub_map.get(record.id, []))
    notes = []
    if template_used:
        notes.append('商品页 URL 由未验证模板拼出，建议粘贴完整商品链接')
    if platform == 'kuaishou':
        notes.append('快手返回字段与价格单位未验证，发布前请人工核对')
    return {
        'record_id': record.id,
        'platform': record.platform,
        'item_id': record.item_id,
        'source_url': record.source_url,
        'canonical_url': record.canonical_url,
        'store_id': record.collect_store_id,
        'store_name': record.collect_store_name,
        'collected_at': record.collected_at,
        'detail': full['detail'],
        'published_stores': pub_map.get(record.id, []),
        'notes': notes,
    }


@cross_platform_collect_router.get('/cross-platform/record/{record_id}')
async def cross_platform_record(
    record_id: str,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Read back a persisted record so the publish preview can open it."""
    record = await get_collected_item(db, record_id)
    if record is None:
        raise HTTPException(status_code=404, detail='采集记录不存在')
    pub_map = await published_stores_by_collected_ids(db, [record])
    return serialize_collected_detail(record, pub_map.get(record.id, []))
