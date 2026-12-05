import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import zipfile

from fastapi import FastAPI
import httpx
from PIL import Image
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import mcp_server
from app.auth import get_current_user
from app.buyershow.service import BuyerShowService, get_buyershow_service
from app.database import get_db
from app.material_center import service as material_center
from app.material_center.qianniu_sync import (
    QianniuMaterialCenterPage,
    QianniuMaterialCenterRow,
)
from app.routers import main_3_4_batch, main_3_4_scan_jobs
from app.routers.buyershow import router as buyershow_router
from app.routers.main_3_4 import router as main_3_4_router
from app.routers.material_center import router as material_center_router
from app.routers.tasks import router as tasks_router
from app.routers.video_studio import router as video_studio_router

pytestmark = pytest.mark.unit

WORKBENCH = 'vibe_seller_taobao_workbench'
MATERIAL = 'vibe_seller_taobao_material_center'
BUYER = 'vibe_seller_taobao_buyershow'
VIDEO = 'vibe_seller_taobao_video_studio'
ITEM = '100000000001'
STORE = '/api/stores/acme'
MAIN = f'{STORE}/main-3-4'
MAT = f'{STORE}/material-center'
PROJECT = '/api/video-studio/projects/vs_000000000001'
BUYER_TASK = '/api/buyershow/tasks/bs_000000000001'


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setitem(mcp_server._config, 'task_id', 'acme-task')
    mock = AsyncMock(return_value={'store_id': 'acme', 'status': 'running'})
    monkeypatch.setattr(mcp_server, 'call_api', mock)
    return mock


async def invoke(tool, action, **args):
    return json.loads(
        await mcp_server.handle_tool_call(
            tool,
            {'action': action, **args},
        )
    )


def test_tools_are_discoverable(monkeypatch):
    monkeypatch.setattr(mcp_server.vision, 'vision_ready', lambda: False)
    names = {tool['name'] for tool in mcp_server._visible_tools()}
    assert {WORKBENCH, MATERIAL, BUYER, VIDEO} <= names


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('tool', 'action', 'args', 'method', 'route', 'body'),
    [
        (
            MATERIAL,
            'list',
            {'options': {'q': ITEM}},
            'GET',
            f'{MAT}/items?q={ITEM}',
            None,
        ),
        (MATERIAL, 'models', {}, 'GET', f'{MAT}/ai-models', None),
        (MATERIAL, 'presets', {}, 'GET', f'{MAT}/presets', None),
        (
            MATERIAL,
            'sync',
            {'options': {'page': 2}},
            'POST',
            f'{MAT}/sync',
            {'page': 2},
        ),
        (
            MATERIAL,
            'generate',
            {'item_id': ITEM, 'options': {'material_type': 'scene'}},
            'POST',
            f'{MAT}/items/{ITEM}/generate',
            {'material_type': 'scene'},
        ),
        (
            MATERIAL,
            'cutout_transparent',
            {'item_id': ITEM},
            'POST',
            f'{MAT}/items/{ITEM}/cutout-transparent',
            {},
        ),
        (
            MATERIAL,
            'purify_white',
            {'item_id': ITEM},
            'POST',
            f'{MAT}/items/{ITEM}/purify-white',
            {},
        ),
        (
            MATERIAL,
            'generate_copy',
            {'item_id': ITEM},
            'POST',
            f'{MAT}/items/{ITEM}/generate-copy',
            {},
        ),
        (
            MATERIAL,
            'review',
            {'item_id': ITEM, 'candidate_id': 'acme-candidate'},
            'POST',
            f'{MAT}/items/{ITEM}/candidates/acme-candidate/review',
            {},
        ),
        (
            MATERIAL,
            'read_only',
            {'entry': 'feeds', 'options': {'page': 2}},
            'GET',
            f'{MAT}/read-only/feeds?page=2',
            None,
        ),
        (
            MATERIAL,
            'refresh_read_only',
            {'entry': 'tests'},
            'POST',
            f'{MAT}/read-only/tests/refresh',
            {},
        ),
        (BUYER, 'status', {}, 'GET', '/api/buyershow/status', None),
        (BUYER, 'models', {}, 'GET', '/api/buyershow/ai-models', None),
        (BUYER, 'profile', {}, 'GET', '/api/buyershow/profile', None),
        (BUYER, 'colors', {}, 'GET', '/api/buyershow/colors', None),
        (
            BUYER,
            'match_color_preview',
            {'options': {'count': 2}},
            'POST',
            '/api/buyershow/colors/match-preview',
            {'count': 2},
        ),
        (
            BUYER,
            'identify_product',
            {},
            'POST',
            '/api/buyershow/identify-product',
            {},
        ),
        (BUYER, 'list', {}, 'GET', '/api/buyershow/tasks', None),
        (BUYER, 'get', {'task_id': 'bs_000000000001'}, 'GET', BUYER_TASK, None),
        (
            BUYER,
            'reverse',
            {'task_id': 'bs_000000000001'},
            'POST',
            f'{BUYER_TASK}/reverse',
            {},
        ),
        (
            BUYER,
            'generate',
            {'task_id': 'bs_000000000001'},
            'POST',
            f'{BUYER_TASK}/generate',
            {},
        ),
        (
            BUYER,
            'regenerate',
            {'task_id': 'bs_000000000001'},
            'POST',
            f'{BUYER_TASK}/regenerate',
            {},
        ),
        (
            BUYER,
            'batch_generate',
            {'options': {'task_ids': ['bs_000000000001']}},
            'POST',
            '/api/buyershow/tasks/batch-generate',
            {'task_ids': ['bs_000000000001']},
        ),
        (
            BUYER,
            'upload',
            {'source_paths': ['uploads/acme.png']},
            'POST',
            '/api/buyershow/tasks/upload',
            {},
        ),
        (VIDEO, 'catalog', {}, 'GET', '/api/video-studio/catalog', None),
        (
            VIDEO,
            'recommend_strategies',
            {},
            'POST',
            '/api/video-studio/recommend-strategies',
            {},
        ),
        (
            VIDEO,
            'list',
            {'options': {'unfinished_only': True}},
            'GET',
            '/api/video-studio/projects?unfinished_only=true&store_id=acme',
            None,
        ),
        (
            VIDEO,
            'create',
            {'options': {'title': 'acme'}},
            'POST',
            '/api/video-studio/projects',
            {'title': 'acme', 'store_id': 'acme'},
        ),
        (VIDEO, 'get', {'project_id': 'vs_000000000001'}, 'GET', PROJECT, None),
        (
            VIDEO,
            'add_local_asset',
            {'project_id': 'vs_000000000001', 'options': {'path': 'item.png'}},
            'POST',
            f'{PROJECT}/assets/local',
            {'path': 'item.png'},
        ),
        (
            VIDEO,
            'generate_script',
            {'project_id': 'vs_000000000001'},
            'POST',
            f'{PROJECT}/script/generate',
            {},
        ),
        (
            VIDEO,
            'update_script',
            {'project_id': 'vs_000000000001'},
            'PUT',
            f'{PROJECT}/script',
            {},
        ),
        (
            VIDEO,
            'tts',
            {'project_id': 'vs_000000000001'},
            'POST',
            f'{PROJECT}/tts',
            {},
        ),
        (
            VIDEO,
            'compose',
            {'project_id': 'vs_000000000001'},
            'POST',
            f'{PROJECT}/compose',
            {},
        ),
        (
            VIDEO,
            'probe',
            {'project_id': 'vs_000000000001'},
            'POST',
            f'{PROJECT}/probe',
            {},
        ),
        (
            VIDEO,
            'draft',
            {'project_id': 'vs_000000000001'},
            'POST',
            f'{PROJECT}/draft',
            {},
        ),
        (
            VIDEO,
            'analyze_acoustic',
            {'project_id': 'vs_000000000001'},
            'POST',
            f'{PROJECT}/acoustic/analyze',
            {},
        ),
        (
            VIDEO,
            'writeback_status',
            {'project_id': 'vs_000000000001'},
            'GET',
            f'{PROJECT}/writeback',
            None,
        ),
        (
            VIDEO,
            'batch_status',
            {},
            'GET',
            '/api/video-studio/batch/current',
            None,
        ),
        (
            VIDEO,
            'add_batch_image',
            {'options': {'path': 'item.png'}},
            'POST',
            '/api/video-studio/batch/images/local',
            {'path': 'item.png'},
        ),
        (
            VIDEO,
            'batch_start',
            {
                'options': {
                    'output_dir': 'example-output',
                    'raw_links': 'example-link',
                }
            },
            'POST',
            '/api/video-studio/batch/start',
            {
                'output_dir': 'example-output',
                'raw_links': 'example-link',
                'store_id': 'acme',
            },
        ),
        (
            WORKBENCH,
            'batch_start',
            {'options': {'item_ids': [ITEM]}},
            'POST',
            f'{MAIN}/batch-jobs',
            {'item_ids': [ITEM]},
        ),
        (
            WORKBENCH,
            'batch_latest',
            {},
            'GET',
            f'{MAIN}/batch-jobs/latest',
            None,
        ),
        (
            WORKBENCH,
            'batch_status',
            {'job_id': 'acme-job'},
            'GET',
            f'{MAIN}/batch-jobs/acme-job',
            None,
        ),
        (
            WORKBENCH,
            'batch_cancel',
            {'job_id': 'acme-job'},
            'POST',
            f'{MAIN}/batch-jobs/acme-job/cancel',
            {},
        ),
        (
            WORKBENCH,
            'batch_resume',
            {'job_id': 'acme-job'},
            'POST',
            f'{MAIN}/batch-jobs/acme-job/resume',
            {},
        ),
        (
            WORKBENCH,
            'scan_start',
            {},
            'POST',
            f'{MAIN}/scan-jobs',
            {'mode': 'cdp'},
        ),
        (WORKBENCH, 'scan_latest', {}, 'GET', f'{MAIN}/scan-jobs/latest', None),
        (
            WORKBENCH,
            'scan_status',
            {'job_id': 'acme-job'},
            'GET',
            f'{MAIN}/scan-jobs/acme-job',
            None,
        ),
        (
            WORKBENCH,
            'scan_cancel',
            {'job_id': 'acme-job'},
            'POST',
            f'{MAIN}/scan-jobs/acme-job/cancel',
            {},
        ),
        (
            WORKBENCH,
            'reset_stuck',
            {'item_id': ITEM},
            'POST',
            f'{MAIN}/items/{ITEM}/reset',
            {},
        ),
    ],
)
async def test_routes(api, tool, action, args, method, route, body):
    result = await invoke(tool, action, **args)
    assert result == {'store_id': 'acme', 'status': 'running'}
    assert api.await_args_list[0].args == ('GET', '/api/tasks/acme-task')
    expected = (method, route) if body is None else (method, route, body)
    assert api.await_args_list[-1].args == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('tool', 'action', 'args', 'missing'),
    [
        (MATERIAL, 'generate', {}, 'item_id'),
        (MATERIAL, 'generate', {'item_id': ITEM}, 'material_type'),
        (MATERIAL, 'review', {'item_id': ITEM}, 'candidate_id'),
        (BUYER, 'get', {}, 'task_id'),
        (BUYER, 'upload', {}, 'source_paths'),
        (BUYER, 'batch_generate', {}, 'task_ids'),
        (VIDEO, 'get', {}, 'project_id'),
        (VIDEO, 'create', {}, 'title'),
        (VIDEO, 'export', {'project_id': 'vs_000000000001'}, 'export_kind'),
        (VIDEO, 'batch_start', {}, 'output_dir'),
        (VIDEO, 'batch_start', {'options': {'output_dir': 'acme'}}, 'urls'),
        (WORKBENCH, 'batch_start', {}, 'item_ids'),
        (WORKBENCH, 'scan_status', {}, 'job_id'),
    ],
)
async def test_missing_parameters_do_not_call_api(
    api, tool, action, args, missing
):
    result = await invoke(tool, action, **args)
    assert 'error' in result
    assert missing in json.dumps(result)
    api.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('tool', 'action', 'args'),
    [
        (MATERIAL, 'writeback', {'item_id': ITEM}),
        (BUYER, 'human_review', {'task_id': 'bs_000000000001'}),
        (
            BUYER,
            'generate',
            {
                'task_id': 'bs_000000000001',
                'options': {'engine_mode': 'chatgpt_same_conv'},
            },
        ),
        (VIDEO, 'writeback', {'project_id': 'vs_000000000001'}),
        (VIDEO, 'confirm_output', {'project_id': 'vs_000000000001'}),
        (
            VIDEO,
            'draft',
            {
                'project_id': 'vs_000000000001',
                'options': {'install_into_editor': True},
            },
        ),
        (
            VIDEO,
            'draft',
            {
                'project_id': 'vs_000000000001',
                'options': {'force_recreate': True},
            },
        ),
        (VIDEO, 'list', {'options': {'store_id': 'other'}}),
        (WORKBENCH, 'scan_start', {'options': {'mode': 'auto'}}),
        (WORKBENCH, 'scan_start', {'options': {'items': [{'item_id': ITEM}]}}),
        (WORKBENCH, 'batch_status', {'job_id': '../latest'}),
    ],
)
async def test_refused_actions_and_options(api, tool, action, args):
    assert 'error' in await invoke(tool, action, **args)
    api.assert_not_awaited()


@pytest.mark.asyncio
async def test_running_task_required_for_mutations(api):
    api.return_value = {'store_id': 'acme', 'status': 'designing'}
    assert 'error' in await invoke(MATERIAL, 'sync')
    assert await invoke(MATERIAL, 'list') == api.return_value
    assert await invoke(BUYER, 'match_color_preview') == api.return_value
    assert await invoke(VIDEO, 'recommend_strategies') == api.return_value
    assert not any(
        call.args[1].endswith('/sync') for call in api.await_args_list
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('tool', [WORKBENCH, MATERIAL, BUYER, VIDEO])
async def test_bound_store_required(api, tool):
    api.return_value = {'store_id': None, 'status': 'running'}
    assert 'error' in await invoke(tool, 'list')
    api.assert_awaited_once_with('GET', '/api/tasks/acme-task')


def test_workbench_skills_registered():
    root = Path(__file__).resolve().parents[2]
    skills = root / 'app' / 'skills_v2'
    registered = (
        (skills / 'MANIFEST.txt').read_text(encoding='utf-8').splitlines()
    )
    slugs = {
        'qianniu-material-center': MATERIAL,
        'qianniu-buyershow': BUYER,
        'qianniu-video-studio': VIDEO,
        'qianniu-main-image-ops': WORKBENCH,
    }
    for slug, tool in slugs.items():
        skill = f'{slug}/SKILL.md'
        assert skill in registered
        assert tool in (skills / skill).read_text(encoding='utf-8')
    locales_dir = root / 'frontend' / 'src' / 'i18n' / 'locales'
    for lang in ('zh', 'en'):
        locale = json.loads(
            (locales_dir / lang / 'translation.json').read_text(
                encoding='utf-8'
            )
        )
        assert slugs.keys() <= locale['workspace']['skillNames'].keys()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('kind', 'suffix', 'ext'),
    [
        ('video', '/video/download', 'mp4'),
        ('draft', '/draft/download', 'zip'),
        ('mp3', '/tts/download?kind=mp3', 'mp3'),
        ('srt', '/tts/download?kind=srt', 'srt'),
    ],
)
async def test_video_export_kind_routes(api, kind, suffix, ext):
    pid = 'vs_000000000001'
    assert 'error' not in await invoke(
        VIDEO, 'export', project_id=pid, export_kind=kind
    )
    api.assert_awaited_with(
        'GET', PROJECT + suffix, download_name=f'{pid}_{kind}.{ext}'
    )


@pytest.mark.asyncio
async def test_video_refuses_project_from_another_store(api):
    api.side_effect = [
        {'store_id': 'acme', 'status': 'running'},
        {'store_id': 'other', 'id': 'vs_000000000001'},
    ]
    result = await invoke(VIDEO, 'compose', project_id='vs_000000000001')
    assert 'error' in result
    assert api.await_count == 2


@pytest.mark.asyncio
async def test_buyershow_zip_export_passes_through_server_review(api):
    args = {'task_id': 'bs_000000000001'}
    task = {'store_id': 'acme', 'status': 'running'}
    blocked = {'detail': {'code': 'export_requires_human_review'}}
    saved = {'file': './buyershow_example.zip', 'size_bytes': 12}
    api.side_effect = [task, blocked, task, saved]
    assert await invoke(BUYER, 'export', **args) == blocked
    assert await invoke(BUYER, 'export', **args) == saved
    api.assert_awaited_with(
        'GET',
        f'{BUYER_TASK}/export.zip',
        download_name='buyershow_bs_000000000001.zip',
    )


@pytest.fixture
async def offline_workbenches(
    monkeypatch,
    tmp_path,
    test_store,
    test_task,
    async_db_session,
    async_engine,
    override_get_db,
    test_user,
):
    test_store.platforms = '["taobao"]'
    test_task.status = 'running'
    await async_db_session.commit()
    session_factory = async_sessionmaker(async_engine, expire_on_commit=False)
    monkeypatch.setattr(main_3_4_batch, 'async_session', session_factory)
    monkeypatch.setattr(main_3_4_scan_jobs, 'async_session', session_factory)
    task_root = tmp_path / 'tasks' / test_task.id
    task_root.mkdir(parents=True)
    monkeypatch.setitem(mcp_server._config, 'task_id', test_task.id)
    monkeypatch.setattr(mcp_server, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.setenv('VIBE_HOME', str(tmp_path))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)

    with io.BytesIO() as buf:
        Image.new('RGB', (72, 128), 'black').save(buf, format='PNG')
        source = buf.getvalue()
    (task_root / 'acme.png').write_bytes(source)
    app = FastAPI()
    for router in (
        tasks_router,
        material_center_router,
        buyershow_router,
        video_studio_router,
        main_3_4_router,
    ):
        app.include_router(router)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: test_user

    async def reverse(*_args, **_kwargs):
        return {'main_color': '黑色', 'scene_prompt_cn': 'acme'}

    async def generate(**_kwargs):
        return source, 'acme'

    svc = BuyerShowService(
        tmp_path / 'buyershow', reverse_fn=reverse, generate_fn=generate
    )
    app.dependency_overrides[get_buyershow_service] = lambda: svc
    transport = httpx.ASGITransport(app=app)
    real_client = httpx.AsyncClient

    def local_client(**kwargs):
        assert kwargs.get('trust_env') is False
        return real_client(transport=transport, **kwargs)

    monkeypatch.setattr(mcp_server.httpx, 'AsyncClient', local_client)
    async with real_client(transport=transport, base_url='http://test') as ui:
        yield SimpleNamespace(
            ui=ui, root=task_root, store_id=test_store.id, source=source
        )


@pytest.mark.asyncio
async def test_buyershow_upload_generate_review_and_export(offline_workbenches):
    env = offline_workbenches
    color_id = (await invoke(BUYER, 'colors'))['queues'][0]['id']
    color = await env.ui.post(
        f'/api/buyershow/colors/{color_id}/images',
        files={'files': ('acme.png', env.source, 'image/png')},
    )
    assert color.status_code == 200, color.text
    upload = await invoke(
        BUYER, 'upload', source_paths=['acme.png'], options={'mode': 'single'}
    )
    assert upload[0]['mode'] == 'single'
    assert upload[0]['status'] == 'pending'
    task_id = upload[0]['task_id']
    generated = await invoke(
        BUYER,
        'generate',
        task_id=task_id,
        options={'mode': 'single', 'color_id': color_id},
    )
    assert generated.get('status') == 'succeeded', generated
    assert generated['export_allowed'] is False
    blocked = await invoke(BUYER, 'export', task_id=task_id)
    assert blocked['detail']['code'] == 'export_requires_human_review'
    assert not list(env.root.glob('*.zip'))

    review = await env.ui.post(
        f'/api/buyershow/tasks/{task_id}/human-review',
        json={'decision': 'approve'},
    )
    assert review.status_code == 200, review.text
    saved = await invoke(BUYER, 'export', task_id=task_id)
    export = env.root / saved['file']
    assert export.stat().st_size == saved['size_bytes']
    with zipfile.ZipFile(export) as archive:
        assert 'buyershow_summary.txt' in archive.namelist()
        assert any(name.endswith('.png') for name in archive.namelist())


@pytest.mark.asyncio
async def test_buyershow_upload_rejects_image_outside_task(offline_workbenches):
    env = offline_workbenches
    outside = env.root.parent / 'outside.png'
    outside.write_bytes(env.source)
    result = await invoke(BUYER, 'upload', source_paths=[str(outside)])
    assert 'error' in result
    assert await invoke(BUYER, 'list') == []


@pytest.mark.asyncio
async def test_material_center_sync_list_and_export(
    offline_workbenches, monkeypatch
):
    env = offline_workbenches
    fake_fetch = AsyncMock(
        return_value=QianniuMaterialCenterPage(
            current_page=1,
            page_size=10,
            total=1,
            items=[QianniuMaterialCenterRow(item_id=ITEM, title='acme')],
        )
    )
    monkeypatch.setattr(
        material_center, 'fetch_material_center_page', fake_fetch
    )
    synced = await invoke(MATERIAL, 'sync', options={'fetch_slots': False})
    assert synced.get('synced_count') == 1, synced
    assert fake_fetch.await_args.args[0].id == env.store_id
    listed = await invoke(MATERIAL, 'list', options={'q': ITEM})
    assert [item['item_id'] for item in listed['items']] == [ITEM]
    saved = await invoke(MATERIAL, 'export', item_id=ITEM)
    with zipfile.ZipFile(env.root / saved['file']) as archive:
        assert ITEM in archive.read('copy_fields.txt').decode()


@pytest.mark.asyncio
async def test_video_store_scope_and_ui_confirmation(offline_workbenches):
    env = offline_workbenches
    project = await invoke(VIDEO, 'create', options={'title': 'acme'})
    assert project.get('store_id') == env.store_id, project
    project_id = project['id']
    listed = await invoke(VIDEO, 'list')
    assert [p['id'] for p in listed] == [project_id]
    added = await invoke(
        VIDEO,
        'add_local_asset',
        project_id=project_id,
        options={'path': str(env.root / 'acme.png')},
    )
    assert len(added['assets']) == 1, added
    result = await invoke(VIDEO, 'compose', project_id=project_id)
    assert result['detail']['code'] == 'IMAGES_CONFIRM_REQUIRED'
    status = await invoke(VIDEO, 'writeback_status', project_id=project_id)
    assert status['project']['id'] == project_id
    assert status['can_publish'] is False


@pytest.mark.asyncio
async def test_main_34_latest_job_queries_reach_real_routes(
    offline_workbenches,
):
    assert await invoke(WORKBENCH, 'scan_latest') is None
    assert await invoke(WORKBENCH, 'batch_latest') is None
