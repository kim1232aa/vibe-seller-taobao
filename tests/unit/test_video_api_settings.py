"""Video API settings center: encrypted, write-only, env-overridable."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import httpx
import pytest

from app.routers import video_studio as router_mod
from app.utils.crypto import encrypt_password
from app.video_studio import (
    VideoStudioError,
    stage7_remote,
    storage,
    video_api_settings,
)
from app.video_studio.batch_service import BatchService
from app.video_studio.batch_store import BatchStore
from app.video_studio.schemas import (
    CreateProjectRequest,
    Stage7SubmitRequest,
    StoryboardShot,
)
from app.video_studio.workflow_schemas import Stage6ShotPromptItem

pytestmark = pytest.mark.unit


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.delenv('VIDEO_API_BASE_URL', raising=False)
    monkeypatch.delenv('VIDEO_API_KEY', raising=False)
    path = tmp_path / 'home' / 'video-api.json'
    monkeypatch.setattr(video_api_settings, 'CONFIG_PATH', path)
    return path


def test_save_returns_mask_and_keeps_secret_on_disk(config_home):
    saved = video_api_settings.save_settings({
        'base_url': 'https://video.example.com',
        'api_key': 'sk-real-secret',
    })
    assert saved['configured'] is True
    assert saved['api_key_masked'] != 'sk-real-secret'
    assert 'sk-real-secret' not in str(saved)
    assert video_api_settings.stored_fields()['api_key'] == 'sk-real-secret'
    assert config_home.is_file()
    assert 'sk-real-secret' not in config_home.read_text(encoding='utf-8')


def test_clear_fields_removes_stored_key(config_home):
    video_api_settings.save_settings({
        'base_url': 'https://video.example.com',
        'api_key': 'sk-real-secret',
    })
    cleared = video_api_settings.save_settings({'clear_fields': ['api_key']})
    assert cleared['configured'] is False
    assert cleared['api_key_set'] is False


def test_invalid_base_url_is_rejected(config_home):
    for bad in ('ftp://video.example.com', 'https://u:p@video.example.com'):
        with pytest.raises(ValueError):
            video_api_settings.save_settings({'base_url': bad})


def test_env_overrides_stored_settings(config_home, monkeypatch):
    video_api_settings.save_settings({
        'base_url': 'https://stored.example.com',
        'api_key': 'sk-stored',
    })
    monkeypatch.setenv('VIDEO_API_BASE_URL', 'https://env.example.com')
    monkeypatch.setenv('VIDEO_API_KEY', 'sk-env')
    config = video_api_settings.resolve_config()
    assert config.base_url == 'https://env.example.com'
    assert config.api_key == 'sk-env'
    assert video_api_settings.public_settings()['env_override'] is True


def test_unconfigured_config_fails_loudly(config_home):
    config = video_api_settings.resolve_config()

    with pytest.raises(VideoStudioError) as error:
        config.validate()
    assert error.value.code == 'STAGE7_NOT_CONFIGURED'


def _project_with_stage6(project_id_holder: dict) -> str:
    project = storage.create_project_sync(CreateProjectRequest(title='acme 收纳盒'))
    project_id_holder['id'] = project.id
    storage.update_project_sync(
        project.id,
        lambda current: current.model_copy(
            update={
                'script': current.script.model_copy(
                    update={
                        'shots': [
                            StoryboardShot(
                                shot_id='S1',
                                shot_index=1,
                                visual_prompt='box on table',
                            )
                        ]
                    }
                ),
                'stage6_template': current.stage6_template.model_copy(
                    update={
                        'shot_prompts': [
                            Stage6ShotPromptItem(
                                shot_id='S1', prompt_en='box on table'
                            )
                        ]
                    }
                ),
            }
        ),
    )
    return project.id


async def test_submit_requires_stage6_template(config_home):
    project = storage.create_project_sync(CreateProjectRequest(title='acme 空项目'))
    with pytest.raises(HTTPException) as error:
        await router_mod.submit_project_stage7(
            project.id, Stage7SubmitRequest(), object()
        )
    assert error.value.status_code == 409
    assert error.value.detail['code'] == 'STAGE6_REQUIRED'


async def test_submit_requires_configured_video_api(config_home):
    holder: dict = {}
    project_id = _project_with_stage6(holder)
    with pytest.raises(HTTPException) as error:
        await router_mod.submit_project_stage7(
            project_id, Stage7SubmitRequest(), object()
        )
    assert error.value.status_code == 409
    assert error.value.detail['code'] == 'STAGE7_NOT_CONFIGURED'


async def test_submit_returns_task_id_without_blocking(config_home, monkeypatch):
    holder: dict = {}
    project_id = _project_with_stage6(holder)
    video_api_settings.save_settings({
        'base_url': 'https://video.example.com',
        'api_key': 'sk-test',
    })
    ran: list[str] = []

    async def fake_run(project, **kwargs):
        ran.append(project)

    monkeypatch.setattr(router_mod, '_run_project_stage7', fake_run)
    result = await router_mod.submit_project_stage7(
        project_id,
        Stage7SubmitRequest(model='seedance-2.0', ratio='16:9', duration='5'),
        object(),
    )
    assert result['status'] == 'submitted'
    assert result['task_id'].startswith('p7_')
    await asyncio.sleep(0)
    assert ran == [project_id]


async def test_status_reads_failed_record(config_home):
    holder: dict = {}
    project_id = _project_with_stage6(holder)
    stage7_remote._save_record(
        project_id, task_id='T-1', status='failed', message='内容审核未通过'
    )

    class FakeResponse:
        headers: dict = {}

    view = await router_mod.get_project_stage7_status(
        project_id, 'p7_unknown', FakeResponse(), object()
    )
    assert view['status'] == 'failed'
    assert '内容审核未通过' in view['message']


def test_legacy_config_without_protocol_or_default_model_loads_cleanly(
    config_home,
):
    config_home.parent.mkdir(parents=True, exist_ok=True)
    legacy_cipher = encrypt_password(
        json.dumps({
            'base_url': 'https://legacy.example.com',
            'api_key': 'sk-legacy-only',
        })
    )
    config_home.write_text(
        json.dumps({'version': 1, 'ciphertext': legacy_cipher}),
        encoding='utf-8',
    )
    pub = video_api_settings.public_settings()
    assert pub['configured'] is True
    assert pub['base_url'] == 'https://legacy.example.com'
    assert pub['protocol'] == 'auto'
    assert pub['default_model'] == ''
    cfg = video_api_settings.resolve_config()
    assert cfg.protocol == 'auto'
    assert cfg.api_key == 'sk-legacy-only'


def test_save_protocol_and_default_model_validates_and_persists(config_home):
    saved = video_api_settings.save_settings({
        'base_url': 'https://video.example.com/v1',
        'api_key': 'sk-test-secret',
        'protocol': 'openai_videos',
        'default_model': 'gemini-omni-1.2-flash',
    })
    assert saved['protocol'] == 'openai_videos'
    assert saved['default_model'] == 'gemini-omni-1.2-flash'
    assert 'sk-test-secret' not in str(saved)

    with pytest.raises(ValueError):
        video_api_settings.save_settings({'protocol': 'grpc'})
    with pytest.raises(ValueError):
        video_api_settings.save_settings({'default_model': '../bad-model'})
    with pytest.raises(ValueError):
        video_api_settings.save_settings({'default_model': 'has space'})

    cleared = video_api_settings.save_settings({'default_model': ''})
    assert cleared['default_model'] == ''


def test_video_api_models_route_filters_chat_models_and_enforces_range_400(
    config_home, tmp_path
):
    video_api_settings.save_settings({
        'base_url': 'https://video.example.com/v1',
        'api_key': 'sk-secret-video-key',
        'protocol': 'auto',
        'default_model': 'gemini-omni-1.2-flash',
    })

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'GET' and request.url.path == '/v1/models':
            assert (
                request.headers['authorization'] == 'Bearer sk-secret-video-key'
            )
            return httpx.Response(
                200,
                json={
                    'object': 'list',
                    'data': [
                        {
                            'id': 'gemini-omni-1.2-flash',
                            'capability_options': {
                                'video_aspect_ratios': ['16:9', '9:16'],
                                'video_duration_range': [
                                    'min=3',
                                    'max=15',
                                    'step=1',
                                    'default=10',
                                ],
                                'video_output_resolutions': [
                                    '360p',
                                    '720p',
                                    '1080p',
                                    '4k',
                                ],
                                'video_tasks': [
                                    'text_to_video',
                                    'image_to_video',
                                    'reference_to_video',
                                ],
                            },
                        },
                        {
                            'id': 'gemini-omni-1.1-flash',
                            'aliases': ['veo-3.1-generate-preview'],
                            'capability_options': {
                                'video_duration_range': [
                                    'min=3',
                                    'max=10',
                                    'step=1',
                                    'default=8',
                                ],
                                'video_tasks': ['text_to_video'],
                            },
                        },
                        {
                            'id': 'gemini-2.5-pro',
                            'capabilities': {'agentic_video': True},
                        },
                        {
                            'id': 'gpt-4o',
                            'capabilities': {'vision': True},
                        },
                    ],
                },
            )
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    batch_store = BatchStore(tmp_path / 'batch.json')

    async def _noop_runner(_step, _item, _job):
        return None

    batch_svc = BatchService(batch_store, _noop_runner)

    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[router_mod.get_current_user] = lambda: (
        SimpleNamespace(id='u-1', username='tester', role='admin')
    )
    app.dependency_overrides[router_mod.get_video_api_client] = (
        lambda: mock_client
    )
    app.dependency_overrides[router_mod.get_batch_service] = lambda: batch_svc

    with TestClient(app) as client:
        res = client.get('/api/video-studio/video-api/models')
        assert res.status_code == 200
        body = res.json()
        assert 'sk-secret-video-key' not in res.text
        ids = [m['id'] for m in body['models']]
        assert ids == ['gemini-omni-1.2-flash', 'gemini-omni-1.1-flash']
        assert 'gemini-2.5-pro' not in ids
        assert 'gpt-4o' not in ids
        m12 = body['models'][0]
        assert m12['duration_range'] == {
            'min': 3,
            'max': 15,
            'step': 1,
            'default': 10,
        }
        assert m12['aspect_ratios'] == ['16:9', '9:16']
        assert m12['resolutions'] == ['360p', '720p', '1080p', '4k']
        assert m12['tasks'] == [
            'text_to_video',
            'image_to_video',
            'reference_to_video',
        ]
        assert body['models'][1]['aliases'] == ['veo-3.1-generate-preview']

        cat = client.get('/api/video-studio/catalog').json()
        assert cat['video_api']['default_model'] == 'gemini-omni-1.2-flash'
        assert [m['id'] for m in cat['video_api']['models']] == ids

        holder: dict = {}
        pid = _project_with_stage6(holder)

        # Out-of-range duration (30 > 15) returns 400 with legal range
        bad_dur = client.post(
            f'/api/video-studio/projects/{pid}/stage7/submit',
            json={
                'model': 'gemini-omni-1.2-flash',
                'ratio': '9:16',
                'duration': '30',
            },
        )
        assert bad_dur.status_code == 400
        assert '3–15' in bad_dur.json()['detail']['message']

        # Unsupported ratio 1:1 returns 400
        bad_ratio = client.post(
            f'/api/video-studio/projects/{pid}/stage7/submit',
            json={
                'model': 'gemini-omni-1.2-flash',
                'ratio': '1:1',
                'duration': '8',
            },
        )
        assert bad_ratio.status_code == 400
        assert '1:1' in bad_ratio.json()['detail']['message']

        # Batch start with default duration 30 for gemini model returns 400
        bad_batch = client.post(
            '/api/video-studio/batch/start',
            json={
                'output_dir': str(tmp_path / 'out'),
                'model': 'gemini-omni-1.2-flash',
                'ratio': '9:16',
                'urls': ['https://www.tiktok.com/@u/video/1000000000000000001'],
            },
        )
        assert bad_batch.status_code == 400
        assert '3–15' in bad_batch.json()['detail']['message']

        # Batch start with taobao-main-video stays local and accepts 3:4 / 30s
        ok_local_batch = client.post(
            '/api/video-studio/batch/start',
            json={
                'output_dir': str(tmp_path / 'out'),
                'model': 'taobao-main-video',
                'ratio': '3:4',
                'duration': '30',
                'urls': ['https://www.tiktok.com/@u/video/1000000000000000001'],
            },
        )
        assert ok_local_batch.status_code == 200

    asyncio.run(mock_client.aclose())


def test_stage7_http_submit_poll_download_openai_videos(config_home):
    mp4 = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 1024
    video_api_settings.save_settings({
        'base_url': 'https://video.example.com/v1',
        'api_key': 'sk-route-test',
        'protocol': 'auto',
        'default_model': 'gemini-omni-1.2-flash',
    })

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST' and request.url.path == '/v1/videos':
            body = json.loads(request.content)
            assert body['model'] == 'gemini-omni-1.2-flash'
            assert body['seconds'] == '8'
            assert body['size'] == '1280x720'
            return httpx.Response(
                200, json={'id': 'omni-route-1', 'status': 'queued'}
            )
        if (
            request.method == 'GET'
            and request.url.path == '/v1/videos/omni-route-1'
        ):
            return httpx.Response(
                200, json={'id': 'omni-route-1', 'status': 'completed'}
            )
        if (
            request.method == 'GET'
            and request.url.path == '/v1/videos/omni-route-1/content'
        ):
            assert request.headers['authorization'] == 'Bearer sk-route-test'
            return httpx.Response(200, content=mp4)
        return httpx.Response(404)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[router_mod.get_current_user] = lambda: (
        SimpleNamespace(id='u-1', username='tester', role='admin')
    )
    app.dependency_overrides[router_mod.get_video_api_client] = (
        lambda: mock_client
    )

    holder: dict = {}
    pid = _project_with_stage6(holder)
    with TestClient(app) as client:
        # Omit model -> uses saved default_model 'gemini-omni-1.2-flash'
        sub = client.post(
            f'/api/video-studio/projects/{pid}/stage7/submit',
            json={'ratio': '16:9', 'duration': '8'},
        )
        assert sub.status_code == 200
        assert sub.json()['model'] == 'gemini-omni-1.2-flash'
        tid = sub.json()['task_id']
        view = {'status': 'run'}
        for _ in range(50):
            view = client.get(
                f'/api/video-studio/projects/{pid}/stage7/{tid}'
            ).json()
            if view['status'] != 'run':
                break
            time.sleep(0.02)
        assert view['status'] == 'done', view
        saved = storage.resolve_project_file_sync(
            pid, 'stage7/omni-route-1.mp4'
        )
        assert saved.read_bytes() == mp4
        versions = client.get(f'/api/video-studio/projects/{pid}/stage7').json()
        assert [row['task_id'] for row in versions] == [tid]
        assert client.get(versions[0]['file_url']).content == mp4
        missing = client.get(f'/api/video-studio/projects/{pid}/stage7/p7_ffffffffffff')
        assert missing.status_code == 404

    asyncio.run(mock_client.aclose())


def test_video_api_models_route_scrubs_api_key_on_upstream_error(config_home):
    video_api_settings.save_settings({
        'base_url': 'https://video.example.com/v1',
        'api_key': 'sk-must-not-leak-999',
    })

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={'error': {'message': 'bad key sk-must-not-leak-999'}},
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[router_mod.get_current_user] = lambda: (
        SimpleNamespace(id='u-1', username='tester', role='admin')
    )
    app.dependency_overrides[router_mod.get_video_api_client] = (
        lambda: mock_client
    )

    with TestClient(app) as client:
        res = client.get('/api/video-studio/video-api/models')
        assert res.status_code == 502
        assert 'sk-must-not-leak-999' not in res.text

    asyncio.run(mock_client.aclose())
