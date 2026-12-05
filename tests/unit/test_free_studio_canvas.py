"""Offline unit tests for Free Studio Node Canvas, image edits, PSD, and ZIP."""

from __future__ import annotations

import http.client
import io
import json
from pathlib import Path
import socket
from types import SimpleNamespace
import urllib.request
import zipfile

import aiohttp
from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from PIL import Image, ImageDraw
import pytest

from app import config as app_config, vision
from app.auth import get_current_user
from app.free_studio.gateway import generate_free_studio_image
from app.free_studio.service import FreeStudioService, get_free_studio_service
from app.main_3_4 import gateway_health, gateway_models
from app.routers.free_studio import router as free_studio_router

pytestmark = pytest.mark.unit


def _sample_png(
    w: int = 240,
    h: int = 180,
    bg: tuple[int, int, int] = (255, 255, 255),
    fg: tuple[int, int, int] = (40, 90, 200),
) -> bytes:
    img = Image.new('RGB', (w, h), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([w // 4, h // 4, (w * 3) // 4, (h * 3) // 4], fill=fg)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _triptych_png() -> bytes:
    img = Image.new('RGB', (360, 200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, 108, 190], fill=(210, 60, 60))
    draw.rectangle([130, 10, 228, 190], fill=(60, 170, 80))
    draw.rectangle([250, 10, 350, 190], fill=(60, 90, 210))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _offline_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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

    home = tmp_path / 'vibe_home'
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', home)
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', home / 'vision.json')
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
    yield home
    gateway_models.clear_gateway_models_cache()
    gateway_health.reset_default_coordinator()


@pytest.fixture
def canvas_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('VISION_FAKE', '1')
    root = tmp_path / 'fs_canvas_root'
    calls: list[dict] = []

    async def _fake_gen(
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
        calls.append({
            'prompt': prompt,
            'model': model,
            'provider': provider,
            'aspect_ratio': aspect_ratio,
            'refs': [p.name for p in reference_paths],
            'output_size': output_size,
        })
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

    svc = FreeStudioService(root, generate_fn=_fake_gen)
    app = FastAPI()
    app.include_router(free_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_free_studio_service] = lambda: svc
    with TestClient(app) as client:
        yield client, svc, root, calls


def test_capabilities_clearly_distinguish_real_and_unavailable_ops(canvas_env):
    client, _, _, _ = canvas_env
    res = client.get('/api/free-studio/capabilities')
    assert res.status_code == 200
    body = res.json()
    ops = {row['id']: row for row in body['operations']}
    assert ops['crop']['available'] is True
    assert ops['white_bg']['available'] is True
    assert ops['psd']['available'] is True
    assert ops['ai_upscale']['available'] is False
    assert ops['ai_segment']['available'] is False
    assert ops['video_audio']['available'] is False
    assert len(body['prompt_templates']) >= 3


def test_local_image_edits_and_psd_roundtrip(canvas_env):
    client, _, _, _ = canvas_env
    up = client.post(
        '/api/free-studio/references',
        data={'usage': 'product'},
        files=[('files', ('shirt.png', _sample_png(240, 180), 'image/png'))],
    )
    assert up.status_code == 200
    ref_id = up.json()[0]['ref_id']

    # Crop
    cropped = client.post(
        '/api/free-studio/edits/crop',
        json={
            'ref_id': ref_id,
            'x': 0.25,
            'y': 0.25,
            'width': 0.5,
            'height': 0.5,
            'normalized': True,
        },
    )
    assert cropped.status_code == 200
    assert cropped.json()['asset']['width'] == 120
    assert cropped.json()['asset']['height'] == 90

    # Rotate 90
    rot = client.post(
        '/api/free-studio/edits/rotate',
        json={'ref_id': ref_id, 'angle': 90, 'flip_x': True},
    )
    assert rot.status_code == 200
    assert rot.json()['asset']['width'] == 180
    assert rot.json()['asset']['height'] == 240

    # Resize (non-AI Lanczos)
    resized = client.post(
        '/api/free-studio/edits/resize',
        json={'ref_id': ref_id, 'width': 160, 'height': 120},
    )
    assert resized.status_code == 200
    assert resized.json()['asset']['width'] == 160
    assert '非 AI 超分' in resized.json()['note']

    # Cutout white bg -> RGBA transparent PNG
    cutout = client.post(
        '/api/free-studio/edits/white-bg',
        json={'ref_id': ref_id, 'action': 'cutout', 'tolerance': 25},
    )
    assert cutout.status_code == 200
    cut_bytes = client.get(cutout.json()['asset']['url']).content
    with Image.open(io.BytesIO(cut_bytes)) as im:
        assert im.mode == 'RGBA'
        assert im.getchannel('A').getpixel((0, 0)) == 0
        assert im.getchannel('A').getpixel((120, 90)) == 255

    # Adjust & composite + mask save
    adj = client.post(
        '/api/free-studio/edits/adjust',
        json={'ref_id': ref_id, 'brightness': 1.2, 'contrast': 1.1},
    )
    assert adj.status_code == 200

    overlay_b64 = (
        'data:image/png;base64,'
        + __import__('base64').b64encode(_sample_png(60, 60)).decode('ascii')
    )
    comp = client.post(
        '/api/free-studio/edits/composite',
        json={
            'base': {'ref_id': ref_id},
            'overlay_data_url': overlay_b64,
            'x': 0.1,
            'y': 0.1,
            'opacity': 0.8,
        },
    )
    assert comp.status_code == 200

    mask_res = client.post(
        '/api/free-studio/edits/mask',
        json={'source': {'ref_id': ref_id}, 'mask_data_url': overlay_b64},
    )
    assert mask_res.status_code == 200
    assert mask_res.json()['operation'] == 'mask'

    # Grid split 2x2 and triptych split
    up_tri = client.post(
        '/api/free-studio/references',
        data={'usage': 'general'},
        files=[('files', ('tri.png', _triptych_png(), 'image/png'))],
    )
    tri_id = up_tri.json()[0]['ref_id']
    split_grid = client.post(
        '/api/free-studio/edits/split',
        json={'ref_id': ref_id, 'mode': 'grid', 'cols': 2, 'rows': 2},
    )
    assert split_grid.status_code == 200
    assert len(split_grid.json()['assets']) == 4

    split_tri = client.post(
        '/api/free-studio/edits/split',
        json={'ref_id': tri_id, 'mode': 'triptych'},
    )
    assert split_tri.status_code == 200
    assert len(split_tri.json()['assets']) == 3

    # PSD export -> re-upload PSD -> converted cleanly to PNG
    psd_res = client.get(f'/api/free-studio/references/{ref_id}/psd')
    assert psd_res.status_code == 200
    assert psd_res.content[:4] == b'8BPS'

    reup = client.post(
        '/api/free-studio/references',
        data={'usage': 'style'},
        files=[('files', ('design.psd', psd_res.content, 'application/octet-stream'))],
    )
    assert reup.status_code == 200
    assert reup.json()[0]['width'] == 240
    assert reup.json()[0]['height'] == 180


def test_canvas_dag_generation_confirm_gate_history_and_zip_roundtrip(
    canvas_env, tmp_path: Path
):
    client, svc, _, calls = canvas_env

    # Upload 2 assets (character + prop)
    up = client.post(
        '/api/free-studio/references',
        data={'usage': 'general'},
        files=[
            ('files', ('model.png', _sample_png(300, 400, fg=(180, 70, 90)), 'image/png')),
            ('files', ('bag.png', _sample_png(300, 300, fg=(40, 140, 90)), 'image/png')),
        ],
    )
    ref_char, ref_prop = up.json()

    # Create canvas project with character, scene, prop -> image1 -> image2
    create_res = client.post(
        '/api/free-studio/canvases',
        json={
            'title': '新品手袋棚拍画布',
            'viewport': {'x': 40, 'y': -20, 'zoom': 0.85},
            'nodes': [
                {
                    'id': 'nd_char',
                    'kind': 'character',
                    'title': '主模特',
                    'x': 40,
                    'y': 40,
                    'description': '25岁亚洲女模特，干练短发',
                    'usage': 'person',
                    'ref_id': ref_char['ref_id'],
                },
                {
                    'id': 'nd_scene',
                    'kind': 'scene',
                    'title': '咖啡厅',
                    'x': 40,
                    'y': 260,
                    'description': '午后斜阳木质咖啡桌，柔和暖光',
                    'usage': 'composition',
                },
                {
                    'id': 'nd_prop',
                    'kind': 'prop',
                    'title': '真皮手袋',
                    'x': 40,
                    'y': 460,
                    'description': '焦糖色牛皮托特包，金属扣件不变',
                    'usage': 'product',
                    'ref_id': ref_prop['ref_id'],
                },
                {
                    'id': 'nd_img1',
                    'kind': 'image',
                    'title': '初稿海报',
                    'x': 420,
                    'y': 160,
                    'prompt': '@主模特 手提 @真皮手袋 在 @咖啡厅 自然街拍',
                    'model': 'gptfree-pool/gpt-image-2.6',
                    'output_size': '2k',
                    'aspect_ratio': '3:4',
                    'count': 2,
                },
                {
                    'id': 'nd_img2',
                    'kind': 'image',
                    'title': '二次延展',
                    'x': 800,
                    'y': 160,
                    'prompt': '延续 @初稿海报 的构图，背景调整为黄昏街头霓虹',
                    'model': 'gptfree-pool/gpt-image-2.6',
                    'output_size': '2k',
                    'aspect_ratio': '3:4',
                    'count': 1,
                },
            ],
            'edges': [
                {'id': 'e1', 'source': 'nd_char', 'target': 'nd_img1', 'usage': 'auto'},
                {'id': 'e2', 'source': 'nd_scene', 'target': 'nd_img1', 'usage': 'auto'},
                {'id': 'e3', 'source': 'nd_prop', 'target': 'nd_img1', 'usage': 'auto'},
                {'id': 'e4', 'source': 'nd_img1', 'target': 'nd_img2', 'usage': 'style'},
            ],
        },
    )
    assert create_res.status_code == 200
    cid = create_res.json()['id']

    # Preview shows composed DAG prompt + effective instruction without billing
    prev = client.post(f'/api/free-studio/canvases/{cid}/nodes/nd_img1/preview')
    assert prev.status_code == 200
    pbody = prev.json()
    assert pbody['mode'] == 'edit'
    assert '[角色设定 @主模特]' in pbody['prompt']
    assert '[场景设定 @咖啡厅]' in pbody['prompt']
    assert '[道具/商品 @真皮手袋]' in pbody['prompt']
    assert '[参考图控制]' in pbody['effective_prompt']
    assert len(pbody['references']) == 2
    assert len(calls) == 0

    # Confirmed=False is rejected by confirm gate
    blocked = client.post(
        f'/api/free-studio/canvases/{cid}/nodes/nd_img1/generate',
        json={'confirmed': False, 'wait': True},
    )
    assert blocked.status_code == 400
    assert blocked.json()['detail']['code'] == 'confirmation_required'

    # Execute node 1 with confirmation
    gen1 = client.post(
        f'/api/free-studio/canvases/{cid}/nodes/nd_img1/generate',
        json={'confirmed': True, 'wait': True},
    )
    assert gen1.status_code == 200
    g1_body = gen1.json()
    assert g1_body['turn']['status'] == 'success'
    assert len(g1_body['turn']['images']) == 2
    assert len(calls) == 2

    # Execute downstream node 2: automatically clones nd_img1 output as reference!
    gen2 = client.post(
        f'/api/free-studio/canvases/{cid}/nodes/nd_img2/generate',
        json={'confirmed': True, 'wait': True},
    )
    assert gen2.status_code == 200
    assert gen2.json()['turn']['mode'] == 'edit'
    assert len(gen2.json()['turn']['references']) == 1
    assert gen2.json()['turn']['references'][0]['usage'] == 'style'

    # History images endpoint + Image Library integration see all 3 outputs
    hist = client.get('/api/free-studio/history-images')
    assert hist.status_code == 200
    assert len(hist.json()) == 3
    assert len(svc.storage.list_library_assets_sync()) == 3

    # Export project ZIP & verify contents
    exp = client.get(f'/api/free-studio/canvases/{cid}/export.zip')
    assert exp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exp.content)) as zf:
        names = zf.namelist()
        assert 'manifest.json' in names
        assert 'project.json' in names
        assert any(n.startswith('assets/refs/') for n in names)
        assert any(n.startswith('assets/outputs/') for n in names)

    # Import project ZIP creates new isolated project + restores outputs
    imp = client.post(
        '/api/free-studio/canvases/import',
        files=[('file', ('project.zip', exp.content, 'application/zip'))],
    )
    assert imp.status_code == 200
    imp_body = imp.json()
    assert imp_body['id'] != cid
    assert imp_body['title'] == '新品手袋棚拍画布'
    assert len(imp_body['nodes']) == 5
    assert len(imp_body['edges']) == 4
    assert imp_body['session_id'] is not None

    # Reject zip-slip traversal
    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, 'w') as zf:
        zf.writestr('../evil.txt', 'nope')
        zf.writestr('project.json', json.dumps({'nodes': [], 'edges': []}))
    bad_imp = client.post(
        '/api/free-studio/canvases/import',
        files=[('file', ('evil.zip', bad_buf.getvalue(), 'application/zip'))],
    )
    assert bad_imp.status_code == 400
    assert bad_imp.json()['detail']['code'] == 'invalid_project_archive'


def test_assistant_ask_honest_availability_and_fake_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv('VISION_FAKE', raising=False)
    svc = FreeStudioService(tmp_path / 'fs_ask_real')
    app = FastAPI()
    app.include_router(free_studio_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', role='admin'
    )
    app.dependency_overrides[get_free_studio_service] = lambda: svc

    with TestClient(app) as client:
        caps = client.get('/api/free-studio/capabilities').json()
        assert caps['assistant_ready'] is False
        res = client.post(
            '/api/free-studio/assistant/ask',
            json={'mode': 'ask', 'message': '优化提示词'},
        )
        assert res.status_code == 400
        assert res.json()['detail']['code'] == 'assistant_unavailable'

    # In VISION_FAKE=1 offline mode, assistant returns offline draft without image billing
    monkeypatch.setenv('VISION_FAKE', '1')
    with TestClient(app) as client:
        ask_res = client.post(
            '/api/free-studio/assistant/ask',
            json={'mode': 'image', 'message': '极简陶瓷杯主图'},
        )
        assert ask_res.status_code == 200
        data = ask_res.json()
        assert data['fake'] is True
        assert data['draft']['prompt']
        assert 'VISION_FAKE' in data['draft']['prompt']
