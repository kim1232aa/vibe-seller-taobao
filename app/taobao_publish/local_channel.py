"""Local Qianniu publish using a separate native submit body.

The reference code identifies the outer form fields and headers. The Taobao
v2 page's submit binding identifies its native inner model: page defaults
plus values from declared controls. The editor DTO is used for previews and
records, not as the native ``jsonBody``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from app.main_3_4.http_qianniu import UploadedImage
from app.taobao_publish import (
    form_post,
    page_models,
    submit_endpoints,
    warehouse,
)
from app.taobao_publish.cat_prop_matching import (
    FieldMatchError,
    prepare_create_fields,
)
from app.taobao_publish.category_options import target_property_model
from app.taobao_publish.filters import FilterConfig, run_filters
from app.taobao_publish.fixes import (
    FixChainResult,
    FixConfig,
    FixContext,
    ReleaseImages,
    apply_fix_chain,
)
from app.taobao_publish.listing_options import (
    ListingChoices,
    ListingOptionError,
    ShelfStatus,
    apply_listing_choices,
    apply_shelf_status,
    wait_publish_form_settled,
    with_shelf_status,
)
from app.taobao_publish.local_images import (
    PictureUpload,
    PictureUploader,
    RehostedState,
    picture_url,
    rehost_state,
    upload_picture,
)
from app.taobao_publish.payload_dto import GoodsState
from app.taobao_publish.release_content import (
    DescriptionInput,
    description_input,
    rewrite_descriptions,
)
from app.taobao_publish.sku_matching import (
    apply_sku_mapping,
    custom_sku_form,
    has_custom_sku_schema,
    has_target_sku_schema,
)
from app.taobao_publish.submit_contract import GateCode

DEFAULT_TIMEOUT_S = 45
_REQUIRED_SUBMIT_HEADERS = ('x-gpf-renderid', 'x-xsrf-token')
_LISTING_SLOTS = (
    'tbExtractWay',
    'tmExtractWay',
    'shippingArea',
    'startTime',
    'shelfTime',
    'shopcat',
    'tmDeliveryTime',
    'subStock',
)
_NATIVE_GLOBAL_KEYS = {
    'catId',
    'jsonBody',
    'itemId',
    'copyItem',
    'copyItemNewId',
    'sourceItemId',
    'sourceType',
    'commendItem',
    'copyItemMode',
}


@dataclass(frozen=True)
class LocalPublishResult:
    status: str
    item_new_id: str | None = None
    reasons: tuple[str, ...] = ()
    payload: dict[str, Any] | None = None
    applied: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()
    gate_code: GateCode | None = None
    response_status: int | None = None
    response_body: str | None = None
    missing_props: tuple[dict[str, Any], ...] = ()
    creation_unconfirmed: bool = False


def _gate(code: str | None) -> GateCode | None:
    if not code:
        return None
    try:
        return GateCode(code)
    except ValueError:
        return None


def _missing_header_detail(names: tuple[str, ...]) -> str:
    return f'（缺少请求头：{"、".join(names)}）' if names else ''


def _local_header_failure(response: Mapping[str, Any]) -> str:
    names = response.get('missing_headers')
    if not isinstance(names, tuple):
        return ''
    return _missing_header_detail(
        tuple(name for name in _REQUIRED_SUBMIT_HEADERS if name in names)
    )


class LocalQianniuChannel:
    """Build the native body from page bindings and prepared goods state."""

    def __init__(
        self,
        *,
        platform: str = 'taobao',
        mode: str = 'v2',
        timeout_s: float = DEFAULT_TIMEOUT_S,
        picture_uploader: PictureUploader | None = None,
    ) -> None:
        self._platform = platform
        self._mode = mode
        self._timeout = timeout_s
        self._uploader = picture_uploader

    def dry_run_publish(
        self,
        state: GoodsState | Mapping[str, Any],
        *,
        filter_config: FilterConfig | Mapping[str, Any] | None = None,
        fix_config: FixConfig | Mapping[str, Any] | None = None,
        target_platform: str = 'taobao',
        listing: ListingChoices | None = None,
        **_ignored: Any,
    ) -> LocalPublishResult:
        """Build draft payload without opening or touching a browser page."""
        outcome = run_filters(state, filter_config)
        if not outcome.passed:
            return LocalPublishResult(
                'filtered', reasons=tuple(outcome.reasons)
            )
        config = fix_config
        if not isinstance(config, FixConfig):
            config = FixConfig.model_validate(config or {})
        context = FixContext(target_platform=target_platform)
        fixed = apply_fix_chain(outcome.filtered_state, config, context=context)
        return LocalPublishResult(
            'draft',
            payload=with_shelf_status(
                fixed.payload,
                listing.shelf_status if listing else None,
            ),
            applied=fixed.applied,
            unsupported=fixed.unverified,
        )

    async def execute_publish(
        self,
        page: Any,
        state: GoodsState | Mapping[str, Any],
        *,
        filter_config: FilterConfig | Mapping[str, Any] | None = None,
        fix_config: FixConfig | Mapping[str, Any] | None = None,
        target_platform: str = 'taobao',
        endpoint_mode: str = 'v2',
        dry_run: bool = False,
        auto_solve_slider: bool = False,
        listing: ListingChoices | None = None,
        sku_mapping: dict[str, dict[str, str]] | None = None,
        cat_prop_overrides: Mapping[str, Any] | None = None,
        cat_prop_defaults: Mapping[str, Any] | None = None,
        on_submitting: Callable[[], Awaitable[None]] | None = None,
        on_created: Callable[[LocalPublishResult], Awaitable[None]]
        | None = None,
        on_checkpoint: Callable[[LocalPublishResult], Awaitable[None]] | None = None,
        existing_item_id: str | None = None,
        saved_description: DescriptionInput | None = None,
        saved_payload: dict[str, Any] | None = None,
        **_ignored: Any,
    ) -> LocalPublishResult:
        if dry_run:
            return self.dry_run_publish(
                state,
                filter_config=filter_config,
                fix_config=fix_config,
                target_platform=target_platform,
                listing=listing,
            )
        outcome = run_filters(state, filter_config)
        if not outcome.passed:
            return LocalPublishResult(
                'filtered', reasons=tuple(outcome.reasons)
            )
        config = fix_config
        if not isinstance(config, FixConfig):
            config = FixConfig.model_validate(config or {})
        context = FixContext(target_platform=target_platform)
        fixed = apply_fix_chain(outcome.filtered_state, config, context=context)
        return await self._submit(
            page,
            fixed,
            target_platform=target_platform,
            endpoint_mode=endpoint_mode,
            auto_solve_slider=auto_solve_slider,
            config=config,
            listing=listing,
            sku_mapping=sku_mapping,
            cat_prop_overrides=cat_prop_overrides,
            cat_prop_defaults=cat_prop_defaults,
            on_submitting=on_submitting,
            on_created=on_created,
            on_checkpoint=on_checkpoint,
            existing_item_id=existing_item_id,
            saved_description=saved_description,
            saved_payload=saved_payload,
        )

    async def _submit(
        self,
        page: Any,
        fixed: FixChainResult,
        *,
        target_platform: str,
        endpoint_mode: str,
        auto_solve_slider: bool,
        config: FixConfig,
        listing: ListingChoices | None,
        sku_mapping: dict[str, dict[str, str]] | None,
        cat_prop_overrides: Mapping[str, Any] | None,
        cat_prop_defaults: Mapping[str, Any] | None,
        on_submitting: Callable[[], Awaitable[None]] | None,
        on_created: Callable[[LocalPublishResult], Awaitable[None]] | None,
        on_checkpoint: Callable[[LocalPublishResult], Awaitable[None]] | None,
        existing_item_id: str | None,
        saved_description: DescriptionInput | None = None,
        saved_payload: dict[str, Any] | None = None,
    ) -> LocalPublishResult:
        if existing_item_id:
            return await self._resume_description(
                page,
                fixed,
                target_platform=target_platform,
                endpoint_mode=endpoint_mode,
                config=config,
                listing=listing,
                item_id=existing_item_id,
                saved_description=saved_description,
                saved_payload=saved_payload,
                on_checkpoint=on_checkpoint,
            )
        state = fixed.state
        endpoint = submit_endpoints.submit_url(target_platform, endpoint_mode)
        url = submit_endpoints.publish_page_url(
            target_platform,
            category_id=state.cateId,
        )
        nav = await page.goto(url, wait_until='domcontentloaded')
        html = await page.content()
        gate = form_post.classify_gate(
            html, status=int(getattr(nav, 'status', 0) or 0)
        )
        if not gate and not submit_endpoints.same_origin(
            page.url.split('#', 1)[0],
            url,
        ):
            gate = 'header_unavailable'
        if gate:
            return LocalPublishResult(
                'gate_required',
                reasons=(f'发布页需要人工处理：{gate}',),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=fixed.unverified,
                gate_code=_gate(gate),
                response_body=None,
            )
        model = await page.evaluate(page_models.EXTRACT_MODELS_JS)
        if not isinstance(model, Mapping) or not model.get('found'):
            return LocalPublishResult(
                'gate_required',
                reasons=(
                    '发布页未提供 models.formValues：'
                    '请在该店铺手动打开一次发布页后再试',
                ),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=fixed.unverified,
                gate_code=GateCode.HEADER_UNAVAILABLE,
            )
        await wait_publish_form_settled(page)
        form_values = model.get('formValues')
        if not isinstance(form_values, Mapping):
            return LocalPublishResult(
                'gate_required',
                reasons=('发布页 formValues 不是对象',),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=fixed.unverified,
                gate_code=GateCode.HEADER_UNAVAILABLE,
            )

        schema = page_models.declared_submit_schema(model, endpoint)
        auction_type = page_models.read_initial_auction_type(model)
        raw_globals = model.get('submitGlobals')
        submit_globals = (
            dict(raw_globals) if isinstance(raw_globals, Mapping) else {}
        )
        initial_values = form_values
        try:
            if auction_type is None:
                raise ListingOptionError('发布页未提供 auctionType，未提交。')
            if listing is None or listing.freight_template is None:
                template = (config.yun_fei or {}).get('name')
                if isinstance(template, str) and template.strip():
                    listing = (listing or ListingChoices()).model_copy(
                        update={'freight_template': template.strip()},
                    )
            form_values = await apply_listing_choices(
                page, form_values, listing, submit_schema=schema
            )
            custom_sku = has_custom_sku_schema(model)
            sku_param_defs: list[dict[str, Any]] = []
            if custom_sku:
                sku_param_defs = await page_models.read_sku_param_defs(page)
                custom_sku_form(
                    state,
                    model,
                    sku_mapping,
                    sku_param_defs=sku_param_defs,
                )
            elif sku_mapping or has_target_sku_schema(model):
                model = await target_property_model(
                    page,
                    target_platform,
                    state.cateId,
                    model,
                )
                state = apply_sku_mapping(state, model, sku_mapping)
            fields = await prepare_create_fields(
                page,
                state,
                form_values,
                schema,
                cat_prop_overrides=cat_prop_overrides,
                cat_prop_defaults=cat_prop_defaults,
            )
        except ListingOptionError as exc:
            return LocalPublishResult(
                'failed',
                reasons=(str(exc),),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=fixed.unverified
                + (exc.unsupported if isinstance(exc, FieldMatchError) else ()),
                missing_props=(
                    exc.missing_props
                    if isinstance(exc, FieldMatchError)
                    else ()
                ),
            )

        # Direct callers without an uploader may already have seller pictures.
        # The publish router always supplies a real uploader for collected URLs.
        description = description_input(state, config.release_images)
        has_description = self._uploader is not None and (
            description.pc is not None or description.mobile is not None
        )
        shelf_status = listing.shelf_status if listing else None
        payload = {
            **with_shelf_status(fixed.payload, shelf_status),
            'receipt_check': {
                'needs_backfill': has_description,
                'pc': description.pc,
                'mobile': description.mobile,
            },
        }
        pictures = RehostedState(state)
        if self._uploader is not None:
            pictures = await rehost_state(state, self._uploader)
            payload['image_receipts'] = [row.to_record() for row in pictures.transfers]
            if pictures.failures:
                return LocalPublishResult(
                    'failed',
                    reasons=pictures.failures,
                    payload=payload,
                    applied=fixed.applied,
                    unsupported=fixed.unverified,
                )
            state = pictures.state
        if not state.mainImage:
            return LocalPublishResult(
                'failed',
                reasons=('缺少可提交的 1:1 主图',),
                payload=payload,
                applied=fixed.applied,
                unsupported=fixed.unverified,
            )
        create_state = state.model_dump()
        if has_description or config.release_images.no_pc_pic:
            create_state['description'] = []
        sku_fields = (
            custom_sku_form(
                state,
                model,
                sku_mapping,
                sku_param_defs=sku_param_defs,
            )
            if custom_sku
            else None
        )
        json_body, applied, unsupported = page_models.merge_form_values(
            form_values,
            create_state,
            platform=target_platform,
            sku_fields=sku_fields,
            submit_schema=schema,
            square_pictures=pictures.square,
            portrait_pictures=pictures.portrait,
        )
        json_body.update(fields.values, auctionType=auction_type)
        try:
            cleared = _clear_disabled_descriptions(
                json_body, config.release_images
            )
        except ValueError as exc:
            return LocalPublishResult(
                'failed',
                reasons=(str(exc),),
                payload=fixed.payload,
                applied=tuple(applied),
                unsupported=tuple(unsupported),
            )
        applied.extend(key for key in cleared if key not in applied)
        applied.extend(
            name
            for name in (*fields.values, 'auctionType')
            if name not in applied
        )
        unsupported.extend(fields.unsupported)
        notes = (
            *(f'默认值：{item}' for item in fields.defaulted),
            *(f'人工覆盖：{item}' for item in fields.overrides),
        )
        missing = [
            error['path']
            for error in page_models.validate_form_values(json_body)['errors']
        ]
        if not {
            'images',
            'mainImagesGroup',
            'mainImagesGroup.images',
        }.intersection(applied):
            missing.append('mainImagesGroup.images / images')
        if missing:
            return LocalPublishResult(
                'gate_required',
                reasons=('发布页模型缺少必填槽位：' + ', '.join(missing),),
                payload=fixed.payload,
                applied=tuple(applied),
                unsupported=tuple(unsupported) + fixed.unverified,
                gate_code=GateCode.HEADER_UNAVAILABLE,
            )

        native_keys = {name.split('.', 1)[0] for name in applied}
        for slot_key in _LISTING_SLOTS:
            if slot_key in json_body and json_body[
                slot_key
            ] != initial_values.get(slot_key):
                native_keys.add(slot_key)
        native_updates = {
            key: json_body[key] for key in native_keys if key in json_body
        }

        async def before_submit() -> None:
            if on_checkpoint is not None:
                await on_checkpoint(LocalPublishResult(
                    'awaiting_verification', payload=payload,
                    applied=tuple(applied), unsupported=tuple(unsupported),
                ))
            elif on_submitting is not None:
                await on_submitting()

        response = await self._post(
            page,
            endpoint,
            html,
            json_body,
            state,
            target_platform,
            item_id=None,
            submit_globals=submit_globals,
            native_updates=native_updates,
            preserve_description=bool(
                cleared and config.release_images.no_pc_pic
            ),
            on_submitting=before_submit,
        )
        created = self._read_response(
            response, state, fixed, applied, unsupported
        )
        created = replace(
            created, payload=payload,
            reasons=tuple(dict.fromkeys((*created.reasons, *notes))),
        )
        if created.creation_unconfirmed or created.item_new_id is None or not has_description:
            return created
        try:
            checkpoint = replace(created, status='item_created')
            if on_created is not None:
                await on_created(checkpoint)
            elif on_checkpoint is not None:
                await on_checkpoint(checkpoint)
            return await self._backfill(
                page,
                endpoint,
                state,
                target_platform,
                description,
                created,
                shelf_status=shelf_status,
                on_checkpoint=on_checkpoint,
            )
        except Exception as exc:
            return self._backfill_failed(
                created,
                f'详情回填未确认（{type(exc).__name__}），请勿重复发布',
            )

    async def _post(
        self,
        page: Any,
        endpoint: str,
        html: str,
        json_body: Mapping[str, Any],
        state: GoodsState,
        platform: str,
        *,
        item_id: str | None,
        submit_globals: Mapping[str, Any] | None = None,
        native_updates: Mapping[str, Any] | None = None,
        preserve_description: bool = False,
        on_submitting: Callable[[], Awaitable[None]] | None = None,
    ) -> Any:
        page_url = page.url
        if not submit_endpoints.same_origin(page_url, endpoint):
            raise ValueError('发布页已离开目标站点')
        headers, redactions = await self._headers(
            page, page_url, html, endpoint
        )
        missing = tuple(
            name for name in _REQUIRED_SUBMIT_HEADERS if not headers.get(name)
        )
        if missing:
            return {
                'status': 419,
                'body': '失败: TbSubmitHeaders'
                + _missing_header_detail(missing),
                'missing_headers': missing,
            }
        headers = submit_endpoints.submit_request_headers(headers)
        fields = self._fields(
            json_body,
            state,
            platform,
            item_id=item_id,
            submit_globals=submit_globals,
        )
        fields.extend(
            await self._extra_fields(
                page,
                json_body,
                state,
                platform,
                item_id=item_id,
            )
        )
        extra_data = {
            key: val for key, val in fields if key not in _NATIVE_GLOBAL_KEYS
        }
        if item_id:
            extra_data['itemId'] = item_id
            extra_data['copyItemMode'] = submit_endpoints.COPY_ITEM_MODE_EDIT
        if on_submitting is not None:
            await on_submitting()
        native = await page.evaluate(
            page_models.NATIVE_SUBMIT_JS,
            {
                'expectedUrl': endpoint,
                'values': (
                    dict(native_updates)
                    if native_updates is not None
                    else dict(json_body)
                ),
                'extraData': extra_data,
                'preserveEditorState': preserve_description or bool(
                    native_updates and 'descRepublicOfSell' in native_updates
                ),
            },
        )
        if isinstance(native, Mapping):
            if native.get('available') is True:
                return {**native, 'redactions': redactions}
            reason = native.get('reason') or 'unexpected_native_result'
        else:
            reason = (
                'empty_native_result'
                if native is None
                else 'unreadable_native_result'
            )
        if reason != 'page_runtime_missing':
            return self._native_unavailable(reason, redactions, native)
        response = await page.evaluate(
            form_post.POST_FORM_JS,
            {
                'url': endpoint,
                'documentUrl': page_url,
                'body': submit_endpoints.build_submit_form_body(fields),
                'timeoutMs': int(self._timeout * 1000),
                'headers': headers,
            },
        )
        if isinstance(response, Mapping):
            return {**response, 'redactions': redactions}
        return response

    @staticmethod
    def _native_unavailable(
        reason: Any, redactions: Mapping[str, str], native: Any
    ) -> dict[str, Any]:
        detail: dict[str, Any] = {'reason': reason}
        if isinstance(native, Mapping):
            for key in ('component', 'components', 'resolvedUrl'):
                if native.get(key) is not None:
                    detail[key] = native[key]
        return {
            'status': 422,
            'body': json.dumps(
                {
                    'success': False,
                    'errMsg': f'发布页原生提交契约不匹配：{reason}',
                    **detail,
                },
                ensure_ascii=False,
            ),
            'redactions': dict(redactions),
        }

    @staticmethod
    def _backfill_failed(
        created: LocalPublishResult,
        *reasons: str,
        gate: str | None = None,
    ) -> LocalPublishResult:
        return replace(
            created,
            status='needs_desc_backfill',
            reasons=reasons,
            gate_code=_gate(gate),
        )

    async def _resume_description(
        self,
        page: Any,
        fixed: FixChainResult,
        *,
        target_platform: str,
        endpoint_mode: str,
        config: FixConfig,
        listing: ListingChoices | None,
        item_id: str,
        saved_description: DescriptionInput | None = None,
        saved_payload: dict[str, Any] | None = None,
        on_checkpoint: Callable[[LocalPublishResult], Awaitable[None]] | None = None,
    ) -> LocalPublishResult:
        """Edit one existing item; never open the create page."""
        state = fixed.state
        payload = saved_payload or fixed.payload
        description = saved_description or description_input(state, config.release_images)
        if description.pc is None and description.mobile is None:
            return LocalPublishResult(
                'needs_desc_backfill',
                item_new_id=item_id,
                reasons=('采集记录没有可回填的详情',),
                payload=payload,
            )
        created = LocalPublishResult(
            'item_created',
            item_new_id=item_id,
            payload=payload,
            applied=fixed.applied,
            unsupported=fixed.unverified,
        )
        return await self._backfill(
            page,
            submit_endpoints.submit_url(target_platform, endpoint_mode),
            state,
            target_platform,
            description,
            created,
            shelf_status=listing.shelf_status if listing else None,
            on_checkpoint=on_checkpoint,
        )

    async def _backfill(
        self,
        page: Any,
        endpoint: str,
        state: GoodsState,
        platform: str,
        description: DescriptionInput,
        created: LocalPublishResult,
        *,
        shelf_status: ShelfStatus | None,
        on_checkpoint: Callable[[LocalPublishResult], Awaitable[None]] | None = None,
    ) -> LocalPublishResult:
        item_id = created.item_new_id
        if item_id is None:
            raise ValueError('Missing create receipt')
        edit_url = submit_endpoints.publish_page_url(
            platform,
            item_id=item_id,
            category_id=state.cateId,
        )
        nav = await page.goto(edit_url, wait_until='domcontentloaded')
        html = await page.content()
        gate = form_post.classify_gate(
            html, int(getattr(nav, 'status', 0) or 0)
        )
        if gate:
            return self._backfill_failed(
                created, f'详情页需要人工处理：{gate}', gate=gate
            )
        if not submit_endpoints.same_origin(page.url, edit_url) or parse_qs(
            urlsplit(page.url).query
        ).get('itemId') != [item_id]:
            return self._backfill_failed(
                created, '未打开新商品编辑页，未回填详情'
            )
        await wait_publish_form_settled(page)
        model = await page.evaluate(page_models.EXTRACT_MODELS_JS)
        values = model.get('formValues') if isinstance(model, Mapping) else None
        if not isinstance(values, Mapping):
            return self._backfill_failed(created, '新商品编辑页缺少发布模型')
        has_shenbi = 'descForShenbiMobile' in values
        has_republic = isinstance(values.get('descRepublicOfSell'), Mapping)
        has_plain_desc = 'desc' in values
        missing: list[str] = []
        if description.pc is not None and not (
            has_shenbi or has_republic or has_plain_desc
        ):
            missing.append('descRepublicOfSell / descForShenbiMobile / desc')
        if description.mobile is not None and 'wirelessDesc' not in values:
            missing.append('wirelessDesc')
        if missing:
            return self._backfill_failed(
                created, '编辑页缺少详情槽：' + '、'.join(missing)
            )
        existing_payload = dict(created.payload or {})
        prior_receipts = [
            row
            for row in existing_payload.get('image_receipts') or ()
            if isinstance(row, Mapping)
        ]
        base_receipts = [
            row
            for row in prior_receipts
            if row.get('picture_type') not in ('pc_desc', 'mobile_desc')
        ]
        rewritten, desc_transfers, failures = await rewrite_descriptions(
            description,
            item_id,
            partial(upload_picture, self._uploader),
            previous=prior_receipts,
        )
        created = replace(
            created,
            payload={
                **existing_payload,
                'image_receipts': [
                    *base_receipts,
                    *(row.to_record() for row in desc_transfers),
                ],
            },
        )
        if rewritten is None:
            return self._backfill_failed(created, *failures)
        if on_checkpoint is not None:
            await on_checkpoint(created)
        values = deepcopy(dict(values))
        if shelf_status == 'instock':
            try:
                await apply_shelf_status(page, values, shelf_status)
            except ListingOptionError as exc:
                return self._backfill_failed(created, str(exc))
        applied = list(created.applied)
        backfill_updates: dict[str, Any] = {}
        if shelf_status == 'instock' and 'startTime' in values:
            backfill_updates['startTime'] = values['startTime']
        if rewritten.pc is not None:
            pc_urls = [picture_url(pic) for pic in rewritten.pc_pictures]
            if has_shenbi:
                container = values['descForShenbiMobile'].setdefault(
                    'descContainer', {}
                )
                cloned = _clone_desc_template(
                    container.get('nativeDetail'), pc_urls, item_id
                )
                container['detail'] = _wap_desc(rewritten.pc, pc_urls)
                container['nativeDetail'] = cloned or _wireless_desc_template(
                    rewritten.pc,
                    item_id,
                    pc_urls,
                )
                backfill_updates['descForShenbiMobile'] = values[
                    'descForShenbiMobile'
                ]
                applied.append('descForShenbiMobile.descContainer.nativeDetail')
            if has_republic:
                # The live page hides the old Shenbi slot. Its submit
                # redraw saves descRepublicOfSell, so every collected
                # image has to be written there with real metadata.
                rewritten_republic = _republic_desc(
                    values['descRepublicOfSell'],
                    rewritten.pc_pictures,
                )
                if rewritten_republic is None:
                    return self._backfill_failed(
                        created,
                        '新版详情（descRepublicOfSell）缺少图片尺寸或'
                        '提交结构，未写入',
                    )
                values['descRepublicOfSell'] = rewritten_republic
                backfill_updates['descRepublicOfSell'] = rewritten_republic
                applied.append('descRepublicOfSell.descPageCommitParam')
            elif not has_shenbi and has_plain_desc:
                values['desc'] = rewritten.pc
                backfill_updates['desc'] = rewritten.pc
                applied.append('desc')
        if rewritten.mobile is not None:
            values['wirelessDesc'] = (
                json.dumps(
                    rewritten.mobile, ensure_ascii=False, separators=(',', ':')
                )
                if isinstance(values['wirelessDesc'], str)
                else rewritten.mobile
            )
            backfill_updates['wirelessDesc'] = values['wirelessDesc']
            applied.append('wirelessDesc')
        response = await self._post(
            page,
            endpoint,
            html,
            values,
            state,
            platform,
            item_id=item_id,
            native_updates=backfill_updates,
        )
        status = (
            None
            if isinstance(response, Mapping) and response.get('status') is None
            else int(
                response.get('status') or 0
                if isinstance(response, Mapping)
                else 0
            )
        )
        text = (
            str(response.get('body') or '')
            if isinstance(response, Mapping)
            else ''
        )
        if status is not None or text:
            created = replace(
                created,
                response_status=status,
                response_body=submit_endpoints.diagnostic_body(
                    text, response.get('redactions', {})
                ),
            )
        gate = form_post.classify_gate(text, status or 0)
        data = submit_endpoints.parse_submit_response(text)
        confirmed = (
            not gate
            and (status is None or 200 <= status < 300)
            and not submit_endpoints.submit_data_has_error(data)
            and (
                any(
                    obj.get('success') is True or 'ret' in obj
                    for obj in submit_endpoints.submit_response_objects(data)
                )
                or warehouse.receipt_item(
                    data, str(state.sourceId), edited_id=item_id
                )
                == item_id
            )
        )
        if not confirmed:
            return self._backfill_failed(
                created,
                '商品已创建，详情编辑未确认；请勿重复发布'
                + (
                    _local_header_failure(response)
                    if isinstance(response, Mapping)
                    else ''
                ),
                gate=gate,
            )
        return replace(
            created,
            status='published',
            applied=tuple(applied),
        )

    async def _headers(
        self,
        page: Any,
        page_url: str,
        html: str,
        endpoint: str,
    ) -> tuple[dict[str, str], dict[str, str]]:
        cookies = await page.context.cookies() or ()
        headers = submit_endpoints.resolve_local_submit_headers(
            html, cookies, page_url=page_url, endpoint=endpoint
        )
        return headers, submit_endpoints.submit_response_redactions(
            html, cookies, headers, endpoint
        )

    @staticmethod
    def _fields(
        json_body: Mapping[str, Any],
        state: GoodsState,
        platform: str,
        *,
        item_id: str | None,
        submit_globals: Mapping[str, Any] | None = None,
    ) -> list[tuple[str, Any]]:
        fields: list[tuple[str, Any]] = [
            ('catId', state.cateId or ''),
            ('jsonBody', page_models.build_json_body(json_body)),
        ]
        # The page's own submit contract binds these to ``global.*``; send a
        # value only when the live page carries one.
        for name, key in (
            ('itemId', 'itemId'),
            ('copyItem', 'copyItem'),
            ('copyItemNewId', 'copyItemNewId'),
            ('sourceItemId', 'sourceItemId'),
            ('sourceType', 'sourceType'),
            ('commendItem', 'commendItem'),
        ):
            value = (submit_globals or {}).get(key)
            if value is not None and str(value).strip():
                fields.append((name, str(value)))
        if item_id:
            fields.append(('itemId', item_id))
            fields.append((
                'copyItemMode',
                submit_endpoints.COPY_ITEM_MODE_EDIT,
            ))
        if platform == 'tmall':
            # Submit writes a 4-byte "null" for each of these, not "true".
            fields.extend(
                (flag, 'null') for flag in submit_endpoints.TMALL_NULL_FLAGS
            )
        return fields

    async def _extra_fields(
        self,
        page: Any,
        json_body: Mapping[str, Any],
        state: GoodsState,
        platform: str,
        *,
        item_id: str | None,
    ) -> list[tuple[str, Any]]:
        """Channel-specific fields appended after the verified base set."""
        return []

    def _read_response(
        self,
        response: Any,
        state: GoodsState,
        fixed: FixChainResult,
        applied: list[str],
        unsupported: list[str],
    ) -> LocalPublishResult:
        if not isinstance(response, Mapping):
            return LocalPublishResult(
                'failed',
                reasons=('提交响应不可读，请在目标店铺核查',),
                payload=fixed.payload,
                applied=tuple(applied),
                unsupported=tuple(unsupported) + fixed.unverified,
                creation_unconfirmed=True,
            )
        raw_status = response.get('status')
        status = raw_status if type(raw_status) is int else None
        text = str(response.get('body') or '')
        tokens = response.get('redactions', {})
        receipt = LocalPublishResult(
            'failed',
            payload=fixed.payload,
            applied=tuple(applied),
            unsupported=tuple(unsupported) + fixed.unverified,
            response_status=status,
            response_body=submit_endpoints.diagnostic_body(text, tokens),
        )
        if gate := form_post.classify_gate(text, status=status or 0):
            return replace(
                receipt,
                status='gate_required',
                reasons=(
                    f'提交需要人工处理：{gate}'
                    + _local_header_failure(response),
                ),
                gate_code=_gate(gate),
            )
        if status == 0:
            detail = submit_endpoints.diagnostic_body(
                str(response.get('error') or '未收到提交回执'), tokens
            )
            return replace(
                receipt,
                reasons=(f'提交请求异常：{detail}；不要盲目重试',),
                creation_unconfirmed=response.get('request_not_sent') is not True,
            )
        source_id = str(state.sourceId)
        data, parsed = submit_endpoints.parse_submit_response_with_status(text)
        # The page's own submit pipeline exposes no HTTP status, so the body
        # alone decides. A page pre-allocated ``itemId`` is not a creation
        # receipt; only an explicit new-item ID is. (``warehouse.receipt_item``
        # is looser and is only evidenced for the same-store copy form.)
        no_status = status is None
        item_id = submit_endpoints.extract_created_item_id(
            data, source_id=source_id
        ) or _success_url_item(data, source_id)
        rejected = submit_endpoints.submit_data_has_error(
            data, include_unclassified=False
        )
        if (item_id and (rejected or (status or 0) >= 400)) or (
            submit_endpoints.has_unclassified_notice(data) and not rejected
        ):
            return replace(
                receipt,
                status='awaiting_verification',
                item_new_id=item_id,
                creation_unconfirmed=True,
                reasons=(
                    '回执需要核查，请在目标店铺确认后继续。'
                    + _error_text(data, tokens),
                ),
            )
        error = ''
        if data is not None and (rejected or (status or 0) >= 400):
            error = '提交返回失败：' + _error_text(data, tokens)
        if no_status or 200 <= status < 300:
            if item_id and not error:
                return replace(receipt, status='published', item_new_id=item_id)
            detail = submit_endpoints.describe_submit_response(
                data, status=status, json_parsed=parsed, source_id=source_id
            )
            label = error or '提交未返回新商品 ID'
            return replace(
                receipt,
                reasons=(f'{label}（{detail}）；不要盲目重试',),
                creation_unconfirmed=not error,
            )
        return replace(
            receipt,
            reasons=(error or '提交未返回新商品 ID；不要盲目重试',),
            creation_unconfirmed=status == 408 or status >= 500,
        )


_JS_MAX_SAFE_INT = 2**53 - 1
_DEFAULT_BASE_WIDTH = 620
_DEFAULT_SPLIT_HEIGHT = 960
_CDN_CROP_RE = re.compile(r'~crop,(\d+),(\d+),(\d+),(\d+)~')
_CDN_TILDE_RE = re.compile(r'~(.*)~')
_GIF_URL_RE = re.compile(r'\.gif(?:\?|#|$)', re.IGNORECASE)


def _clear_disabled_descriptions(
    form: dict, options: ReleaseImages
) -> list[str]:
    cleared = []
    if options.no_pc_pic:
        for key in ('desc', 'tmDescription'):
            if isinstance(form.get(key), str):
                form[key] = ''
                cleared.append(key)
        shenbi = form.get('descForShenbiMobile')
        container = (
            shenbi.get('descContainer') if isinstance(shenbi, dict) else None
        )
        if isinstance(container, dict):
            if 'detail' in container:
                container['detail'] = ''
            if 'nativeDetail' in container:
                raw = container['nativeDetail']
                parsed = (
                    json.loads(raw)
                    if isinstance(raw, str) and raw.strip()
                    else raw
                )
                if isinstance(parsed, dict) and parsed:
                    data = parsed.get('data')
                    if not isinstance(data, dict) or not isinstance(
                        data.get('children'), list
                    ):
                        raise ValueError('无法识别现有详情节点，未提交。')
                    data['children'] = []
                elif not isinstance(parsed, dict):
                    parsed = []
                container['nativeDetail'] = (
                    json.dumps(parsed, ensure_ascii=False)
                    if isinstance(raw, str)
                    else parsed
                )
            cleared.append('descForShenbiMobile')
        republic = form.get('descRepublicOfSell')
        if isinstance(republic, dict) and republic:
            empty = _republic_desc(republic, ())
            if empty is None:
                raise ValueError(
                    '无法识别当前详情模板，未能应用不传 PC 详情设置。'
                )
            form['descRepublicOfSell'] = empty
            cleared.append('descRepublicOfSell')
    if options.no_app_pic and 'wirelessDesc' in form:
        form['wirelessDesc'] = (
            '[]' if isinstance(form['wirelessDesc'], str) else []
        )
        cleared.append('wirelessDesc')
    return cleared


def _wap_desc(html: str, urls: Sequence[str] | None = None) -> str:
    sources = (
        list(urls)
        if urls is not None
        else [
            src
            for _, src in re.findall(
                r'<img\b[^>]*\bsrc=(["\'])(.*?)\1', html, re.IGNORECASE
            )
        ]
    )
    body = ''.join(f'<img>{src}</img>' for src in sources if src)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<wapDesc>{body}</wapDesc>'


def _js_safe_id(raw: str) -> int | str:
    if raw.isdigit():
        value = int(raw)
        if value <= _JS_MAX_SAFE_INT:
            return value
    return raw


def _positive_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _cdn_crop_url(url: str, x: int, y: int, width: int, height: int) -> str:
    crop = f'crop,{x},{y},{width},{height}'
    if _CDN_CROP_RE.search(url):
        return _CDN_CROP_RE.sub(f'~{crop}~', url, count=1)
    tilde = _CDN_TILDE_RE.search(url)
    if tilde is None:
        return url.replace('_!!', f'~{crop}~_!!', 1)
    parts = tilde.group(1).split('~')
    parts.insert(0, crop)
    return _CDN_TILDE_RE.sub(f'~{"~".join(parts)}~', url, count=1)


def _scale_box(node: Any, width: int, height: int) -> None:
    """Replace width and height wherever the page already stored them."""
    if not isinstance(node, dict):
        return
    for key, value in tuple(node.items()):
        if key in ('width', 'height') and type(value) in (int, float, str):
            node[key] = width if key == 'width' else height
        elif isinstance(value, dict) and key in (
            'boxStyle',
            'imgStyle',
            'size',
        ):
            _scale_box(value, width, height)


def _retarget_picture(
    node: Any,
    url: str,
    uploaded: UploadedImage | None,
    *,
    width: int,
    height: int,
) -> None:
    """Swap one picture URL through a copied page node; keep every other key."""
    if isinstance(node, dict):
        for key, value in tuple(node.items()):
            if key in ('picUrl', 'imgUrl', 'imageUrl', 'url') and isinstance(
                value, str
            ):
                node[key] = url
            elif key == 'background-image' and isinstance(value, str):
                node[key] = url
            elif key == 'imageUrls' and isinstance(value, list):
                node[key] = [url]
            elif (
                key == 'size'
                and uploaded is not None
                and uploaded.size > 0
                and type(value) in (int, float)
            ):
                node[key] = uploaded.size
            elif key == 'picMeta' and isinstance(value, dict):
                if uploaded is not None:
                    value['width'] = uploaded.width
                    value['height'] = uploaded.height
                    value['size'] = uploaded.size
                    value['id'] = _js_safe_id(uploaded.file_id)
                for meta_key, meta_val in tuple(value.items()):
                    if meta_key in ('picUrl', 'imgUrl', 'imageUrl', 'url') and (
                        isinstance(meta_val, str)
                    ):
                        value[meta_key] = url
            else:
                _retarget_picture(
                    value, url, uploaded, width=width, height=height
                )
        if uploaded is not None and width > 0 and height > 0:
            _scale_box(node, width, height)
    elif isinstance(node, list):
        for item in node:
            _retarget_picture(item, url, uploaded, width=width, height=height)


def _new_republic_group(
    group_id: str,
    comp_id: str,
    pic: UploadedImage,
    base_width: int,
    display_height: int,
) -> dict[str, Any]:
    return {
        'type': 'group',
        'hide': False,
        'bizCode': 0,
        'propertyPanelVisible': True,
        'level': 1,
        'boxStyle': {
            'background-color': '#ffffff',
            'width': base_width,
            'height': display_height,
        },
        'position': 'middle',
        'groupName': '模块',
        'scenario': 'wde',
        'components': [
            {
                'type': 'component',
                'level': 2,
                'sellerEditable': True,
                'boxStyle': {
                    'rotate': 0,
                    'z-index': 0,
                    'top': 0,
                    'left': 0,
                    'width': base_width,
                    'height': display_height,
                    'background-image': pic.url,
                },
                'componentName': '图片组件',
                'clipType': 'rect',
                'imgStyle': {
                    'top': 0,
                    'left': 0,
                    'width': base_width,
                    'height': display_height,
                },
                'picMeta': {
                    'width': pic.width,
                    'height': pic.height,
                    'size': pic.size,
                    'id': _js_safe_id(pic.file_id),
                },
                'isEdit': False,
                'componentType': 'pic',
                'componentId': comp_id,
                'groupId': group_id,
                'selected': False,
            }
        ],
        'groupId': group_id,
        'id': group_id,
        'bizName': '图文模块',
    }


def _new_republic_param(
    group_id: str,
    url: str,
    base_width: int,
    height: int,
    size: int,
    split_height: int,
) -> dict[str, Any]:
    return {
        'groupId': group_id,
        'width': base_width,
        'size': size,
        'imageUrls': [url],
        'splitHeight': split_height,
        'height': height,
        'originImg': True,
        'imageIds': [-1],
    }


def _crop_slices(
    url: str,
    uploaded: UploadedImage | None,
    *,
    base_width: int,
    param_height: int,
    split_height: int,
    use_cdn_crop: bool,
) -> list[tuple[str, int]]:
    if (
        not use_cdn_crop
        or uploaded is None
        or param_height <= split_height
        or '_!!' not in url
        or _GIF_URL_RE.search(url)
    ):
        return [(url, param_height)]
    slice_src_h = (uploaded.width * split_height) // base_width
    if slice_src_h <= 0:
        return [(url, param_height)]
    count = (uploaded.height + slice_src_h - 1) // slice_src_h
    if count <= 1:
        return [(url, param_height)]
    slices: list[tuple[str, int]] = []
    for idx in range(count):
        top = idx * slice_src_h
        seg_h = uploaded.height - top if idx == count - 1 else slice_src_h
        slice_url = _cdn_crop_url(url, 0, top, uploaded.width, seg_h)
        disp_h = max(
            1, (seg_h * base_width + uploaded.width - 1) // uploaded.width
        )
        slices.append((slice_url, disp_h))
    return slices


def _republic_desc(
    existing: Mapping[str, Any],
    pictures: Sequence[PictureUpload],
) -> dict[str, Any] | None:
    """Build ``descRepublicOfSell`` groups and params for every detail image.

    Preserves unknown page fields from existing template/param samples when
    present, and builds fresh ``805.js`` ``is.pic`` / ``En`` entries from
    uploaded ``UploadedImage`` receipts when the editor starts empty. Refuses
    to invent fake dimensions if an empty editor receives URL-only entries.
    """
    commit = existing.get('descPageCommitParam')
    if not isinstance(commit, Mapping):
        return None
    raw_template = commit.get('templateContent')
    if isinstance(raw_template, str) and raw_template.strip():
        try:
            template = json.loads(raw_template)
        except ValueError:
            return None
    elif raw_template in (None, ''):
        template = {'groups': [], 'sellergroups': []}
    else:
        return None
    if not isinstance(template, dict):
        return None
    raw_groups = template.get('groups')
    sample_group = (
        raw_groups[0]
        if isinstance(raw_groups, list)
        and raw_groups
        and isinstance(raw_groups[0], dict)
        else None
    )

    raw_detail = commit.get('detailParam')
    if (
        isinstance(raw_detail, str)
        and raw_detail.strip()
        and raw_detail.strip() != 'null'
    ):
        try:
            detail = json.loads(raw_detail)
        except ValueError:
            return None
    elif raw_detail in (None, '', 'null'):
        detail = {'params': []}
    else:
        return None
    if not isinstance(detail, dict):
        return None
    raw_params = detail.get('params')
    sample_param = (
        raw_params[0]
        if isinstance(raw_params, list)
        and raw_params
        and isinstance(raw_params[0], dict)
        else None
    )

    render_model = existing.get('descPageRenderModel')
    whole_config = (
        render_model.get('wholeConfigBO')
        if isinstance(render_model, Mapping)
        and isinstance(render_model.get('wholeConfigBO'), Mapping)
        else {}
    )
    base_width = (
        _positive_int(whole_config.get('width'))
        or _positive_int(
            (sample_group.get('boxStyle') or {}).get('width')
            if sample_group
            else None
        )
        or _DEFAULT_BASE_WIDTH
    )
    split_height = (
        _positive_int(whole_config.get('splitHeight'))
        or _positive_int(
            sample_param.get('splitHeight') if sample_param else None
        )
        or _DEFAULT_SPLIT_HEIGHT
    )
    use_cdn_crop = bool(whole_config.get('useCdnCrop'))

    groups: list[dict[str, Any]] = []
    params: list[dict[str, Any]] = []
    total_height = 0
    for index, picture in enumerate(pictures, start=1):
        uploaded = picture if isinstance(picture, UploadedImage) else None
        url = picture_url(picture)
        if uploaded is None and (sample_group is None or sample_param is None):
            return None
        if uploaded is not None:
            display_height = max(
                1, round(uploaded.height * base_width / uploaded.width)
            )
            param_height = max(
                1,
                (uploaded.height * base_width + uploaded.width - 1)
                // uploaded.width,
            )
        else:
            display_height = _positive_int(
                (sample_group.get('boxStyle') or {}).get('height')
            )
            param_height = _positive_int(sample_param.get('height'))

        if sample_group is not None:
            group = deepcopy(sample_group)
            base_gid = str(group.get('groupId') or group.get('id') or 'group')
            group_id = f'{base_gid}_{index}'
            for key in ('groupId', 'id'):
                if key in group:
                    group[key] = group_id
            components = group.get('components')
            if isinstance(components, list):
                for component in components:
                    if isinstance(component, dict):
                        component['groupId'] = group_id
                        if 'componentId' in component:
                            component['componentId'] = (
                                f'{component["componentId"]}_{index}'
                            )
            _retarget_picture(
                group,
                url,
                uploaded,
                width=base_width,
                height=display_height,
            )
        else:
            assert uploaded is not None
            group_id = f'group_{index}_{uploaded.file_id}'
            comp_id = f'component_{index}_{uploaded.file_id}'
            group = _new_republic_group(
                group_id, comp_id, uploaded, base_width, display_height
            )

        groups.append(group)
        total_height += display_height

        for slice_url, slice_height in _crop_slices(
            url,
            uploaded,
            base_width=base_width,
            param_height=param_height,
            split_height=split_height,
            use_cdn_crop=use_cdn_crop,
        ):
            if sample_param is not None:
                param = deepcopy(sample_param)
                if 'groupId' in param:
                    param['groupId'] = group_id
                if uploaded is not None and 'splitHeight' in param:
                    param['splitHeight'] = split_height
                _retarget_picture(
                    param,
                    slice_url,
                    uploaded,
                    width=base_width,
                    height=slice_height,
                )
            else:
                assert uploaded is not None
                param = _new_republic_param(
                    group_id,
                    slice_url,
                    base_width,
                    slice_height,
                    uploaded.size,
                    split_height,
                )
            params.append(param)

    template['groups'] = groups
    template.setdefault('sellergroups', [])
    detail['params'] = params
    rewritten = deepcopy(dict(existing))
    next_commit = deepcopy(dict(commit))
    next_commit['templateContent'] = json.dumps(
        template, ensure_ascii=False, separators=(',', ':')
    )
    next_commit['detailParam'] = json.dumps(
        detail, ensure_ascii=False, separators=(',', ':')
    )
    next_commit['changed'] = True
    if 'detailHeight' in next_commit or total_height > 0:
        next_commit['detailHeight'] = total_height
    rewritten['descPageCommitParam'] = next_commit
    return rewritten


def _clone_desc_template(
    existing: str, urls: list[str], item_id: str
) -> str | None:
    try:
        template = json.loads(existing)
        sample = template['data']['children'][0]
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    children = []
    for index, url in enumerate(urls, start=1):
        child = deepcopy(sample)
        child['ID'] = f'detail_pic_{item_id}_{index}'
        child.setdefault('params', {})['picUrl'] = url
        children.append(child)
    template['data']['children'] = children
    return json.dumps(template, ensure_ascii=False, separators=(',', ':'))


def _wireless_desc_template(
    html: str, item_id: str, urls: Sequence[str] | None = None
) -> str:
    sources = (
        list(urls)
        if urls is not None
        else [
            src
            for _, src in re.findall(
                r'<img\b[^>]*\bsrc=(["\'])(.*?)\1', html, re.IGNORECASE
            )
        ]
    )
    children = [
        {
            'ID': f'detail_pic_{item_id}_{index}',
            'key': 'detail_container_style7',
            'params': {
                'childrenStyle': 'sequence',
                'picUrl': src,
                'size': {'width': '620', 'height': '620'},
            },
            'putID': -1,
            'type': 'native',
        }
        for index, src in enumerate(sources, start=1)
        if src
    ]
    return json.dumps(
        {
            'api': 'com.taobao.wireless.DescTemplate',
            'data': {
                'ID': f'detail_layout_{item_id}',
                'children': children,
                'key': 'sys_list',
                'params': {'requestMap': '{"see_more":true}'},
                'putID': -1,
                'type': 'native',
            },
        },
        ensure_ascii=False,
        separators=(',', ':'),
    )


def _success_url_item(data: Any, source_id: str) -> str | None:
    """The page's own create receipt: ``globalMessage.successUrl``.

    Live tb905764 create answered ``{"models": {"globalMessage": {"type":
    "success", "successUrl": "success.htm?primaryId=<new>&isEdit=false..."}}}``
    and the item then existed under that ID. Only this field is read; a
    bare ``itemId`` (the page's pre-allocated ID) is never a receipt.
    """
    if not isinstance(data, Mapping):
        return None
    models = data.get('models')
    message = (
        models.get('globalMessage') if isinstance(models, Mapping) else None
    )
    if not isinstance(message, Mapping) or 'successUrl' not in message:
        return None
    return warehouse.receipt_item(
        {'models': {'globalMessage': dict(message)}}, source_id
    )


def _error_text(data: Any, tokens: Mapping[str, str]) -> str:
    for obj in submit_endpoints.submit_response_objects(data):
        for key in ('errMsg', 'error', 'errorMessage', 'msg', 'message'):
            value = obj.get(key)
            if isinstance(value, str) and value:
                return submit_endpoints.diagnostic_body(value, tokens)[:300]
        models = obj.get('models')
        msg = (
            models.get('globalMessage') if isinstance(models, Mapping) else None
        )
        if isinstance(msg, Mapping) and msg.get('type') != 'success':
            for key in ('msg', 'message', 'text'):
                if isinstance(msg.get(key), str) and msg[key]:
                    return submit_endpoints.diagnostic_body(msg[key], tokens)[
                        :300
                    ]
        form_error = (
            models.get('formError') if isinstance(models, Mapping) else None
        )
        if isinstance(form_error, Mapping):
            parts = _form_error_parts(form_error)
            if parts:
                return submit_endpoints.diagnostic_body(
                    '；'.join(parts[:5]), tokens
                )[:300]
    return submit_endpoints.diagnostic_body(
        json.dumps(data, ensure_ascii=False), tokens
    )[:200]


def _form_error_parts(form_error: Mapping[str, Any]) -> list[str]:
    parts: list[str] = []
    for field_name, entry in form_error.items():
        if not isinstance(entry, Mapping):
            continue
        for item in entry.get('message') or ():
            if (
                isinstance(item, Mapping)
                and isinstance(item.get('msg'), str)
                and item['msg']
            ):
                parts.append(f'{field_name}: {item["msg"]}')
        item_msg = entry.get('itemMessage')
        if isinstance(item_msg, Mapping):
            for sub_name, sub_entry in item_msg.items():
                if not isinstance(sub_entry, Mapping):
                    continue
                for item in sub_entry.get('message') or ():
                    if (
                        isinstance(item, Mapping)
                        and isinstance(item.get('msg'), str)
                        and item['msg']
                    ):
                        parts.append(f'{field_name}.{sub_name}: {item["msg"]}')
    return parts
