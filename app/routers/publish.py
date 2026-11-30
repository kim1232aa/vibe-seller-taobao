"""Publish preview, execution, and per-store publish history routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial
import json
import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.browser.collect_publish_session import (
    StoreBrowserStartError,
    resolve_action_session,
)
from app.collect_publish_repo import (
    complete_publish_record,
    resolve_publish_receipt,
    create_publish_record,
    existing_publish_record,
    get_collected_item,
    list_publish_records,
    published_stores_by_collected_ids,
    serialize_publish_record,
)
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4.repository import store_platforms
from app.main_3_4.session_provider import resolve_session_for_store
from app.models.collect_publish import CollectedItem, PublishRecord
from app.models.store import Store
from app.models.user import User
from app.store_category_props_repo import load_store_category_props
from app.taobao_publish import form_post, page_models, submit_endpoints
from app.taobao_publish.release_content import DescriptionInput
from app.taobao_publish.browser_submit import (
    BrowserSubmitAdapter,
    PublishForm,
)
from app.taobao_publish.category_options import (
    category_children,
    read_grant_status,
    target_property_model,
)
from app.taobao_publish.cloud_relay import (
    DEFAULT_SERVER_INFO_URL,
    CloudRelayChannel,
    CloudRelayClient,
    refresh_relay_hosts,
)
from app.taobao_publish.duotao_channel import DuotaoChannel
from app.taobao_publish.filters import FilterConfig, run_filters
from app.taobao_publish.fixes import (
    FixChainResult,
    FixConfig,
    FixContext,
    apply_fix_chain,
)
from app.taobao_publish.listing_options import (
    ListingChoices,
    ShelfStatus,
    read_listing_options,
    wait_publish_form_settled,
    with_shelf_status,
)
from app.taobao_publish.local_channel import (
    LocalPublishResult,
    LocalQianniuChannel,
)
from app.taobao_publish.models import PictureType, PublishDraft
from app.taobao_publish.payload_dto import (
    GoodsState,
    collected_detail_to_goods_state,
)
from app.taobao_publish.pipeline import PublishValidation, validate_publish
from app.taobao_publish.sku_matching import (
    build_sku_props,
    has_custom_sku_schema,
    match_sku,
)
from app.taobao_publish.upload_gate import UploadGate
from app.taobao_publish.url_image_loader import (
    configured_routes,
    url_image_loader,
    url_picture_uploader,
)
from app.taobao_publish.xiaoweibao_channel import (
    XiaoweibaoChannel,
    XiaoweibaoClient,
)
from app.utils.captcha import is_captcha_auto_solve_enabled

logger = logging.getLogger(__name__)

LOGIN_REQUIRED_MESSAGE = (
    '店铺浏览器未登录（已跳转登录页），请先在店铺浏览器登录'
)

publish_router = APIRouter(prefix='/api/publish', tags=['publish'])


class PublishPreviewRequest(BaseModel):
    collected_item_id: str
    store_id: str
    target_platform: str = 'taobao'
    endpoint_mode: str = 'v2'
    filter_config: dict[str, Any] | None = None
    fix_config: dict[str, Any] | None = None
    overrides: dict[str, Any] | None = None
    shelf_status: ShelfStatus | None = None
    category_parent_id: str | None = Field(None, pattern=r'^[0-9]{1,24}$')


class PublishExecuteRequest(BaseModel):
    collected_item_id: str
    store_ids: list[str] = Field(min_length=1)
    target_platform: str | None = None
    endpoint_mode: str = 'v2'
    channel: str = 'local'
    relay_provider: str | None = None
    relay_base: str | None = None
    relay_session: str | None = None
    xwb_base: str | None = None
    xwb_store_name: str | None = None
    filter_config: dict[str, Any] | None = None
    fix_config: dict[str, Any] | None = None
    overrides: dict[str, Any] | None = None
    form_fields: dict[str, Any] | None = None
    listing_by_store: dict[str, ListingChoices] = Field(default_factory=dict)
    sku_mapping_by_store: dict[str, dict[str, dict[str, str]]] = Field(
        default_factory=dict
    )
    cat_prop_by_store: dict[str, dict[str, str | list[str]]] = Field(
        default_factory=dict
    )
    auto_solve_slider: bool | None = None
    dry_run: bool = False
    resume_description: bool = False


class XwbStatusRequest(BaseModel):
    store_id: str
    target_platform: str = 'taobao'
    xwb_base: str | None = None
    xwb_store_name: str | None = None
    check_cookie: bool = False


class CloudRefreshHostsRequest(BaseModel):
    server_info_url: str = DEFAULT_SERVER_INFO_URL


def _normalize_mode(target_platform: str, mode: str) -> str:
    if target_platform == 'tmall' and mode == 'tmall_standard':
        return 'standard'
    if target_platform == 'tmall' and mode in ('v2', 'tmall'):
        return 'default'
    return mode


def _publish_checkpointer(
    db: AsyncSession,
    record: CollectedItem,
    channel: str,
    store: Store,
    platform: str,
    mode: str,
    fixed: FixChainResult,
    filter_summary: dict[str, Any],
    fix_log: list[dict[str, str]],
    holder: dict[str, Any],
) -> Callable[[Any], Awaitable[None]]:
    """Keep the dispatch checkpoint and confirmed creation in one record."""

    async def save(result: LocalPublishResult) -> None:
        details = dict(
            status=result.status,
            payload=result.payload or fixed.payload,
            fix_log=_publish_log(result, channel, fix_log),
            target_item_id=result.item_new_id,
            error=(
                '商品已创建，等待详情回填；请勿重复发布'
                if result.item_new_id else '提交回执待确认，请在目标店铺核查'
            ),
            response_status=result.response_status,
            response_body=result.response_body,
        )
        if (checkpoint := holder.get('record')) is not None:
            holder['record'] = await complete_publish_record(
                db, checkpoint, gate_code=None, **details,
            )
        else:
            holder['record'] = await create_publish_record(
                db,
                collected_item=record,
                store_id=store.id,
                store_name=store.name,
                target_platform=platform,
                endpoint_mode=mode,
                filter_result=filter_summary,
                **details,
            )

    return save


def _build_state_from_record(
    record: CollectedItem,
    *,
    target_platform: str,
    overrides: dict[str, Any] | None,
) -> GoodsState:
    try:
        detail = json.loads(record.detail_json or '{}')
    except ValueError:
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    state = collected_detail_to_goods_state(
        detail,
        platform=target_platform,
        source_item_id=record.item_id,
    )
    if overrides:
        merged = state.model_dump()
        for key, value in overrides.items():
            if key == 'editWeight' and isinstance(value, dict):
                merged[key] = {**(merged.get(key) or {}), **{
                    name: part for name, part in value.items() if part is not None
                }}
            elif value is not None:
                merged[key] = value
        merged['sourceId'] = state.sourceId
        merged['platform'] = target_platform
        state = GoodsState.model_validate(merged)
    return state


def _soft_publish_validation(state: GoodsState) -> dict[str, Any]:
    """Run local slot prechecks when main images are populated."""
    if not state.mainImage:
        return {
            'ok': False,
            'errors': [
                {'code': 'main_1_1_missing', 'path': 'main_images.main_1_1'}
            ],
            'warnings': [],
        }
    try:
        draft = PublishDraft.model_validate({
            'main_images': {
                'main_1_1': [
                    {
                        'picture_type': PictureType.MAIN_1_1,
                        'picture_path': url,
                    }
                    for url in state.mainImage
                    if isinstance(url, str) and url.strip()
                ],
                'main_3_4': [
                    {'picture_type': PictureType.MAIN_3_4, 'picture_path': url}
                    for url in state.threeToFourImage
                    if url.strip()
                ],
                'is_three_four_image': getattr(
                    state, 'is_three_four_image', bool(state.threeToFourImage)
                ),
            },
        })
        report = validate_publish(draft)
        return {
            'ok': report.ok,
            'errors': [{'code': e.code, 'path': e.path} for e in report.errors],
            'warnings': [
                {'code': w.code, 'path': w.path} for w in report.warnings
            ],
        }
    except Exception:
        return {'ok': False, 'errors': [], 'warnings': []}


def _parse_filter_fix(
    filter_raw: dict[str, Any] | None,
    fix_raw: dict[str, Any] | None,
) -> tuple[FilterConfig, FixConfig]:
    try:
        filter_cfg = FilterConfig.model_validate(filter_raw or {})
        fix_cfg = FixConfig.model_validate(fix_raw or {})
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f'配置无效：{exc}') from exc
    return filter_cfg, fix_cfg


def _make_submit_adapter() -> BrowserSubmitAdapter:
    return BrowserSubmitAdapter(gate=UploadGate())


def _build_submit_adapter(
    form_fields: dict[str, Any] | None = None,
    image_loader: Any = None,
    *,
    page: Any = None,
) -> BrowserSubmitAdapter:
    if form_fields:
        return BrowserSubmitAdapter(
            form_mapper=lambda _ctx: PublishForm(form_fields),
            external_image_loader=image_loader,
            gate=UploadGate(),
        )
    if image_loader is None:
        return _make_submit_adapter()
    return BrowserSubmitAdapter(
        external_image_loader=image_loader,
        gate=UploadGate(),
    )


def _page_from_driver(driver: Any) -> Any:
    page = getattr(driver, 'page', None)
    return page if page is not None else driver


def _require_store_platform(store: Store, platform: str) -> None:
    if platform not in store_platforms(store):
        raise HTTPException(409, f'所选店铺未配置目标平台：{platform}')


@publish_router.post('/listing-options')
async def listing_options(
    body: PublishPreviewRequest,
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    record = await get_collected_item(db, body.collected_item_id)
    store = await db.get(Store, body.store_id)
    if record is None or store is None:
        raise HTTPException(404, '采集记录或目标店铺不存在')
    _require_store_platform(store, body.target_platform)
    _, config = _parse_filter_fix(body.filter_config, body.fix_config)
    state = _build_state_from_record(
        record,
        target_platform=body.target_platform,
        overrides=body.overrides,
    )
    fixed = apply_fix_chain(state, config)
    url = submit_endpoints.publish_page_url(
        body.target_platform,
        category_id=fixed.state.cateId,
    )
    cleanup = None
    failure: dict[str, str] = {}
    try:
        opened, cleanup = await resolve_action_session(
            store,
            route_url=url,
            resolver=resolve_session_for_store,
            start_db=db,
            failure_reason=lambda reason: failure.update(reason=reason),
        )
        if not opened or not opened.driver:
            detail = (
                LOGIN_REQUIRED_MESSAGE
                if failure.get('reason') == 'login_redirect'
                else '店铺没有已登录的发布页会话'
            )
            raise HTTPException(409, detail)
        page = _page_from_driver(opened.driver)
        nav = await page.goto(url, wait_until='domcontentloaded')
        if not submit_endpoints.same_origin(
            page.url.split('#', 1)[0], url
        ) or form_post.classify_gate(
            await page.content(),
            int(getattr(nav, 'status', 0) or 0),
        ):
            raise HTTPException(409, '请在店铺浏览器中完成发布页验证')
        await wait_publish_form_settled(page)
        model = await page.evaluate(page_models.EXTRACT_MODELS_JS)
        values = model.get('formValues') if isinstance(model, dict) else None
        if not isinstance(values, dict):
            raise HTTPException(409, '目标发布页未返回表单，请核对商品类目')
        category = fixed.state.cateId
        model = await target_property_model(
            page, body.target_platform, category, model
        )
        sku_param_defs = (
            await page_models.read_sku_param_defs(page)
            if has_custom_sku_schema(model) else None
        )
        sku_match = match_sku(fixed.state, model, sku_param_defs=sku_param_defs)
        sku_props = build_sku_props(fixed.state, model, sku_param_defs=sku_param_defs)
        sku_errors: list[dict[str, str]] = []
        if error := sku_match.get('error'):
            sku_errors.append({
                'code': 'custom_sku_invalid',
                'path': 'customSaleProp',
                'message': error,
            })
        elif fixed.state.mainImage and sku_props:
            draft = PublishDraft(
                main_images={
                    'main_1_1': [
                        {
                            'picture_type': PictureType.MAIN_1_1,
                            'picture_path': url,
                        }
                        for url in fixed.state.mainImage
                        if isinstance(url, str) and url.strip()
                    ]
                },
                sku_props=sku_props,
            )
            sku_report: PublishValidation = validate_publish(draft)
            sku_errors = [
                {'code': e.code, 'path': e.path}
                for e in sku_report.errors
                if e.path.startswith('sku_props')
            ]
        return {
            'category_id': str(category or ''),
            'category_options': await category_children(
                page,
                body.target_platform,
                body.category_parent_id,
            ),
            'grant_status': await read_grant_status(page),
            'listing': await read_listing_options(page, values),
            'sku': sku_match,
            'sku_validation': {'ok': not sku_errors, 'errors': sku_errors},
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            409,
            f'未能读取目标发布选项（{type(exc).__name__}）',
        ) from exc
    finally:
        if cleanup is not None:
            await cleanup()


@publish_router.post('/preview')
async def preview_publish(
    body: PublishPreviewRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Convert collected item into 5-part DTO, run filters & fixes."""
    record = await get_collected_item(db, body.collected_item_id)
    if record is None:
        raise HTTPException(status_code=404, detail='采集记录不存在')
    store = await db.get(Store, body.store_id)
    if store is None:
        raise HTTPException(status_code=404, detail='目标店铺不存在')
    _require_store_platform(store, body.target_platform)

    norm_mode = _normalize_mode(body.target_platform, body.endpoint_mode)
    try:
        submit_endpoints.submit_url(body.target_platform, norm_mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    filter_cfg, fix_cfg = _parse_filter_fix(body.filter_config, body.fix_config)
    state = _build_state_from_record(
        record,
        target_platform=body.target_platform,
        overrides=body.overrides,
    )
    filter_outcome = run_filters(state, filter_cfg)
    fixed = apply_fix_chain(
        filter_outcome.filtered_state,
        fix_cfg,
        context=FixContext(target_platform=body.target_platform),
    )
    return {
        'collected_item_id': record.id,
        'store_id': store.id,
        'store_name': store.name,
        'target_platform': body.target_platform,
        'endpoint_mode': norm_mode,
        'passed_filters': filter_outcome.passed,
        'filter_reasons': list(filter_outcome.reasons),
        'dropped_sku_paths': list(filter_outcome.dropped_sku_paths),
        'applied_fixes': [{'fix': name} for name in fixed.applied],
        'fix_warnings': list(fixed.unverified),
        'goods_state': fixed.state.model_dump(exclude={'source_detail'}),
        'payload': with_shelf_status(fixed.payload, body.shelf_status),
        'validation': _soft_publish_validation(fixed.state),
    }


def _publish_log(
    res: Any, channel: str, fallback: list[dict[str, str]]
) -> list[dict[str, str]]:
    names = getattr(res, 'applied_fixes', None)
    if names is None:
        names = getattr(res, 'applied', ())
    props = [dict(prop) for prop in getattr(res, 'missing_props', ())]
    return [
        {'channel': channel},
        *([{'fix': name} for name in names] if names else fallback),
        *(
            {'unverified': note}
            for note in getattr(
                res,
                'unsupported',
                getattr(res, 'unverified', ()),
            )
        ),
        *({'note': reason} for reason in res.reasons),
        *(
            [{'missing_props': json.dumps(props, ensure_ascii=False)}]
            if props
            else []
        ),
    ]


PUBLISH_CHANNELS = ('local', 'duotao', 'cloud', 'xwb', 'legacy')


@publish_router.post('/xwb/status')
async def check_xwb_status(
    body: XwbStatusRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Check xiaoweibao Top quota/count and optional vendor cookie health."""
    store = await db.get(Store, body.store_id)
    if store is None:
        raise HTTPException(status_code=404, detail='目标店铺不存在')
    _require_store_platform(store, body.target_platform)
    vendor_name = (body.xwb_store_name or store.name or '').strip()
    if not vendor_name:
        raise HTTPException(status_code=400, detail='请提供厂商侧店铺名')
    try:
        client = XiaoweibaoClient.from_env(body.xwb_base)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    is_tmall = body.target_platform == 'tmall'
    count_res = await client.get_publish_count(vendor_name, is_tmall=is_tmall)
    cookie_res = (
        await client.check_cookie_health(vendor_name)
        if body.check_cookie
        else None
    )
    return {
        'base_url': client.base_url,
        'vendor_store_name': vendor_name,
        'is_tmall': is_tmall,
        'ok': count_res.ok and (cookie_res.ok if cookie_res else True),
        'publish_count': count_res.data,
        'count_result': {
            'ok': count_res.ok,
            'code': count_res.code,
            'status': count_res.status,
            'message': count_res.message,
        },
        'cookie_check': (
            {
                'ok': cookie_res.ok,
                'code': cookie_res.code,
                'status': cookie_res.status,
                'message': cookie_res.message,
            }
            if cookie_res is not None
            else None
        ),
    }


@publish_router.post('/cloud/refresh-hosts')
async def refresh_cloud_hosts(
    body: CloudRefreshHostsRequest = Body(
        default_factory=CloudRefreshHostsRequest
    ),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Fetch vendor serverInfo list and probe for a reachable relay host."""
    reachable, candidates = await refresh_relay_hosts(body.server_info_url)
    return {
        'server_info_url': body.server_info_url,
        'reachable_host': reachable,
        'candidates': candidates,
    }


def resolve_publish_channel(
    body: PublishExecuteRequest, mode: str
) -> tuple[str, Any]:
    channel = (body.channel or 'local').strip().lower()
    if channel not in PUBLISH_CHANNELS:
        raise HTTPException(
            status_code=400,
            detail=f'未知发布通道：{body.channel}',
        )
    if channel == 'cloud':
        try:
            if body.relay_base and body.relay_session:
                client = CloudRelayClient(
                    base_url=body.relay_base,
                    session=body.relay_session,
                    provider=body.relay_provider or 'yike',
                )
            else:
                client = CloudRelayClient.from_env()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return channel, CloudRelayChannel(client)
    if channel == 'xwb':
        try:
            client = XiaoweibaoClient.from_env(body.xwb_base)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return channel, XiaoweibaoChannel(client)
    return channel, None


@publish_router.post('/execute')
async def execute_publish(
    body: PublishExecuteRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Execute publish from a collected record to one or more target stores."""
    record = await get_collected_item(db, body.collected_item_id)
    if record is None:
        raise HTTPException(status_code=404, detail='采集记录不存在')

    claims = {
        (record.platform, record.item_id, store_id) for store_id in body.store_ids
    } if not body.dry_run else set()
    if claims & _active_publishes:
        raise HTTPException(409, '该商品在所选店铺的发布任务正在处理')
    _active_publishes.update(claims)
    try:
        return await _execute_publish_for_record(db, body, record)
    finally:
        _active_publishes.difference_update(claims)


_active_publishes: set[tuple[str, str, str]] = set()


async def _execute_publish_for_record(
    db: AsyncSession, body: PublishExecuteRequest, record: CollectedItem
) -> dict[str, Any]:
    channel, channel_adapter = resolve_publish_channel(body, body.endpoint_mode)
    if (
        channel == 'cloud'
        and not body.dry_run
        and len(set(body.store_ids)) != 1
    ):
        raise HTTPException(400, '云中转会话仅可选择一家店铺，避免重复提交')

    if body.target_platform is not None:
        try:
            submit_endpoints.submit_url(
                body.target_platform,
                _normalize_mode(body.target_platform, body.endpoint_mode),
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    stores: list[tuple[Store, str, str]] = []
    seen_stores: set[str] = set()
    for sid in body.store_ids:
        if sid in seen_stores:
            continue
        seen_stores.add(sid)
        store = await db.get(Store, sid)
        if store is None:
            raise HTTPException(status_code=404, detail=f'店铺不存在：{sid}')
        supported = [
            p for p in store_platforms(store) if p in ('taobao', 'tmall')
        ]
        if not supported:
            raise HTTPException(409, '所选店铺未配置目标平台：淘宝/天猫')
        platform = (
            body.target_platform
            if body.target_platform in supported
            else record.platform
            if record.platform in supported
            else supported[0]
        )
        mode = body.endpoint_mode
        if (
            body.target_platform is not None
            and body.target_platform != platform
        ):
            mode = 'v2'
        mode = _normalize_mode(platform, mode)
        try:
            submit_endpoints.submit_url(platform, mode)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        stores.append((store, platform, mode))

    filter_cfg, fix_cfg = _parse_filter_fix(body.filter_config, body.fix_config)
    release = fix_cfg.release_images
    if release.upload_route not in configured_routes():
        raise HTTPException(
            400, f'图片上传线路 {release.upload_route.name} 尚未验证'
        )
    local_settings = bool(
        body.listing_by_store
        or body.sku_mapping_by_store
        or body.cat_prop_by_store
        or release.model_fields_set
    )
    if channel not in ('local', 'duotao') and local_settings:
        raise HTTPException(
            400, '所选通道尚未验证本地发布设置，不会忽略设置提交'
        )
    created_records = []
    for store, platform, norm_mode in stores:
        state = _build_state_from_record(
            record,
            target_platform=platform,
            overrides=body.overrides,
        )
        filter_outcome = run_filters(state, filter_cfg)
        fixed = apply_fix_chain(
            filter_outcome.filtered_state,
            fix_cfg,
            context=FixContext(target_platform=platform),
        )
        filter_summary = {
            'passed': filter_outcome.passed,
            'reasons': list(filter_outcome.reasons),
            'dropped_sku_paths': list(filter_outcome.dropped_sku_paths),
        }
        fix_log = [{'fix': name} for name in fixed.applied]
        route_url = submit_endpoints.publish_page_url(
            platform,
            category_id=fixed.state.cateId,
        )
        if not filter_outcome.passed:
            rec = await create_publish_record(
                db,
                collected_item=record,
                store_id=store.id,
                store_name=store.name,
                target_platform=platform,
                endpoint_mode=norm_mode,
                status='filtered',
                payload=fixed.payload,
                filter_result=filter_summary,
                fix_log=fix_log,
                error='；'.join(filter_outcome.reasons),
            )
            created_records.append(rec)
            continue

        pending = None
        if not body.dry_run:
            pending = await existing_publish_record(db, record, store.id, platform)
            if pending is not None:
                if pending.status == 'failed':
                    pending.status = 'awaiting_verification'
                    await db.commit()
                    await db.refresh(pending)
                if pending.status in ('published', 'awaiting_verification'):
                    created_records.append(pending)
                    continue
                if not body.resume_description or channel not in ('local', 'duotao'):
                    pending.error = '商品已创建，请继续补详情；请勿重复发布'
                    created_records.append(pending)
                    continue
            if body.resume_description and pending is None:
                raise HTTPException(409, '未找到可补详情的已建商品')
        page = None
        opened = None
        cleanup = None
        if channel not in ('cloud', 'xwb') and not body.dry_run:
            failure: dict[str, str] = {}
            try:
                opened, cleanup = await resolve_action_session(
                    store,
                    route_url=route_url,
                    resolver=resolve_session_for_store,
                    start_db=db,
                    failure_reason=lambda reason, *, record=failure: (
                        record.update(reason=reason)
                    ),
                )
            except StoreBrowserStartError as exc:
                rec = await create_publish_record(
                    db,
                    collected_item=record,
                    store_id=store.id,
                    store_name=store.name,
                    target_platform=platform,
                    endpoint_mode=norm_mode,
                    status='failed',
                    payload=fixed.payload,
                    filter_result=filter_summary,
                    fix_log=fix_log,
                    error=str(exc),
                )
                created_records.append(rec)
                continue
            if opened is None or opened.driver is None:
                error = (
                    LOGIN_REQUIRED_MESSAGE
                    if failure.get('reason') == 'login_redirect'
                    else f'店铺 {store.name} 没有可用的已登录浏览器会话'
                )
                rec = await create_publish_record(
                    db,
                    collected_item=record,
                    store_id=store.id,
                    store_name=store.name,
                    target_platform=platform,
                    endpoint_mode=norm_mode,
                    status='failed',
                    payload=fixed.payload,
                    filter_result=filter_summary,
                    fix_log=fix_log,
                    error=error,
                )
                created_records.append(rec)
                continue
            page = _page_from_driver(opened.driver)

        holder: dict[str, Any] = {}
        save_checkpoint = _publish_checkpointer(
            db,
            record,
            channel,
            store,
            platform,
            norm_mode,
            fixed,
            filter_summary,
            fix_log,
            holder,
        )

        try:
            if channel in ('local', 'duotao'):
                uploader = (
                    await url_picture_uploader(
                        page,
                        route=release.upload_route,
                        folder_id=release.pic_upload_path,
                    )
                    if page is not None
                    else None
                )
                local_type = (
                    LocalQianniuChannel if channel == 'local' else DuotaoChannel
                )
                adapter = local_type(
                    platform=platform,
                    mode=norm_mode,
                    picture_uploader=uploader,
                )
            elif channel == 'legacy':
                loader = (
                    await url_image_loader(page) if page is not None else None
                )
                adapter = _build_submit_adapter(
                    body.form_fields, loader, page=page
                )
            else:
                adapter = channel_adapter
            auto_solve = (
                is_captcha_auto_solve_enabled()
                if body.auto_solve_slider is None
                else (
                    is_captcha_auto_solve_enabled() and body.auto_solve_slider
                )
            )
            if body.dry_run:
                dry_fn = getattr(adapter, 'dry_run_publish', None)
                if callable(dry_fn):
                    exec_res = dry_fn(
                        state,
                        filter_config=filter_cfg,
                        fix_config=fix_cfg,
                        target_platform=platform,
                        endpoint_mode=norm_mode,
                        **(
                            {'store_name': body.xwb_store_name or store.name}
                            if channel == 'xwb'
                            else {
                                'listing': body.listing_by_store.get(store.id)
                            }
                            if channel in ('local', 'duotao')
                            else {}
                        ),
                    )
                else:
                    exec_res = await adapter.execute_publish(
                        None,
                        state,
                        filter_config=filter_cfg,
                        fix_config=fix_cfg,
                        target_platform=platform,
                        endpoint_mode=norm_mode,
                        dry_run=True,
                        auto_solve_slider=auto_solve,
                    )
            else:
                extra_kwargs: dict[str, Any] = {}
                if channel in ('local', 'duotao'):
                    extra_kwargs = {
                        'listing': body.listing_by_store.get(store.id),
                        'sku_mapping': body.sku_mapping_by_store.get(store.id),
                        'cat_prop_defaults': await load_store_category_props(
                            db, store.id, str(fixed.state.cateId or '')
                        ),
                        'cat_prop_overrides': body.cat_prop_by_store.get(store.id),
                        'on_created': save_checkpoint,
                        'on_checkpoint': save_checkpoint,
                        'on_submitting': partial(
                            save_checkpoint, LocalPublishResult('awaiting_verification')
                        ),
                    }
                    if body.resume_description and pending is not None:
                        extra_kwargs['existing_item_id'] = (
                            pending.target_item_id
                        )
                        payload = json.loads(pending.payload_json or '{}')
                        if isinstance(payload, dict) and payload:
                            extra_kwargs['saved_payload'] = payload
                        check = payload.get('receipt_check') or {}
                        if check.get('needs_backfill'):
                            extra_kwargs['saved_description'] = (
                                DescriptionInput(
                                    check.get('pc'), check.get('mobile')
                                )
                            )
                        saved_shelf = (payload.get('listing') or {}).get(
                            'shelf_status'
                        )
                        if saved_shelf in ('onsale', 'instock'):
                            extra_kwargs['listing'] = ListingChoices(
                                shelf_status=saved_shelf
                            )
                        holder['record'] = pending
                elif channel == 'xwb':
                    extra_kwargs = {
                        'store_name': body.xwb_store_name or store.name,
                    }
                exec_res = await adapter.execute_publish(
                    page,
                    state,
                    filter_config=filter_cfg,
                    fix_config=fix_cfg,
                    target_platform=platform,
                    endpoint_mode=norm_mode,
                    dry_run=False,
                    auto_solve_slider=auto_solve,
                    **extra_kwargs,
                )
            err_msg = (
                '；'.join(exec_res.reasons)
                if exec_res.status != 'published' and exec_res.reasons
                else None
            )
            details = {
                'status': (
                    'awaiting_verification'
                    if getattr(exec_res, 'creation_unconfirmed', False)
                    else exec_res.status
                ),
                'fix_log': _publish_log(exec_res, channel, fix_log),
                'gate_code': exec_res.gate_code.value
                if exec_res.gate_code
                else None,
                'error': err_msg,
                'response_status': getattr(exec_res, 'response_status', None),
                'response_body': getattr(exec_res, 'response_body', None),
            }
            if (checkpoint := holder.get('record')) is not None:
                rec = await complete_publish_record(
                    db, checkpoint, **details,
                    target_item_id=exec_res.item_new_id,
                    payload=exec_res.payload,
                )
            else:
                rec = await create_publish_record(
                    db,
                    collected_item=record,
                    store_id=store.id,
                    store_name=store.name,
                    target_platform=platform,
                    endpoint_mode=norm_mode,
                    payload=exec_res.payload or fixed.payload,
                    filter_result=filter_summary,
                    target_item_id=exec_res.item_new_id,
                    **details,
                )
            created_records.append(rec)
        except Exception as exc:
            logger.info(
                'publish via %s failed: %s', store.id, type(exc).__name__
            )
            if (checkpoint := holder.get('record')) is not None:
                created_records.append(checkpoint)
                continue
            rec = await create_publish_record(
                db,
                collected_item=record,
                store_id=store.id,
                store_name=store.name,
                target_platform=platform,
                endpoint_mode=norm_mode,
                status='failed',
                payload=fixed.payload,
                filter_result=filter_summary,
                fix_log=fix_log,
                error=f'{type(exc).__name__}: {exc}',
            )
            created_records.append(rec)
        finally:
            if cleanup is not None:
                await cleanup()

    pub_map = await published_stores_by_collected_ids(db, [record])
    return {
        'collected_item_id': record.id,
        'results': [serialize_publish_record(r) for r in created_records],
        'published_stores': pub_map.get(record.id, []),
    }


class ReceiptCheck(BaseModel):
    target_item_id: str | None = None


@publish_router.post('/records/{record_id}/confirm-created')
async def confirm_created(
    record_id: str,
    body: ReceiptCheck,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return await _record_receipt_check(
        db, record_id, user, body.target_item_id, created=True
    )


@publish_router.post('/records/{record_id}/confirm-not-created')
async def confirm_not_created(
    record_id: str,
    body: ReceiptCheck = Body(default_factory=ReceiptCheck),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return await _record_receipt_check(
        db, record_id, user, body.target_item_id, created=False
    )


async def _record_receipt_check(db, record_id, user, target_id, *, created):
    if user.role == AI_BOT_ROLE:
        raise HTTPException(403, '请由店铺操作员核查发布结果')
    row = await db.get(PublishRecord, record_id)
    if row is None:
        raise HTTPException(404, '发布记录不存在')
    key = (row.source_platform, row.source_item_id, row.store_id)
    if key in _active_publishes:
        raise HTTPException(409, '该商品的发布任务仍在处理')
    _active_publishes.add(key)
    try:
        checked_payload = json.loads(row.payload_json or '{}')
        check = (
            checked_payload.get('receipt_check')
            if isinstance(checked_payload, dict)
            else None
        )
        needs_backfill = (
            not isinstance(check, dict)
            or check.get('needs_backfill') is not False
        )
        confirmed = await resolve_publish_receipt(
            db,
            record_id,
            target_id,
            created=created,
            needs_backfill=needs_backfill,
        )
    finally:
        _active_publishes.discard(key)
    if confirmed is None:
        raise HTTPException(409, '回执商品 ID 不一致或记录已处理，请刷新核对')
    return serialize_publish_record(confirmed)


@publish_router.get('/records')
async def list_publish_history(
    collected_item_id: str | None = Query(None),
    store_id: str | None = Query(None),
    source_url: str | None = Query(None),
    source_item_id: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """List publish records filtered by record, store, or source link."""
    rows = await list_publish_records(
        db,
        collected_item_id=collected_item_id,
        store_id=store_id,
        source_url=source_url,
        source_item_id=source_item_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return [serialize_publish_record(row) for row in rows]
