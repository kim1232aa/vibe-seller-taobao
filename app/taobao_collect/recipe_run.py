"""Compile and run collection recipes with an optional human handoff."""

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.collect_publish_session import StoreBrowserStartError
from app.browser.pdd_auth import PDD_HOME_URL
from app.taobao_collect import (
    artifacts,
    catalog_routes,
    models,
    product_params,
    rpa,
    selection,
)
from app.taobao_collect.human_takeover import (
    HumanRun,
    TakeoverBlock,
    TakeoverRequest,
    classify_page_access,
    page_from_driver,
)

SessionOpener = Callable[..., Awaitable[tuple[Any, Any]]]


def _recipe_entry_url(plan: dict[str, Any] | None, platform: str) -> str:
    fallback = (
        PDD_HOME_URL
        if platform == 'pdd'
        else 'https://myseller.taobao.com/home.htm'
    )
    if plan is None:
        return product_params.PRODUCT_LIST_PAGES.get(platform, fallback)
    return next(
        (
            str(op['url'])
            for op in plan['ops']
            if op.get('op') == 'goto' and op.get('url')
        ),
        fallback,
    )


class CollectRecipeRunRequest(TakeoverRequest):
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


async def _cdp_send_from_driver(driver: Any) -> tuple[Any, Any]:
    """Return ``(send_fn, cdp_session_to_detach)`` from driver or page."""
    direct = getattr(driver, 'send', None)
    if callable(direct):
        return direct, None
    page = page_from_driver(driver)
    page_send = getattr(page, 'send', None)
    if callable(page_send):
        return page_send, None
    ctx = getattr(page, 'context', None)
    new_cdp = getattr(ctx, 'new_cdp_session', None)
    if callable(new_cdp):
        session = await new_cdp(page)
        return session.send, session
    return None, None


async def run_recipe(
    body: CollectRecipeRunRequest,
    db: AsyncSession,
    human: HumanRun | None,
    *,
    open_session: SessionOpener,
) -> dict[str, Any]:
    try:
        loaded = selection.load_recipe(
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
        return rpa.compile_execution(
            raw,
            start=body.start,
            end=body.end,
            params=params,
            run_id=body.run_id,
        )

    try:
        compiled = compile_recipe(body.params)
    except models.RpaError as exc:
        if (
            body.dry_run
            or not body.auto_params
            or not product_params.can_resolve_product_params(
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
            'preprocess': compiled['preprocess'],
            'postprocess': compiled['postprocess'],
            'catalog_contract': compiled.get('catalog_contract'),
            'ops': compiled['ops'],
        }

    stores = await catalog_routes.authorize_recipe_stores(
        db, platform=recipe_platform, store_id=body.store_id
    )
    if not stores:
        raise HTTPException(
            status_code=400,
            detail=f'没有配置 {recipe_platform} 可用店铺，无法执行配方',
        )

    timeout_ms = max(1_000, min(int(body.timeout_ms or 120_000), 600_000))
    if (
        compiled is None
        and body.store_id
        and recipe_platform == 'taobao'
        and loaded['meta'].get('origin') == 'builtin'
    ):
        ids = await product_params.fetch_top_product_ids(
            stores[0].id,
            limit=product_params.product_id_limit(raw, body.product_id_limit),
        )
        if ids:
            try:
                compiled = compile_recipe({
                    **(body.params or {}),
                    'productIds': ids,
                })
            except models.RpaError:
                pass  # TOP may return too few IDs; retain browser discovery.
    entry_url = _recipe_entry_url(compiled, recipe_platform)

    def handoff_for(store_id: str, window: dict[str, Any] | None):
        original = body.model_copy(
            update={
                'store_id': store_id,
                **{key: window[key] for key in ('start', 'end') if window},
            }
        )

        async def retry(new_db: AsyncSession):
            return await run_recipe(
                original,
                new_db,
                human,
                open_session=open_session,
            )

        return retry

    last_error: str | None = None
    for store in stores:
        preflight: TakeoverBlock | None = None
        preflight_code = ''
        retry = handoff_for(store.id, compiled['window'] if compiled else None)

        def login_handoff(driver, close, code='LOGIN_REQUIRED', retry=retry):
            nonlocal preflight, preflight_code
            page = page_from_driver(driver)
            access = classify_page_access(page, error='', kind=code)
            preflight_code = code
            if human is None:
                preflight = TakeoverBlock(
                    access_status=access['access_status'],
                    human_action_hint=access['human_action_hint'],
                    verification_url=None,
                    takeover_id=None,
                )
            else:
                preflight = human.blocked(page, close, retry, access=access)
            return preflight.takeover_id is not None

        try:
            opened, cleanup = await open_session(
                store,
                platform=recipe_platform,
                route_url=entry_url,
                db=db,
                store_selected=bool(body.store_id),
                **(
                    {'login_handoff': login_handoff}
                    if human or recipe_platform == 'pdd'
                    else {}
                ),
            )
        except StoreBrowserStartError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if preflight is not None:
            return {
                **preflight.model_dump(),
                'dry_run': False,
                'code': preflight_code,
                'recipe_id': body.recipe_id,
                'store_id': store.id,
                'store_name': store.name,
                'final_url': preflight.verification_url,
            }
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
                    ids = await product_params.fetch_product_ids(
                        send,
                        recipe_platform,
                        limit=product_params.product_id_limit(
                            raw, body.product_id_limit
                        ),
                        timeout_ms=min(12000, timeout_ms),
                    )
                except models.RpaError as exc:
                    last_error = f'[{exc.code}] {exc}'
                    continue
                try:
                    store_plan = compile_recipe({
                        **(body.params or {}),
                        'productIds': ids,
                    })
                except models.RpaError as exc:
                    raise HTTPException(400, f'[{exc.code}] {exc}') from exc
            result = await rpa.run_ops(
                store_plan, send=send, timeout_ms=timeout_ms
            )
            access = catalog_routes.classify_recipe_access(result)
            takeover_fields: dict[str, Any] = {}
            if human is not None:
                takeover_fields = {
                    'takeover_id': None,
                    'verification_url': None,
                }
                if access['human_required']:
                    block = human.blocked(
                        page_from_driver(opened.driver),
                        cleanup,
                        handoff_for(store.id, store_plan['window']),
                        access=access,
                        final_url=result.final_url,
                    )
                    takeover_fields = block.model_dump(
                        include={'takeover_id', 'verification_url'}
                    )
                    if block.takeover_id:
                        cleanup = None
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
                'artifact_status': artifacts.artifact_status(result),
                'steps': result.steps,
                'preprocess': result.preprocess,
                'postprocess': result.postprocess,
                'catalog_contract': store_plan.get('catalog_contract'),
                'human_required': access['human_required'],
                'access_status': access['access_status'],
                'human_action_hint': access['human_action_hint'],
                **takeover_fields,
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
