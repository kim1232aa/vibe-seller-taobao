"""Offline API & gateway tests for Free Studio (VISION_FAKE + mock providers)."""

from __future__ import annotations

import http.client
import io
from pathlib import Path
import socket
from types import SimpleNamespace
import urllib.request
import zipfile

import aiohttp
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app import config as app_config, vision
from app.auth import get_current_user
from app.free_studio.gateway import generate_free_studio_image
from app.free_studio.schemas import CreateTurnRequest
from app.free_studio.service import FreeStudioService, get_free_studio_service
from app.main_3_4 import gateway_health, gateway_models
from app.routers.free_studio import router as free_studio_router

pytestmark = pytest.mark.unit


def _png_bytes(
    width: int = 240, height: int = 320, color: tuple[int, int, int] = (70, 120, 210)
) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _offline_network_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def _deny(*_args, **_kwargs):
        raise AssertionError('Real network call attempted in offline unit test')

    monkeypatch.setattr(urllib.request, 'urlopen', _deny)
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', _deny)
    monkeypatch.setattr(http.client.HTTPConnection, 'request', _deny)
    monkeypatch.setattr(http.client.HTTPSConnection, 'request', _deny)
    monkeypatch.setattr(socket, 'create_connection', _deny)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', _deny)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', _deny)
    monkeypatch.setattr(aiohttp.ClientSession, '_request', _deny)

    user_dir = tmp_path / 'vibe_home'
    user_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', user_dir)
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', user_dir / 'vision.json')
    monkeypatch.setattr(gateway_health, 'COOLDOWN_PATH', None)
    for env in (
        'KIE_API_KEY',
        'MAGPIE_API_KEY',
        'MAGPIE_BASE_URL',
        'BIRDSUN_KEYS',
        'BIRDSUN_BASE',
        'NANO_BANANA_KEY',
        'NANO_BANANA_BASE',
        'VISION_FAKE',
        'FREE_STUDIO_DIR',
    ):
        monkeypatch.delenv(env, raising=False)
    gateway_models.clear_gateway_models_cache()
    gateway_health.reset_default_coordinator()
    yield user_dir
    gateway_models.clear_gateway_models_cache()
    gateway_health.reset_default_coordinator()


@pytest.fixture
def studio_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('VISION_FAKE', '1')
    root = tmp_path / 'free_studio_data'
    state = {'calls': [], 'fail_indices': set()}

    async def _fake_generate(
        *,
        prompt: str,
        model: str,
        provider: str,
        aspect_ratio: str,
        reference_paths: list[Path],
        staging_parent: Path | None = None,
        output_size: str = '2k',
        stop_checker=None,
    ) -> bytes:
        idx = len(state['calls'])
        state['calls'].append({
            'prompt': prompt,
            'model': model,
            'provider': provider,
            'aspect_ratio': aspect_ratio,
            'refs': [p.name for p in reference_paths],
            'output_size': output_size,
        })
        if idx in state['fail_indices']:
            raise RuntimeError('模拟单张失败 502')
        return await generate_free_studio_image(
            prompt=prompt,
            model=model,
            provider=provider,
            aspect_ratio=aspect_ratio,
            reference_paths=reference_paths,
            staging_parent=staging_parent,
            output_size=output_size,
            stop_checker=stop_checker,
        )

    svc = FreeStudioService(root, generate_fn=_fake_generate)
    app = FastAPI()
    app.include_router(free_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_free_studio_service] = lambda: svc

    with TestClient(app) as client:
        yield client, svc, root, state


def test_models_endpoint_returns_capabilities_and_health(studio_env):
    client, _, _, _ = studio_env
    res = client.get('/api/free-studio/models')
    assert res.status_code == 200
    body = res.json()
    assert body['fake'] is True
    assert body['gateway_ready'] is True
    assert len(body['generation_models']) > 0
    first_id = body['generation_models'][0]
    assert first_id in body['model_capabilities']
    assert isinstance(body['gateway_health'], list)


def test_unconfigured_gateway_blocked_when_not_fake(tmp_path: Path, monkeypatch):
    monkeypatch.delenv('VISION_FAKE', raising=False)
    svc = FreeStudioService(tmp_path / 'fs_real_check')
    app = FastAPI()
    app.include_router(free_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', role='admin'
    )
    app.dependency_overrides[get_free_studio_service] = lambda: svc

    with TestClient(app) as client:
        models_res = client.get('/api/free-studio/models')
        assert models_res.status_code == 200
        assert models_res.json()['gateway_ready'] is False
        res = client.post(
            '/api/free-studio/turns',
            json={'prompt': '测试海报', 'count': 1, 'wait': True},
        )
        assert res.status_code == 400
        assert res.json()['detail']['code'] == 'gateway_not_configured'


def test_text_to_image_batch_1_to_20_and_session_lifecycle(studio_env):
    client, _, root, state = studio_env

    # Reject count > 20 or <= 0
    assert (
        client.post(
            '/api/free-studio/turns',
            json={'prompt': '超出上限', 'count': 21, 'wait': True},
        ).status_code
        == 422
    )
    assert (
        client.post(
            '/api/free-studio/turns',
            json={'prompt': '零张', 'count': 0, 'wait': True},
        ).status_code
        == 422
    )

    # Create session with 20 images at once
    res = client.post(
        '/api/free-studio/turns',
        json={
            'prompt': '极简电商春装海报，柔和自然光',
            'model': 'gptfree-pool/gpt-image-2.6',
            'output_size': '2k',
            'aspect_ratio': '3:4',
            'count': 20,
            'wait': True,
        },
    )
    assert res.status_code == 200
    data = res.json()
    session = data['session']
    turn = data['turn']
    sid = session['id']
    tid = turn['id']
    assert turn['mode'] == 'generate'
    assert turn['count'] == 20
    assert turn['status'] == 'success'
    assert len(turn['images']) == 20
    assert all(img['status'] == 'success' for img in turn['images'])
    assert len(state['calls']) == 20

    # Image serving & ZIP download work
    first_img = turn['images'][0]
    img_res = client.get(first_img['image_url'])
    assert img_res.status_code == 200
    assert img_res.headers['content-type'] == 'image/png'

    zip_res = client.get(f'/api/free-studio/sessions/{sid}/turns/{tid}/download.zip')
    assert zip_res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        names = zf.namelist()
        assert 'prompt.txt' in names
        assert len([n for n in names if n.endswith('.png')]) == 20
        assert '极简电商春装海报' in zf.read('prompt.txt').decode('utf-8')

    # Rename session
    rename_res = client.patch(
        f'/api/free-studio/sessions/{sid}', json={'title': '春装海报会话'}
    )
    assert rename_res.status_code == 200
    assert rename_res.json()['title'] == '春装海报会话'

    # List sessions & library aggregation snapshot
    assert len(client.get('/api/free-studio/sessions').json()) == 1
    svc = app_service = get_free_studio_service()
    del svc, app_service
    # Storage outside repo under tmp_path
    assert (root / 'state.json').is_file()

    # Delete single turn, then clear all sessions
    del_turn_res = client.delete(
        f'/api/free-studio/sessions/{sid}/turns/{tid}'
    )
    assert del_turn_res.status_code == 200
    assert del_turn_res.json()['turns'] == []

    clear_res = client.delete('/api/free-studio/sessions')
    assert clear_res.status_code == 200
    assert client.get('/api/free-studio/sessions').json() == []


def test_edit_mode_reference_control_auto_ratio_and_single_retry(studio_env):
    client, svc, _, state = studio_env

    # Upload 2 reference images (3:4 portrait)
    up_res = client.post(
        '/api/free-studio/references',
        data={'usage': 'person'},
        files=[
            ('files', ('model.png', _png_bytes(300, 400), 'image/png')),
            ('files', ('coat.png', _png_bytes(300, 400), 'image/png')),
        ],
    )
    assert up_res.status_code == 200
    refs = up_res.json()
    assert len(refs) == 2

    # Simulate failure on second image in first batch
    state['fail_indices'].add(1)
    turn_res = client.post(
        '/api/free-studio/turns',
        json={
            'prompt': '同款模特穿大衣在咖啡馆门口',
            'model': 'gptfree-pool/gpt-image-2.6',
            'mode': 'edit',
            'output_size': '4k',
            'aspect_ratio': '',
            'count': 2,
            'references': [
                {'ref_id': refs[0]['ref_id'], 'usage': 'person', 'name': 'model.png'},
                {'ref_id': refs[1]['ref_id'], 'usage': 'product', 'name': 'coat.png'},
            ],
            'reference_strengths': {
                'person': 92,
                'style': 50,
                'pose': 70,
                'composition': 45,
                'product': 96,
                'general': 80,
            },
            'wait': True,
        },
    )
    assert turn_res.status_code == 200
    body = turn_res.json()
    sid = body['session']['id']
    turn = body['turn']
    assert turn['mode'] == 'edit'
    assert turn['resolved_aspect_ratio'] == '3:4'
    assert turn['status'] == 'error'
    assert turn['images'][0]['status'] == 'success'
    assert turn['images'][1]['status'] == 'error'
    assert '[参考图控制]' in turn['effective_prompt']
    assert '1. 人物参考（model.png）' in turn['effective_prompt']
    assert '2. 产品参考（coat.png）' in turn['effective_prompt']
    assert '[人物一致性] 92/100，强一致，尽量贴近参考图' in turn['effective_prompt']
    assert '[产品一致性] 96/100，强一致，尽量贴近参考图' in turn['effective_prompt']

    # Single-image retry succeeds
    failed_img_id = turn['images'][1]['id']
    retry_res = client.post(
        f'/api/free-studio/sessions/{sid}/turns/{turn["id"]}/images/{failed_img_id}/retry',
        json={'wait': True},
    )
    assert retry_res.status_code == 200
    retried_turn = retry_res.json()['turn']
    assert retried_turn['status'] == 'success'
    assert all(img['status'] == 'success' for img in retried_turn['images'])

    # Regenerate whole turn
    regen_res = client.post(
        f'/api/free-studio/sessions/{sid}/turns/{turn["id"]}/regenerate',
        json={'wait': True},
    )
    assert regen_res.status_code == 200
    assert len(regen_res.json()['session']['turns']) == 2

    # Turn result can be cloned as a new reference image
    ok_img = retried_turn['images'][0]
    from_img_res = client.post(
        '/api/free-studio/references/from-image',
        json={
            'session_id': sid,
            'turn_id': turn['id'],
            'image_id': ok_img['id'],
            'usage': 'style',
        },
    )
    assert from_img_res.status_code == 200
    assert from_img_res.json()['usage'] == 'style'

    # Library snapshot sees succeeded outputs
    lib_assets = svc.storage.list_library_assets_sync()
    assert len(lib_assets) == 4
    assert all(a['source'] == 'free_studio' for a in lib_assets)


def test_illegal_model_size_combination_rejected_at_api(studio_env):
    client, _, _, _ = studio_env
    res = client.post(
        '/api/free-studio/turns',
        json={
            'prompt': '测试非法尺寸',
            'model': 'doubao-seedream-4-5',
            'output_size': '4k',
            'aspect_ratio': '3:4',
            'count': 1,
            'wait': True,
        },
    )
    assert res.status_code == 400
    assert res.json()['detail']['code'] == 'invalid_size_combination'

    video_res = client.post(
        '/api/free-studio/turns',
        json={
            'prompt': '测试视频模型拦截',
            'model': 'doubao-seedance-2-fast',
            'output_size': '2k',
            'aspect_ratio': '1:1',
            'count': 1,
            'wait': True,
        },
    )
    assert video_res.status_code == 400
    assert video_res.json()['detail']['code'] == 'video_model_unsupported'


async def test_gateway_calls_vision_generate_image_across_all_4_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    recorded: list[dict] = []

    async def _mock_vision_generate(**kwargs):
        recorded.append(kwargs)
        return _png_bytes(512, 512)

    monkeypatch.setattr(vision, 'generate_image', _mock_vision_generate)
    monkeypatch.setattr(vision, 'is_fake', lambda: False)
    vision.save_vision_config(
        kie_api_key='sk-kie-fake-1111',
        magpie_api_key='sk-mag-fake-2222',
        magpie_base_url='https://magpie.example',
        extra={
            'birdsun_keys': ['sk-bird-fake-3333'],
            'birdsun_base': 'https://birdsun.example/v1',
            'nano_banana_key': 'sk-nano-fake-4444',
            'nano_banana_base': 'https://nano.example',
        },
    )

    svc = FreeStudioService(tmp_path / 'fs_four_providers')
    for model_id, expected_provider in [
        ('kie:nano-banana-pro-2k', 'kie'),
        ('gptfree-pool/gpt-image-2.6', 'magpie'),
        ('birdsun:gpt-image-2.5-sunburst', 'birdsun'),
        ('nano:gemini-nano-banana-2.1', 'nano'),
    ]:
        res = await svc.create_turn(
            CreateTurnRequest(
                prompt=f'test {expected_provider}',
                model=model_id,
                output_size='2k',
                aspect_ratio='1:1',
                count=1,
                wait=True,
            )
        )
        assert res.turn.provider == expected_provider
        assert res.turn.status == 'success'

    assert [c['provider'] for c in recorded] == [
        'kie',
        'magpie',
        'birdsun',
        'nano',
    ]


def test_gateway_cooldown_blocks_dispatch_and_delete_parts_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv('VISION_FAKE', '1')
    svc = FreeStudioService(tmp_path / 'fs_cooldown')
    app = FastAPI()
    app.include_router(free_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', role='admin'
    )
    app.dependency_overrides[get_free_studio_service] = lambda: svc

    with TestClient(app) as client:
        created = client.post(
            '/api/free-studio/turns',
            json={'prompt': '保留结果删提示词', 'count': 1, 'wait': True},
        )
        assert created.status_code == 200
        sid = created.json()['session']['id']
        tid = created.json()['turn']['id']

        part_prompt = client.delete(
            f'/api/free-studio/sessions/{sid}/turns/{tid}?part=prompt'
        )
        assert part_prompt.status_code == 200
        t_after = part_prompt.json()['turns'][0]
        assert t_after['prompt_deleted'] is True
        assert t_after['results_deleted'] is False
        assert t_after['images'][0]['status'] == 'success'

        part_results = client.delete(
            f'/api/free-studio/sessions/{sid}/turns/{tid}?part=results'
        )
        assert part_results.status_code == 200
        assert part_results.json()['turns'] == []

        del_session = client.delete(f'/api/free-studio/sessions/{sid}')
        assert del_session.status_code == 200
        assert client.get(f'/api/free-studio/sessions/{sid}').status_code == 404

    # Real mode with all keys in 24h cooldown returns 503
    monkeypatch.delenv('VISION_FAKE', raising=False)
    vision.save_vision_config(
        magpie_api_key='sk-cool-fake-0001',
        magpie_base_url='https://magpie.example',
    )
    coord = gateway_health.get_default_coordinator()
    ident = gateway_health.key_identity('sk-cool-fake-0001')
    coord.note_error(
        ident,
        gateway_health.UpstreamError(
            status_code=429, message='file upload limit reached'
        ),
    )
    with TestClient(app) as client:
        blocked = client.post(
            '/api/free-studio/turns',
            json={
                'prompt': '冷却中不可提交',
                'model': 'gptfree-pool/gpt-image-2.6',
                'count': 1,
                'wait': True,
            },
        )
        assert blocked.status_code == 503
        assert blocked.json()['detail']['code'] == 'all_keys_in_cooldown'


def test_path_traversal_and_auth_guards(studio_env):
    client, _, _, _ = studio_env
    assert (
        client.get('/api/free-studio/images/../../etc/passwd').status_code
        in (400, 404)
    )
    assert client.get('/api/free-studio/references/bad..id/file').status_code == 400

    def _deny_auth():
        raise HTTPException(401, 'Not authenticated')

    client.app.dependency_overrides[get_current_user] = _deny_auth
    assert client.get('/api/free-studio/sessions').status_code == 401
    assert client.get('/api/free-studio/models').status_code == 401
