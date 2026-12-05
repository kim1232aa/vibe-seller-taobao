"""Authenticated upload -> four tables -> migration -> editable script."""

from __future__ import annotations

import asyncio
import importlib
import io
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app.auth import get_current_user
from app.video_studio import reverse_service, storage
from app.video_studio.batch_models import BatchItem, BatchJob, BatchStep
from app.video_studio.batch_pipeline import BatchPipelineAdapter
from app.video_studio.batch_store import BatchStore
from app.video_studio.reverse_models import ReverseResult, ReverseState
from app.video_studio.schemas import (
    AcousticAnalysisResponse,
    CreateProjectRequest,
)
from tests.unit.test_video_reverse import make_video
from tests.unit.video_reverse_fixtures import stage1_payload, stage2_payload

pytestmark = pytest.mark.unit


def _router():
    assert importlib.util.find_spec('app.routers.video_reverse') is not None
    return importlib.import_module('app.routers.video_reverse')


def test_upload_reverse_migrate_apply_and_restart_read(tmp_path, monkeypatch):
    module = _router()
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.setattr(
        'app.video_studio.script_gateway.resolve_script_gateway_bundle',
        lambda _: ('acme/vision', 'http://127.0.0.1:9999', [], 'vision'),
    )
    project = storage.create_project_sync(
        CreateProjectRequest(
            title='acme 收纳盒',
            selling_points=['分格收纳'],
        )
    )
    image = io.BytesIO()
    Image.new('RGB', (20, 20), 'white').save(image, format='PNG')
    project, asset = storage.store_project_asset_sync(
        project.id,
        raw_bytes=image.getvalue(),
        width=20,
        height=20,
        ext='png',
        source_type='upload',
        source_name='widget-006.png',
    )
    source = make_video(tmp_path / 'reference.mp4', audio=False)
    response_data = iter([stage1_payload(), stage2_payload()])

    def gateway_reply(_request):
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                next(response_data), ensure_ascii=False
                            ),
                        }
                    }
                ]
            },
        )

    gateway = httpx.AsyncClient(transport=httpx.MockTransport(gateway_reply))
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='acme'
    )
    app.dependency_overrides[module.get_reverse_gateway_client] = lambda: (
        gateway
    )
    root = f'/api/video-studio/projects/{project.id}/reverse'
    with TestClient(app) as client:
        uploaded = client.post(
            root + '/reference',
            files={
                'file': ('reference.mp4', source.read_bytes(), 'video/mp4'),
            },
        )
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()['reference']['filename'] == 'reference.mp4'
        analyzed = client.post(root + '/analyze', json={})
        assert analyzed.status_code == 200, analyzed.text
        assert len(analyzed.json()['stage1']['frames']) == 2
        frame_url = analyzed.json()['stage1']['frames'][0]['preview_url']
        assert client.get(frame_url).content.startswith(b'\xff\xd8')
        migrated = client.post(
            root + '/migrate',
            json={
                'asset_ids': [asset.asset_id],
                'product_facts': '用途：桌面收纳',
            },
        )
        assert migrated.status_code == 200, migrated.text
        assert (
            migrated.json()['stage2']['tables']['听轨'][0]['改写后英文口播']
            == '[旁白]: 看看这个收纳盒。'
        )
        applied = client.post(root + '/apply', json={})
        assert applied.status_code == 200, applied.text
        assert (
            applied.json()['script']['shots'][0]['spoken_line']
            == '看看这个收纳盒。'
        )
        reread = client.get(root).json()
        assert reread['stage2']['tables']['视轨'][1]['开始时间'] == '00:03.000'
        assert client.get(root + '/frames/500').status_code == 404
        assert (
            client.post(
                root + '/analyze',
                json={
                    'path': '../outside.mp4',
                },
            ).status_code
            == 400
        )
        assert (
            client.put(
                root + '/options',
                json={
                    'transcribe_mode': 'disabled',
                },
            ).status_code
            == 422
        )
    asyncio.run(gateway.aclose())
    assert storage.get_project_sync(project.id).script.shots[1].end_sec == 6
    assert list(
        (storage.project_dir(project.id) / 'reverse' / 'history').glob('*.json')
    )


def test_reference_source_rejects_unsupported_upload_without_gateway(
    tmp_path, monkeypatch
):
    module = _router()
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    project = storage.create_project_sync(CreateProjectRequest(title='acme'))
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='acme'
    )
    with TestClient(app) as client:
        result = client.post(
            f'/api/video-studio/projects/{project.id}/reverse/reference',
            files={'file': ('reference.txt', b'not media', 'text/plain')},
        )
        assert result.status_code == 400
        assert result.json()['detail']['code'] == 'UNSUPPORTED_FILE_TYPE'


@pytest.mark.asyncio
async def test_batch_stage1_is_opt_in_and_absent_reference_preserves_behavior(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('VIDEO_STUDIO_REVERSE_STAGE1', raising=False)
    project = await asyncio.to_thread(
        storage.create_project_sync,
        CreateProjectRequest(title='acme'),
    )
    item = BatchItem(
        url='https://item.taobao.com/item.htm?id=100000000001',
        project_id=project.id,
    )
    job = BatchJob(id='batch_1234abcd', items=[item])
    adapter = BatchPipelineAdapter(
        upload_dir=tmp_path,
        store=BatchStore(tmp_path / 'batch.json'),
    )
    await adapter.step_stage1(BatchStep.STAGE1, item, job)
    assert '策略拆解就绪' in item.note
    assert (await reverse_service.get_state(project.id)).stage1 is None
    job.reference_video_path = 'ref.mp4'

    async def acoustic(_request):
        return AcousticAnalysisResponse(
            source_name='ref.mp4', dialogue_type='旁白'
        )

    monkeypatch.setattr(
        'app.video_studio.acoustic_muse.analyze_local_media_acoustics',
        acoustic,
    )
    await adapter.step_stage1(BatchStep.STAGE1, item, job)
    assert '声学拆解' in item.note
    assert (await reverse_service.get_state(project.id)).stage1 is None
    monkeypatch.setenv('VIDEO_STUDIO_REVERSE_STAGE1', '1')

    async def reverse(*_args, **_kwargs):
        return ReverseState(stage1=ReverseResult(tables=stage1_payload()))

    monkeypatch.setattr(reverse_service, 'run_stage1', reverse)
    await adapter.step_stage1(BatchStep.STAGE1, item, job)
    assert '逆向四表 2 镜' in item.note
    job.reference_video_path = ''
    await adapter.step_stage1(BatchStep.STAGE1, item, job)
    assert '策略拆解就绪' in item.note


def test_capabilities_checks_the_requested_cached_local_model(monkeypatch):
    module = _router()
    monkeypatch.setattr(
        module,
        'local_whisper_capability',
        lambda model: {
            'available': model == 'tiny',
            'message': f'{model} availability',
            'weights': 'private-cache-path',
        },
    )
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='acme'
    )
    with TestClient(app) as client:
        result = client.get(
            '/api/video-studio/reverse/capabilities?local_model=tiny'
        )
        assert result.status_code == 200
        assert result.json()['local']['available'] is True
        assert 'private-cache-path' not in result.text
