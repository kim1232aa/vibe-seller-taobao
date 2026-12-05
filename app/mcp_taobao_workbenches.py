"""Fixed REST actions for the in-task Taobao workbench tools."""

from pathlib import Path
from typing import Any

from app.buyershow.schemas import BatchGenerateRequest
from app.material_center.schemas import GenerateMaterialRequest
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
)
from app.mcp_taobao_tool_schemas import (
    CompetitorDiffOptions,
    CompetitorScanOptions,
    TaobaoBuyerShowInput,
    TaobaoCompetitorWatchInput,
    TaobaoMaterialCenterInput,
    TaobaoPriceWatchInput,
    TaobaoVideoStudioInput,
    TaobaoWorkbenchInput,
)
from app.routers.price_watch import WatchCreate
from app.video_studio.batch_models import BatchStartOptions
from app.video_studio.reverse_models import (
    ApplyMigrationRequest,
    MigrateRequest,
    ReverseOptions,
    ReverseRunRequest,
)
from app.video_studio.schemas import (
    AddLocalAssetRequest,
    CreateProjectRequest,
    ImportMuseLocalRequest,
    ProbeMediaRequest,
)
from app.video_studio.script_checks import ScriptChecksRequest

_MAIN = {
    'list': RestAction('GET', '/items'),
    'models': RestAction('GET', '/ai-models'),
    'generate': RestAction(
        'POST', '/items/{item_id}/generate', timeout=GENERATION_TIMEOUT
    ),
    'retry': RestAction(
        'POST', '/items/{item_id}/retry', timeout=GENERATION_TIMEOUT
    ),
    'review': RestAction(
        'POST', '/items/{item_id}/ai-review', timeout=GENERATION_TIMEOUT
    ),
    'writeback_plan': RestAction('GET', '/items/{item_id}/writeback-plan'),
    'batch_start': RestAction('POST', '/batch-jobs'),
    'batch_latest': RestAction('GET', '/batch-jobs/latest'),
    'batch_status': RestAction('GET', '/batch-jobs/{job_id}'),
    'batch_cancel': RestAction('POST', '/batch-jobs/{job_id}/cancel'),
    'batch_resume': RestAction('POST', '/batch-jobs/{job_id}/resume'),
    'scan_start': RestAction('POST', '/scan-jobs'),
    'scan_latest': RestAction('GET', '/scan-jobs/latest'),
    'scan_status': RestAction('GET', '/scan-jobs/{job_id}'),
    'scan_cancel': RestAction('POST', '/scan-jobs/{job_id}/cancel'),
    'reset_stuck': RestAction('POST', '/items/{item_id}/reset'),
}

_MATERIAL = {
    'list': RestAction('GET', '/items'),
    'models': RestAction('GET', '/ai-models'),
    'presets': RestAction('GET', '/presets'),
    'sync': RestAction('POST', '/sync', timeout=180),
    'generate': RestAction(
        'POST',
        '/items/{item_id}/generate',
        timeout=GENERATION_TIMEOUT,
        options_model=GenerateMaterialRequest,
    ),
    'cutout_transparent': RestAction(
        'POST',
        '/items/{item_id}/cutout-transparent',
        timeout=GENERATION_TIMEOUT,
    ),
    'purify_white': RestAction(
        'POST', '/items/{item_id}/purify-white', timeout=GENERATION_TIMEOUT
    ),
    'generate_copy': RestAction(
        'POST', '/items/{item_id}/generate-copy', timeout=GENERATION_TIMEOUT
    ),
    'update_copy': RestAction('PUT', '/items/{item_id}/copy'),
    'review': RestAction(
        'POST',
        '/items/{item_id}/candidates/{candidate_id}/review',
        timeout=GENERATION_TIMEOUT,
    ),
    'read_only': RestAction('GET', '/read-only/{entry}'),
    'refresh_read_only': RestAction(
        'POST', '/read-only/{entry}/refresh', query=True, timeout=180
    ),
    'export': RestAction('GET', '/items/{item_id}/archive.zip'),
}

_BUYER = {
    'status': RestAction('GET', '/status'),
    'models': RestAction('GET', '/ai-models'),
    'profile': RestAction('GET', '/profile'),
    'colors': RestAction('GET', '/colors'),
    'match_color_preview': RestAction(
        'POST', '/colors/match-preview', read_only=True
    ),
    'identify_product': RestAction(
        'POST', '/identify-product', timeout=GENERATION_TIMEOUT
    ),
    'list': RestAction('GET', '/tasks'),
    'get': RestAction('GET', '/tasks/{task_id}'),
    'upload': RestAction('POST', '/tasks/upload', timeout=180),
    'reverse': RestAction(
        'POST', '/tasks/{task_id}/reverse', timeout=GENERATION_TIMEOUT
    ),
    'generate': RestAction(
        'POST', '/tasks/{task_id}/generate', timeout=GENERATION_TIMEOUT
    ),
    'regenerate': RestAction(
        'POST', '/tasks/{task_id}/regenerate', timeout=GENERATION_TIMEOUT
    ),
    'batch_generate': RestAction(
        'POST',
        '/tasks/batch-generate',
        timeout=60 * 60,
        options_model=BatchGenerateRequest,
    ),
    'export': RestAction('GET', '/tasks/{task_id}/export.zip'),
}

_VIDEO = {
    'catalog': RestAction('GET', '/catalog'),
    'recommend_strategies': RestAction(
        'POST', '/recommend-strategies', read_only=True
    ),
    'list': RestAction('GET', '/projects'),
    'create': RestAction(
        'POST', '/projects', options_model=CreateProjectRequest
    ),
    'get': RestAction('GET', '/projects/{project_id}'),
    'add_local_asset': RestAction(
        'POST',
        '/projects/{project_id}/assets/local',
        options_model=AddLocalAssetRequest,
    ),
    'generate_script': RestAction(
        'POST',
        '/projects/{project_id}/script/generate',
        timeout=GENERATION_TIMEOUT,
    ),
    'update_script': RestAction('PUT', '/projects/{project_id}/script'),
    'tts': RestAction(
        'POST', '/projects/{project_id}/tts', timeout=GENERATION_TIMEOUT
    ),
    'compose': RestAction(
        'POST', '/projects/{project_id}/compose', timeout=GENERATION_TIMEOUT
    ),
    'probe': RestAction('POST', '/projects/{project_id}/probe'),
    'media_probe': RestAction(
        'POST',
        '/media/probe',
        read_only=True,
        options_model=ProbeMediaRequest,
    ),
    'draft': RestAction(
        'POST', '/projects/{project_id}/draft', timeout=GENERATION_TIMEOUT
    ),
    'analyze_acoustic': RestAction(
        'POST',
        '/projects/{project_id}/acoustic/analyze',
        timeout=GENERATION_TIMEOUT,
    ),
    'import_muse_local': RestAction(
        'POST',
        '/projects/{project_id}/muse/import-local',
        options_model=ImportMuseLocalRequest,
    ),
    'script_checks': RestAction(
        'POST',
        '/projects/{project_id}/script/checks',
        timeout=GENERATION_TIMEOUT,
        options_model=ScriptChecksRequest,
    ),
    'script_export': RestAction('GET', '/projects/{project_id}/script/export'),
    'reverse_capabilities': RestAction('GET', '/reverse/capabilities'),
    'reverse_get': RestAction('GET', '/projects/{project_id}/reverse'),
    'reverse_options': RestAction(
        'PUT',
        '/projects/{project_id}/reverse/options',
        options_model=ReverseOptions,
    ),
    'reverse_upload': RestAction(
        'POST', '/projects/{project_id}/reverse/reference', timeout=180
    ),
    'reverse_analyze': RestAction(
        'POST',
        '/projects/{project_id}/reverse/analyze',
        timeout=GENERATION_TIMEOUT,
        options_model=ReverseRunRequest,
    ),
    'reverse_transcribe': RestAction(
        'POST',
        '/projects/{project_id}/reverse/transcribe',
        timeout=GENERATION_TIMEOUT,
    ),
    'reverse_migrate': RestAction(
        'POST',
        '/projects/{project_id}/reverse/migrate',
        timeout=GENERATION_TIMEOUT,
        options_model=MigrateRequest,
    ),
    'reverse_apply': RestAction(
        'POST',
        '/projects/{project_id}/reverse/apply',
        options_model=ApplyMigrationRequest,
    ),
    'reverse_frame': RestAction(
        'GET', '/projects/{project_id}/reverse/frames/{frame_index}'
    ),
    'writeback_status': RestAction('GET', '/projects/{project_id}/writeback'),
    'export': RestAction('GET', '/projects/{project_id}'),
    'batch_status': RestAction('GET', '/batch/current'),
    'add_batch_image': RestAction(
        'POST', '/batch/images/local', options_model=AddLocalAssetRequest
    ),
    'batch_start': RestAction(
        'POST', '/batch/start', options_model=BatchStartOptions
    ),
}


_PRICE_WATCH = {
    'list': RestAction('GET', ''),
    'create': RestAction('POST', '', options_model=WatchCreate),
    'check': RestAction('POST', '/{watch_id}/check', timeout=180),
    'alerts': RestAction('GET', '/alerts'),
    'history': RestAction('GET', '/{watch_id}/history'),
}

_COMPETITOR_WATCH = {
    'list': RestAction('GET', ''),
    'scan': RestAction(
        'POST',
        '/{shop_key}/scan',
        timeout=600,
        options_model=CompetitorScanOptions,
    ),
    'snapshots': RestAction('GET', '/{shop_key}/snapshots'),
    'snapshot': RestAction('GET', '/{shop_key}/snapshots/{snapshot_id}'),
    'diff': RestAction(
        'GET', '/{shop_key}/diff', options_model=CompetitorDiffOptions
    ),
}


async def taobao_price_watch(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoPriceWatchInput.model_validate(arguments)
    action = _PRICE_WATCH[args.action]
    route = route_target(action, args)
    check_options(action, args.options)
    if args.action != 'create':
        reject_extra_options(args.options, frozenset(), args.action)
    await task_store(executing=is_executing(action))
    return await send_action(
        call_api, action, '/api/price-watch' + route, args.options
    )


async def taobao_competitor_watch(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoCompetitorWatchInput.model_validate(arguments)
    action = _COMPETITOR_WATCH[args.action]
    route = route_target(action, args)
    options = args.options
    check_options(action, options)
    if action.options_model is None:
        reject_extra_options(options, frozenset(), args.action)
    store = await task_store(executing=is_executing(action))
    if args.action == 'scan':
        options = {**options, 'store_id': store}
    return await send_action(
        call_api, action, '/api/competitor/shops' + route, options
    )


async def taobao_workbench(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoWorkbenchInput.model_validate(arguments)
    action = _MAIN[args.action]
    route = route_target(action, args)
    options = args.options
    check_options(action, options)
    if args.action == 'batch_start' and not options.get('item_ids'):
        raise ValueError('请在 options.item_ids 指定要批量生成的商品。')
    if args.action == 'scan_start':
        if 'items' in options or options.get('mode', 'cdp') != 'cdp':
            raise ValueError('scan_start 仅支持 CDP 扫描，验证必须人工完成。')
        options = {**options, 'mode': 'cdp'}
    store = await task_store(executing=is_executing(action))
    path = store_base(store, 'main-3-4') + route
    return await send_action(call_api, action, path, options)


async def taobao_material_center(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoMaterialCenterInput.model_validate(arguments)
    action = _MATERIAL[args.action]
    route = route_target(action, args)
    check_options(action, args.options)
    store = await task_store(executing=is_executing(action))
    path = store_base(store, 'material-center') + route
    if args.action == 'export':
        return await call_api(
            'GET', path, download_name=f'materials_{args.item_id}.zip'
        )
    return await send_action(call_api, action, path, args.options)


def _omit_pool_metadata(result: Any) -> Any:
    if isinstance(result, list):
        return [_omit_pool_metadata(item) for item in result]
    if isinstance(result, dict):
        return {
            key: _omit_pool_metadata(value)
            for key, value in result.items()
            if key
            not in {
                'token_id',
                'account_token_id',
                'conversation_id',
                'message_id',
            }
        }
    return result


async def taobao_buyershow(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoBuyerShowInput.model_validate(arguments)
    action = _BUYER[args.action]
    route = route_target(action, args)
    check_options(action, args.options)
    if args.options.get('engine_mode', 'gateway') != 'gateway':
        raise ValueError('买家秀任务工具仅支持 gateway，不接入账号池。')
    if args.action == 'upload' and not args.source_paths:
        raise ValueError('请指定 source_paths。')
    await task_store(executing=is_executing(action))
    path = '/api/buyershow' + route
    if args.action == 'upload':
        result = await call_api(
            'POST',
            path,
            args.options,
            timeout=action.timeout,
            upload_paths=args.source_paths,
        )
        return _omit_pool_metadata(result)
    if args.action == 'export':
        return await call_api(
            'GET', path, download_name=f'buyershow_{args.task_id}.zip'
        )
    return _omit_pool_metadata(
        await send_action(call_api, action, path, args.options)
    )


async def _export_video(
    call_api: ApiCall, path: str, args: TaobaoVideoStudioInput
):
    kind = args.export_kind
    if kind == 'video':
        suffix, ext = '/video/download', 'mp4'
    elif kind == 'draft':
        suffix, ext = '/draft/download', 'zip'
    else:
        suffix, ext = f'/tts/download?kind={kind}', kind
    return await call_api(
        'GET', path + suffix, download_name=f'{args.project_id}_{kind}.{ext}'
    )


def _check_lexical_task_path(raw: str) -> None:
    p = Path(raw)
    if (
        not raw.strip()
        or '\x00' in raw
        or '..' in p.parts
        or any(part.startswith('.') and part != '.' for part in p.parts)
    ):
        raise ValueError('文件路径只能位于当前任务工作区内。')


def _validate_video_options(
    args: TaobaoVideoStudioInput, options: dict[str, Any]
) -> None:
    if args.action == 'export' and args.export_kind is None:
        raise ValueError('请指定 export_kind。')
    if args.action == 'reverse_upload' and not args.source_path:
        raise ValueError('请指定 source_path。')
    if args.action in ('reverse_upload', 'reverse_transcribe'):
        reject_extra_options(options, frozenset(), args.action)
    if args.action == 'script_export':
        reject_extra_options(options, frozenset({'format'}), 'script_export')
        fmt = options.get('format', 'json')
        if fmt not in ('json', 'markdown'):
            raise ValueError(
                'script_export 的 options.format 仅支持 json 或 markdown。'
            )
    if args.action == 'reverse_capabilities':
        reject_extra_options(
            options, frozenset({'local_model'}), 'reverse_capabilities'
        )
        local_model = options.get('local_model')
        if local_model is not None and (
            not isinstance(local_model, str)
            or not 1 <= len(local_model.strip()) <= 80
        ):
            raise ValueError('local_model 必须为 1~80 字符。')
    if args.action == 'media_probe':
        _check_lexical_task_path(options['path'])
    if args.action == 'reverse_analyze' and options.get('path'):
        _check_lexical_task_path(options['path'])
    if args.action == 'draft' and any(
        options.get(key)
        for key in ('install_into_editor', 'allow_replace', 'force_recreate')
    ):
        raise ValueError('draft 只生成预览草稿包，不能安装或覆盖现有草稿。')
    if args.action == 'batch_start':
        if not options.get('output_dir'):
            raise ValueError('请在 options.output_dir 指定成片目录。')
        if not (options.get('urls') or options.get('raw_links')):
            raise ValueError('请在 options.urls 或 raw_links 指定商品链接。')


async def taobao_video_studio(
    arguments: dict,
    *,
    call_api: ApiCall,
    task_store: TaskStore,
) -> Any:
    args = TaobaoVideoStudioInput.model_validate(arguments)
    action = _VIDEO[args.action]
    route = route_target(action, args)
    options = args.options
    check_options(action, options)
    _validate_video_options(args, options)
    executing = (
        bool(options.get('auto_repair'))
        if args.action == 'script_checks'
        else is_executing(action)
    )
    store = await task_store(executing=executing)
    if args.action in ('list', 'create', 'batch_start'):
        options = {**options, 'store_id': store}
    base = '/api/video-studio'
    if args.action == 'media_probe':
        return await call_api(
            'POST',
            f'{base}{route}',
            options,
            check_task_path=options['path'],
        )
    if route.startswith('/projects/'):
        project_path = base + route_target(_VIDEO['get'], args)
        project, err = await verify_bound_resource_store(
            call_api,
            project_path,
            store,
            error_message='视频项目未绑定此任务的店铺。',
        )
        if err is not None:
            return err
        if args.action == 'get':
            return project
        if args.action == 'export':
            return await _export_video(call_api, project_path, args)
        if args.action == 'script_export':
            fmt = options.get('format', 'json')
            url = f'{project_path}/script/export?format={fmt}'
            if fmt == 'markdown':
                return await call_api(
                    'GET', url, download_name=f'{args.project_id}_script.md'
                )
            return await call_api('GET', url)
        if args.action == 'reverse_upload':
            return await call_api(
                'POST',
                f'{base}{route}',
                timeout=action.timeout,
                upload_file_path=args.source_path,
            )
        if args.action == 'reverse_analyze' and options.get('path'):
            return await call_api(
                'POST',
                f'{base}{route}',
                options,
                timeout=action.timeout,
                check_task_path=options['path'],
            )
        if args.action == 'reverse_frame':
            return await call_api(
                'GET',
                f'{base}{route}',
                download_name=f'{args.project_id}_frame_{args.frame_index}.jpg',
            )
    return await send_action(call_api, action, base + route, options)
