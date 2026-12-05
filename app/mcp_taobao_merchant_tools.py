"""In-task MCP handlers for detail studio, image library, item manage, marketing."""

from pathlib import Path
import re
from typing import Any
from urllib.parse import quote, urlencode

from app.detail_studio.schemas import (
    BatchGenerateDetailRequest,
    CreateDetailProjectRequest,
    GenerateDetailSlotRequest,
    ImportReferencesFromUrlsRequest,
    PlanDetailSlotsRequest,
    RefineDetailSlotRequest,
    ReviewDetailSlotRequest,
    UpdateDetailProjectRequest,
    UpdateDetailSlotRequest,
)
from app.image_library.schemas import (
    DownloadRequest,
    ImageFilters,
    SetTagsRequest,
)
from app.item_manage.schemas import (
    ActionPreview,
    ExcelPreview,
    HealthRequest,
    QueryItems,
)
from app.marketing.models import MarketingDraft
from app.mcp_taobao_common import (
    GENERATION_TIMEOUT,
    ApiCall,
    RestAction,
    TaskStore,
    check_options,
    is_executing,
    reject_extra_options,
    route_target,
    send_action,
    store_base,
    verify_bound_resource_store,
    with_query,
)
from app.mcp_taobao_tool_schemas import (
    TaobaoDetailStudioInput,
    TaobaoImageLibraryInput,
    TaobaoItemManageInput,
    TaobaoMarketingInput,
)
from app.routers.marketing import (
    CreateDraftRequest,
    PreviewRequest,
    ResultsRequest,
    UpdateDraftRequest,
)

_ALLOWED_DOWNLOAD_IMAGE_EXTS = frozenset({
    '.png',
    '.jpg',
    '.jpeg',
    '.webp',
    '.gif',
    '.bmp',
})

_DETAIL = {
    'models': RestAction('GET', '/ai-models'),
    'store_items': RestAction('GET', '/store-items'),
    'list': RestAction('GET', '/projects'),
    'create': RestAction(
        'POST', '/projects', options_model=CreateDetailProjectRequest
    ),
    'get': RestAction('GET', '/projects/{project_id}'),
    'update': RestAction(
        'PATCH',
        '/projects/{project_id}',
        options_model=UpdateDetailProjectRequest,
    ),
    'upload_references': RestAction(
        'POST', '/projects/{project_id}/references/upload', timeout=180
    ),
    'import_store_references': RestAction(
        'POST',
        '/projects/{project_id}/references/from-urls',
        timeout=180,
        options_model=ImportReferencesFromUrlsRequest,
    ),
    'plan': RestAction(
        'POST',
        '/projects/{project_id}/plan',
        timeout=GENERATION_TIMEOUT,
        options_model=PlanDetailSlotsRequest,
    ),
    'update_slot': RestAction(
        'PUT',
        '/projects/{project_id}/slots/{slot_id}',
        options_model=UpdateDetailSlotRequest,
    ),
    'refine_slot': RestAction(
        'POST',
        '/projects/{project_id}/slots/{slot_id}/refine',
        timeout=GENERATION_TIMEOUT,
        options_model=RefineDetailSlotRequest,
    ),
    'generate_slot': RestAction(
        'POST',
        '/projects/{project_id}/slots/{slot_id}/generate',
        timeout=GENERATION_TIMEOUT,
        options_model=GenerateDetailSlotRequest,
    ),
    'review_slot': RestAction(
        'POST',
        '/projects/{project_id}/slots/{slot_id}/review',
        timeout=GENERATION_TIMEOUT,
        options_model=ReviewDetailSlotRequest,
    ),
    'batch_generate': RestAction(
        'POST',
        '/projects/{project_id}/generate-batch',
        timeout=GENERATION_TIMEOUT,
        options_model=BatchGenerateDetailRequest,
    ),
    'batch_stop': RestAction('POST', '/projects/{project_id}/stop'),
    'export': RestAction('GET', '/projects/{project_id}/export.zip'),
}

_LIBRARY = {
    'list': RestAction('GET', '/images', options_model=ImageFilters),
    'get': RestAction('GET', '/images/{image_id}'),
    'redraw': RestAction('GET', '/images/{image_id}/redraw'),
    'download': RestAction('GET', '/images/{image_id}/download'),
    'trace_archive': RestAction('GET', '/traces/{image_id}/archive.zip'),
    'batch_download': RestAction(
        'POST',
        '/download.zip',
        read_only=True,
        options_model=DownloadRequest,
    ),
    'set_tags': RestAction(
        'PUT', '/images/{image_id}/tags', options_model=SetTagsRequest
    ),
}

_ITEM_MANAGE = {
    'capabilities': RestAction('GET', '/capabilities'),
    'query_items': RestAction(
        'POST', '/items/query', timeout=180, options_model=QueryItems
    ),
    'preview_action': RestAction(
        'POST', '/actions/preview', timeout=180, options_model=ActionPreview
    ),
    'get_plan': RestAction('GET', '/plans/{plan_id}'),
    'readback': RestAction('POST', '/plans/{plan_id}/readback', timeout=180),
    'excel_export': RestAction('POST', '/excel/export', timeout=180),
    'excel_inspect': RestAction('POST', '/excel/inspect'),
    'excel_preview': RestAction(
        'POST', '/excel/preview', options_model=ExcelPreview
    ),
    'excel_file': RestAction('POST', '/plans/{plan_id}/file', read_only=True),
    'import_results': RestAction(
        'POST', '/plans/{plan_id}/import-results', timeout=180
    ),
    'health_candidates': RestAction(
        'POST', '/health/candidates', read_only=True
    ),
}

_MARKETING = {
    'list': RestAction('GET', '/drafts'),
    'create': RestAction('POST', '/drafts'),
    'get': RestAction('GET', '/drafts/{draft_id}'),
    'update': RestAction(
        'PUT', '/drafts/{draft_id}', options_model=UpdateDraftRequest
    ),
    'preview': RestAction(
        'POST', '/drafts/{draft_id}/preview', options_model=PreviewRequest
    ),
    'cancel': RestAction('POST', '/drafts/{draft_id}/cancel'),
    'task_prompt': RestAction('GET', '/drafts/{draft_id}/task-prompt'),
    'mark_execution': RestAction('POST', '/drafts/{draft_id}/execution'),
    'record_results': RestAction(
        'POST', '/drafts/{draft_id}/results', options_model=ResultsRequest
    ),
}


def _detail_allowed_store_urls(store_items: Any) -> set[str]:
    allowed: set[str] = set()
    if not isinstance(store_items, list):
        return allowed
    for row in store_items:
        if not isinstance(row, dict):
            continue
        cover = row.get('cover_url')
        if isinstance(cover, str) and cover.strip():
            allowed.add(cover.strip())
        for url in row.get('reference_urls') or ():
            if isinstance(url, str) and url.strip():
                allowed.add(url.strip())
    return allowed


def _validate_detail_options(
    args: TaobaoDetailStudioInput, options: dict[str, Any]
) -> None:
    if args.action == 'models':
        reject_extra_options(options, frozenset({'refresh'}), 'models')
        if 'refresh' in options and not isinstance(options['refresh'], bool):
            raise ValueError('options.refresh 必须是布尔值。')
    elif args.action in ('store_items', 'list', 'batch_stop'):
        reject_extra_options(options, frozenset(), args.action)
    elif args.action == 'export':
        reject_extra_options(options, frozenset({'approved_only'}), 'export')
        if 'approved_only' in options and not isinstance(
            options['approved_only'], bool
        ):
            raise ValueError('options.approved_only 必须是布尔值。')
    elif args.action == 'upload_references':
        reject_extra_options(options, frozenset(), 'upload_references')
        if not args.source_paths:
            raise ValueError('请指定 source_paths。')


async def taobao_detail_studio(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoDetailStudioInput.model_validate(arguments)
    action = _DETAIL[args.action]
    route = route_target(action, args)
    options = args.options
    check_options(action, options)
    _validate_detail_options(args, options)
    store = await task_store(executing=is_executing(action))
    if store == 'default':
        raise ValueError('详情套图工具必须绑定具体店铺。')
    base = '/api/detail-studio'
    if args.action in ('store_items', 'list', 'create'):
        options = {**options, 'store_id': store}
    if route.startswith('/projects/'):
        project_path = base + route_target(_DETAIL['get'], args)
        project, err = await verify_bound_resource_store(
            call_api,
            project_path,
            store,
            error_message='详情套图项目未绑定此任务的店铺。',
        )
        if err is not None:
            return err
        if args.action == 'get':
            return project
        if args.action == 'upload_references':
            return await call_api(
                'POST',
                f'{base}{route}',
                timeout=action.timeout,
                upload_paths=args.source_paths,
            )
        if args.action == 'import_store_references':
            items = await call_api(
                'GET', with_query(f'{base}/store-items', {'store_id': store})
            )
            allowed = _detail_allowed_store_urls(items)
            urls = [str(u or '').strip() for u in options.get('urls') or ()]
            if any(not u or u not in allowed for u in urls):
                raise ValueError(
                    '只能导入本店已同步商品（store_items）中的参考图 URL，'
                    '不能抓取任意外部链接；本地或同店图库图片请使用 '
                    'upload_references 上传。'
                )
            options = {'urls': urls}
        if args.action == 'export':
            query_opts = (
                {'approved_only': True} if options.get('approved_only') else {}
            )
            return await call_api(
                'GET',
                with_query(f'{base}{route}', query_opts),
                download_name=f'detail_{args.project_id}.zip',
            )
    return await send_action(call_api, action, base + route, options)


def _image_download_name(image_id: str, record: dict[str, Any]) -> str:
    raw = Path(str(record.get('name') or '')).name
    if raw and Path(raw).suffix.lower() in _ALLOWED_DOWNLOAD_IMAGE_EXTS:
        return raw
    safe = re.sub(r'[^A-Za-z0-9_-]', '_', image_id).strip('_') or 'image'
    return f'{safe}.png'


async def taobao_image_library(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoImageLibraryInput.model_validate(arguments)
    action = _LIBRARY[args.action]
    route = route_target(action, args)
    options = args.options
    check_options(action, options)
    if args.action == 'list':
        reject_extra_options(
            options, frozenset(ImageFilters.model_fields), 'list'
        )
        if options.get('source') in ('buyershow', 'free_studio'):
            raise ValueError(
                '买家秀与自由生图属于未绑定店铺的全局图库资源，'
                '不能在店铺任务中查询；同店图库仅支持 main34 与 material。'
            )
        filters = ImageFilters.model_validate(options)
        if (
            filters.start_date
            and filters.end_date
            and filters.start_date > filters.end_date
        ):
            raise ValueError('开始日期不能晚于结束日期。')
        dumped = filters.model_dump(mode='json')
        query_opts = {k: dumped[k] for k in options if k in dumped}
    elif args.action == 'batch_download':
        reject_extra_options(
            options, frozenset({'image_ids'}), 'batch_download'
        )
    elif args.action == 'set_tags':
        reject_extra_options(options, frozenset({'tags'}), 'set_tags')
    elif args.action in ('get', 'redraw', 'download', 'trace_archive'):
        reject_extra_options(options, frozenset(), args.action)

    store = await task_store(executing=is_executing(action))
    base = '/api/image-library'

    if args.action == 'list':
        result = await send_action(
            call_api,
            action,
            f'{base}{route}',
            {**query_opts, 'store_id': store},
        )
        if isinstance(result, dict) and isinstance(result.get('stores'), list):
            result = {
                **result,
                'stores': [
                    s
                    for s in result['stores']
                    if isinstance(s, dict) and s.get('id') == store
                ],
            }
        return result

    if args.action == 'batch_download':
        image_ids = list(dict.fromkeys(options['image_ids']))
        for img_id in image_ids:
            _, err = await verify_bound_resource_store(
                call_api,
                f'{base}/images/{quote(img_id, safe="")}',
                store,
                error_message=(
                    f'图片 {img_id} 不属于当前任务店铺或为未绑定店铺的全局资源，'
                    '已拒绝批量打包。'
                ),
            )
            if err is not None:
                return err
        return await call_api(
            'POST',
            f'{base}/download.zip',
            {'image_ids': image_ids},
            download_name='image_library.zip',
            download_method='POST',
            download_body={'image_ids': image_ids},
        )

    record, err = await verify_bound_resource_store(
        call_api,
        f'{base}/images/{quote(args.image_id or "", safe="")}',
        store,
        error_message='图片记录未绑定此任务的店铺，无法跨店或访问全局图库资源。',
    )
    if err is not None:
        return err
    if args.action == 'get':
        return record
    if args.action == 'download':
        assert record is not None and args.image_id is not None
        return await call_api(
            'GET',
            f'{base}{route}',
            download_name=_image_download_name(args.image_id, record),
        )
    if args.action == 'trace_archive':
        safe = re.sub(r'[^A-Za-z0-9_-]', '_', args.image_id or '') or 'image'
        return await call_api(
            'GET', f'{base}{route}', download_name=f'trace_{safe}.zip'
        )
    return await send_action(call_api, action, f'{base}{route}', options)


async def taobao_item_manage(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoItemManageInput.model_validate(arguments)
    action = _ITEM_MANAGE[args.action]
    route = route_target(action, args)
    options = args.options
    check_options(action, options)

    if args.action in (
        'capabilities',
        'get_plan',
        'readback',
        'excel_export',
        'excel_file',
    ):
        reject_extra_options(options, frozenset(), args.action)
    elif args.action in ('excel_inspect', 'import_results'):
        reject_extra_options(options, frozenset(), args.action)
        if not args.source_path:
            raise ValueError('请通过 source_path 指定工作区内的 .xlsx 文件。')
    elif args.action == 'health_candidates':
        reject_extra_options(
            options, frozenset(HealthRequest.model_fields), 'health_candidates'
        )
        if args.source_path:
            if 'report' in options:
                raise ValueError('source_path 与 options.report 不能同时传入。')
            HealthRequest.model_validate({'report': {}, **options})
        else:
            HealthRequest.model_validate(options)

    store = await task_store(executing=is_executing(action))
    path = store_base(store, 'item-manage') + route
    if args.action in ('excel_inspect', 'import_results'):
        return await call_api(
            'POST',
            path,
            timeout=action.timeout,
            upload_excel_path=args.source_path,
        )
    if args.action == 'excel_export':
        return await call_api(
            'POST',
            path,
            {},
            timeout=action.timeout,
            save_b64_field='download',
        )
    if args.action == 'excel_file':
        return await call_api('POST', path, {}, save_b64_field='content_base64')
    if args.action == 'health_candidates' and args.source_path:
        return await call_api(
            'POST',
            path,
            options,
            load_json_path=args.source_path,
            load_json_field='report',
        )
    return await send_action(call_api, action, path, options)


async def taobao_marketing(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
    task_id: str | None = None,
) -> Any:
    args = TaobaoMarketingInput.model_validate(arguments)
    action = _MARKETING[args.action]
    route = route_target(action, args)
    options = args.options
    check_options(action, options)

    if args.action in ('list', 'get', 'cancel', 'task_prompt'):
        reject_extra_options(options, frozenset(), args.action)
    elif args.action == 'create':
        reject_extra_options(
            options, frozenset(CreateDraftRequest.model_fields), 'create'
        )
        CreateDraftRequest.model_validate({**options, 'store_id': '_pending'})
        MarketingDraft.model_validate({**options, 'store_id': '_pending'})
    elif args.action == 'mark_execution':
        reject_extra_options(options, frozenset({'task_id'}), 'mark_execution')
        if not task_id:
            raise ValueError('缺少当前任务 ID。')
        if 'task_id' in options and options['task_id'] != task_id:
            raise ValueError(
                'mark_execution 自动绑定当前任务 ID，不能代其它任务认领草稿。'
            )

    store = await task_store(executing=is_executing(action))
    base = '/api/marketing'
    if args.action == 'list':
        return await call_api(
            'GET', f'{base}/drafts?{urlencode({"store_id": store})}'
        )
    if args.action == 'create':
        return await send_action(
            call_api, action, f'{base}/drafts', {**options, 'store_id': store}
        )

    draft_path = f'{base}{route_target(_MARKETING["get"], args)}'
    payload, err = await verify_bound_resource_store(
        call_api,
        draft_path,
        store,
        extract_store=lambda p: (
            p.get('draft', {}).get('store_id')
            if isinstance(p.get('draft'), dict)
            else None
        ),
        error_message='营销草稿未绑定此任务的店铺。',
    )
    if err is not None:
        return err
    if args.action == 'get':
        return payload
    if args.action == 'mark_execution':
        options = {'task_id': task_id}
    elif args.action == 'record_results':
        draft = payload.get('draft') if isinstance(payload, dict) else None
        owner_task = draft.get('task_id') if isinstance(draft, dict) else None
        if owner_task not in (None, task_id):
            raise ValueError(
                '此营销草稿已由其它任务认领执行，不能越权回传结果。'
            )
    return await send_action(call_api, action, f'{base}{route}', options)
