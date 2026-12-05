"""Offline unit tests for full gateway health coverage, legacy slots, cooldown API, and model list fixes."""

from __future__ import annotations

import base64
import http.client
import io
import json
from pathlib import Path
import socket
import urllib.request

import aiohttp
from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient, MockTransport, Response
from PIL import Image
import pytest

from app import config, vision, vision_birdsun, vision_nano_banana
from app.auth import get_current_user
from app.buyershow import gateway as buyershow_gw
from app.main_3_4 import (
    auto_brief,
    gateway_health,
    gateway_models,
)
from app.main_3_4.ai_generator_prompts import AIGenerationError
from app.main_3_4.review import AIReviewVerdict as AV, VisionReviewInput
from app.main_3_4.state import AIOutcome
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.material_center import reviewer as material_reviewer
from app.models.user import User
from app.rest_secret_guard import SecretGuardMiddleware
from app.routers import vision as vision_router

pytestmark = pytest.mark.unit


def _png_bytes(width: int = 800, height: int = 800, color=(255, 255, 255)) -> bytes:
    img = Image.new('RGB', (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _jpeg_bytes(width: int = 800, height: int = 800, color=(255, 255, 255)) -> bytes:
    img = Image.new('RGB', (width, height), color)
    from PIL import ImageDraw  # noqa: PLC0415

    draw = ImageDraw.Draw(img)
    draw.rectangle((220, 220, 580, 580), fill=(190, 80, 90))
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=90)
    return buf.getvalue()


def _install_models_transport(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    transport = MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        gateway_models.httpx,
        'AsyncClient',
        lambda *a, **kw: real_async_client(
            *a,
            transport=transport,
            **{k: v for k, v in kw.items() if k != 'transport'},
        ),
    )


def _api_client(role: str = 'admin') -> AsyncClient:
    mini = FastAPI()
    mini.include_router(vision_router.router)
    mini.dependency_overrides[get_current_user] = lambda: User(
        id=f'u-{role}', username=role, role=role
    )
    return AsyncClient(
        transport=ASGITransport(app=SecretGuardMiddleware(mini)),
        base_url='http://test',
    )


@pytest.fixture(autouse=True)
def _offline_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def _deny(*_a, **_kw):
        raise AssertionError('Real network call attempted in offline test')

    monkeypatch.setattr(urllib.request, 'urlopen', _deny)
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', _deny)
    monkeypatch.setattr(http.client.HTTPConnection, 'request', _deny)
    monkeypatch.setattr(http.client.HTTPSConnection, 'request', _deny)
    monkeypatch.setattr(socket, 'create_connection', _deny)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', _deny)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', _deny)
    monkeypatch.setattr(aiohttp.ClientSession, '_request', _deny)

    user_dir = tmp_path / 'user_data'
    user_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, 'VIBE_SELLER_DIR', user_dir)
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', user_dir / 'vision.json')
    monkeypatch.setattr(gateway_health, 'COOLDOWN_PATH', None)
    for env in (
        'KIE_API_KEY',
        'MAGPIE_API_KEY',
        'MAGPIE_BASE_URL',
        'MAGPIE_REVIEW_MODEL',
        'BIRDSUN_KEYS',
        'BIRDSUN_BASE',
        'NANO_BANANA_KEY',
        'NANO_BANANA_BASE',
        'VISION_FAKE',
    ):
        monkeypatch.delenv(env, raising=False)
    gateway_models.clear_gateway_models_cache()
    gateway_health.reset_default_coordinator()
    yield user_dir
    gateway_models.clear_gateway_models_cache()
    gateway_health.reset_default_coordinator()


def _seed_two_key_provider(
    pid: str, base_url: str, key_low: str, key_high: str
) -> None:
    vision.save_vision_config(
        extra={
            'image_providers': [
                {
                    'id': pid,
                    'name': pid,
                    'base_url': base_url,
                    'api_key': f'{key_low}\n{key_high}',
                    'key_health': {
                        gateway_health.key_identity(key_low): {
                            'health_score': 1000
                        },
                        gateway_health.key_identity(key_high): {
                            'health_score': 5000
                        },
                    },
                }
            ]
        }
    )


async def test_vision_reviewer_uses_health_score_failover_and_24h_cooldown(
    tmp_path: Path,
):
    key_low = 'sk-rev-low-1111'
    key_high = 'sk-rev-high-2222'
    _seed_two_key_provider('revgw', 'https://rev.example', key_low, key_high)
    cand = tmp_path / 'cand.png'
    cand.write_bytes(_png_bytes(600, 800))

    seen: list[str] = []
    phase = {'quota_all': False}
    pass_body = json.dumps({
        'verdict': 'pass',
        'product': 'ceramic mug',
        'text_seen': ['300ml'],
        'reasons': [],
    })

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen.append(auth)
        if phase['quota_all'] or auth == f'Bearer {key_high}':
            return Response(429, json={'error': {'code': 'file_upload_throttled'}})
        return Response(
            200,
            json={
                'choices': [{'message': {'content': pass_body}}],
                'usage': {'prompt_tokens': 2500},
            },
        )

    async with AsyncClient(transport=MockTransport(handler)) as client:
        reviewer = MagpieVisionReviewer(
            model='revgw:auto/vision-x', client=client
        )
        vin = VisionReviewInput(
            item_id='w-1', title='Mug', candidate_image_path=str(cand)
        )
        out1 = await reviewer.inspect(vin)
        assert out1.verdict is AV.PASS
        assert seen == [f'Bearer {key_high}', f'Bearer {key_low}']
        coord = gateway_health.get_default_coordinator()
        assert coord.is_blocked(gateway_health.key_identity(key_high)) is True
        assert coord.snapshot_inflight() == {}

        # Next call skips cooled key_high and hits key_low directly.
        seen.clear()
        out2 = await reviewer.inspect(vin)
        assert out2.verdict is AV.PASS
        assert seen == [f'Bearer {key_low}']

        # Cool down key_low too -> subsequent call refuses with zero upstream calls.
        seen.clear()
        phase['quota_all'] = True
        out3 = await reviewer.inspect(vin)
        assert out3.verdict is AV.NEEDS_HUMAN
        assert seen == [f'Bearer {key_low}']

        seen.clear()
        out4 = await reviewer.inspect(vin)
        assert out4.verdict is AV.NEEDS_HUMAN
        assert out4.reasons == ('all_keys_in_cooldown',)
        assert seen == []


async def test_auto_brief_uses_health_score_failover_and_24h_cooldown(
    tmp_path: Path,
):
    key_low = 'sk-brief-low-1111'
    key_high = 'sk-brief-high-2222'
    _seed_two_key_provider('bgw', 'https://brief.example', key_low, key_high)
    ref = tmp_path / 'ref.jpg'
    ref.write_bytes(_jpeg_bytes())

    seen: list[str] = []
    phase = {'quota_all': False}

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen.append(auth)
        if phase['quota_all'] or auth == f'Bearer {key_high}':
            return Response(403, json={'error': {'message': '文件上传上限'}})
        return Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': 'Keep the product centered cleanly on studio backdrop.'
                        }
                    }
                ]
            },
        )

    async with AsyncClient(transport=MockTransport(handler)) as client:
        text = await auto_brief.write_auto_brief(
            ref, model='bgw:auto/vision-x', client=client
        )
        assert 'centered cleanly' in text
        assert seen == [f'Bearer {key_high}', f'Bearer {key_low}']
        # Backwards-compatible helper skips cooled key_high and picks key_low.
        _, picked, _ = auto_brief._resolve_brief_gateway('bgw:auto/vision-x')
        assert picked == key_low

        # Exhaust remaining key -> next call refuses with zero upstream requests.
        seen.clear()
        phase['quota_all'] = True
        with pytest.raises(AIGenerationError):
            await auto_brief.write_auto_brief(
                ref, model='bgw:auto/vision-x', client=client
            )
        assert seen == [f'Bearer {key_low}']

        seen.clear()
        with pytest.raises(AIGenerationError, match='cooldown'):
            await auto_brief.write_auto_brief(
                ref, model='bgw:auto/vision-x', client=client
            )
        assert seen == []
        _, none_key, _ = auto_brief._resolve_brief_gateway('bgw:auto/vision-x')
        assert none_key is None


async def test_material_reviewer_uses_health_score_failover_and_24h_cooldown(
    tmp_path: Path,
):
    key_low = 'sk-mat-low-1111'
    key_high = 'sk-mat-high-2222'
    _seed_two_key_provider('mgw', 'https://mat.example', key_low, key_high)
    cand = tmp_path / 'white.jpg'
    cand.write_bytes(_jpeg_bytes(800, 800))

    seen: list[str] = []
    phase = {'quota_all': False}
    pass_json = json.dumps({
        'verdict': 'pass',
        'reasons': [],
        'checks': {'same_product': True, 'pure_white_bg': True},
        'compliance_issues': [],
        'observed_subject': 'ceramic box',
    })

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen.append(auth)
        if phase['quota_all'] or auth == f'Bearer {key_high}':
            return Response(429, json={'error': {'code': 'file_upload_throttled'}})
        return Response(
            200,
            json={
                'choices': [{'message': {'content': pass_json}}],
                'usage': {'prompt_tokens': 2600},
            },
        )

    async with AsyncClient(transport=MockTransport(handler)) as client:
        res1 = await material_reviewer.review_material_candidate(
            item_id='1001',
            title='Sample Box',
            material_type='white_bg',
            candidate_path=cand,
            reference_images=(),
            model='mgw:auto/vision-x',
            client=client,
        )
        assert res1.verdict is AIOutcome.PASS
        assert seen == [f'Bearer {key_high}', f'Bearer {key_low}']

        seen.clear()
        phase['quota_all'] = True
        res2 = await material_reviewer.review_material_candidate(
            item_id='1001',
            title='Sample Box',
            material_type='white_bg',
            candidate_path=cand,
            reference_images=(),
            model='mgw:auto/vision-x',
            client=client,
        )
        assert res2.verdict is AIOutcome.NEEDS_HUMAN
        assert seen == [f'Bearer {key_low}']

        seen.clear()
        res3 = await material_reviewer.review_material_candidate(
            item_id='1001',
            title='Sample Box',
            material_type='white_bg',
            candidate_path=cand,
            reference_images=(),
            model='mgw:auto/vision-x',
            client=client,
        )
        assert res3.verdict is AIOutcome.NEEDS_HUMAN
        assert res3.reasons == ('all_keys_in_cooldown',)
        assert seen == []


async def test_buyershow_vision_uses_health_score_cooldown_and_slashless_gen_routes_to_magpie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    key_low = 'sk-bs-low-1111'
    key_high = 'sk-bs-high-2222'
    vision.save_vision_config(
        magpie_base_url='https://primary.example',
        magpie_api_key=f'{key_low}\n{key_high}',
        extra={
            'gateway_health': {
                'magpie': {
                    gateway_health.key_identity(key_low): {'health_score': 1000},
                    gateway_health.key_identity(key_high): {'health_score': 5000},
                }
            }
        },
    )
    img_path = tmp_path / 'buyer.png'
    img_path.write_bytes(_png_bytes(400, 400))

    # Item 4.3: default_provider unset ('kie'), yet slashless primary model routes to 'magpie'.
    assert vision.get_default_provider() == 'kie'
    chosen, resolved_model, provider = buyershow_gw.check_generation_credentials(
        'gpt-image-1'
    )
    assert (chosen, resolved_model, provider) == ('gpt-image-1', 'gpt-image-1', 'magpie')

    # Also verify vision.resolve_provider recognizes discovered slashless models.
    def models_handler(request: httpx.Request) -> Response:
        if request.url.path == '/v1/models':
            return Response(
                200,
                json={'data': [{'id': 'gpt-image-1', 'type': 'image'}, {'id': 'gpt-4o'}]},
            )
        return Response(404)

    _install_models_transport(monkeypatch, models_handler)
    await gateway_models.refresh_gateway_catalog(force=True)
    assert vision.resolve_provider(None, 'gpt-image-1') == 'magpie'
    assert vision.resolve_provider(None, 'unknown-no-slash') == 'kie'

    # Item 1: Buyer Show reverse_analyze_image respects health score, rotates & persists cooldown.
    seen: list[str] = []
    phase = {'quota_all': False}

    def chat_handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen.append(auth)
        if phase['quota_all'] or auth == f'Bearer {key_high}':
            return Response(429, json={'error': {'code': 'file_upload_throttled'}})
        return Response(
            200,
            json={
                'choices': [
                    {
                        'message': {
                            'content': '- 主色调：米白色\n- 中文场景提示词：居家桌面实拍'
                        }
                    }
                ]
            },
        )

    async with AsyncClient(transport=MockTransport(chat_handler)) as client:
        rev = await buyershow_gw.reverse_analyze_image(
            img_path, review_model='gpt-4o', client=client
        )
        assert rev['main_color'] == '米白色'
        assert seen == [f'Bearer {key_high}', f'Bearer {key_low}']

        seen.clear()
        phase['quota_all'] = True
        with pytest.raises(buyershow_gw.BuyerShowError):
            await buyershow_gw.reverse_analyze_image(
                img_path, review_model='gpt-4o', client=client
            )
        assert seen == [f'Bearer {key_low}']

        seen.clear()
        with pytest.raises(buyershow_gw.BuyerShowError) as cooled_err:
            await buyershow_gw.reverse_analyze_image(
                img_path, review_model='gpt-4o', client=client
            )
        assert cooled_err.value.code == 'all_keys_in_cooldown'
        assert seen == []

    readiness = buyershow_gw.gateway_readiness()
    assert readiness['vision_ready'] is False
    assert readiness['generation_ready'] is False


async def test_legacy_birdsun_and_nano_slots_use_health_score_and_24h_cooldown(
    tmp_path: Path,
):
    b_low, b_high = 'sk-bird-low-1111', 'sk-bird-high-2222'
    n_low, n_high = 'sk-nano-low-3333', 'sk-nano-high-4444'
    vision.save_vision_config(
        extra={
            'birdsun_base': 'https://birdsun.example/v1',
            'birdsun_keys': [b_low, b_high],
            'nano_banana_base': 'https://nano.example',
            'nano_banana_key': f'{n_low}\n{n_high}',
            'gateway_health': {
                'birdsun': {
                    gateway_health.key_identity(b_low): {'health_score': 500},
                    gateway_health.key_identity(b_high): {'health_score': 4000},
                },
                'nano': {
                    gateway_health.key_identity(n_low): {'health_score': 500},
                    gateway_health.key_identity(n_high): {'health_score': 4000},
                },
            },
        }
    )
    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')

    # Birdsun: picks b_high first -> upload quota cools b_high -> fails over to b_low.
    bird_seen: list[str] = []

    def bird_handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        bird_seen.append(auth)
        if auth == f'Bearer {b_high}':
            return Response(429, json={'error': {'code': 'file_upload_throttled'}})
        return Response(200, json={'data': [{'b64_json': b64}]})

    async with AsyncClient(transport=MockTransport(bird_handler)) as client:
        out = await vision.generate_image(
            prompt='studio shot',
            model='gpt-image-2.5-sunburst',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='birdsun',
            client=client,
        )
        assert len(out) > 0
        assert bird_seen == [f'Bearer {b_high}', f'Bearer {b_low}']
        bird_seen.clear()
        out2 = await vision.generate_image(
            prompt='studio shot 2',
            model='gpt-image-2.5-sunburst',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='birdsun',
            client=client,
        )
        assert len(out2) > 0
        assert bird_seen == [f'Bearer {b_low}']

    # Nano Banana: picks n_high first -> upload quota cools n_high -> fails over to n_low.
    nano_seen: list[str] = []

    def nano_handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        nano_seen.append(auth)
        if auth == f'Bearer {n_high}':
            return Response(403, json={'error': {'message': '文件上传上限'}})
        part = {'inlineData': {'mimeType': 'image/png', 'data': b64}}
        return Response(200, json={'candidates': [{'content': {'parts': [part]}}]})

    async with AsyncClient(transport=MockTransport(nano_handler)) as client:
        out_n = await vision.generate_image(
            prompt='studio shot',
            model='gemini-nano-banana-2.1',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='nano',
            client=client,
        )
        assert len(out_n) > 0
        assert nano_seen == [f'Bearer {n_high}', f'Bearer {n_low}']

        # Cool down n_low too -> next call refuses with ZERO upstream requests.
        coord = gateway_health.get_default_coordinator()
        coord.note_error(
            gateway_health.key_identity(n_low),
            gateway_health.UpstreamError(message='file_upload_throttled'),
        )
        nano_seen.clear()
        with pytest.raises(RuntimeError, match='cooldown'):
            await vision_nano_banana.generate_nano_banana(
                api_key=f'{n_low}\n{n_high}',
                base_url='https://nano.example',
                masked_key='',
                prompt='must refuse',
                model='gemini-nano-banana-2.1',
                aspect_ratio='3:4',
                client=client,
            )
        assert nano_seen == []
        assert coord.snapshot_inflight() == {}

    # Birdsun all-cooled refuses with ZERO upstream requests.
    coord = gateway_health.get_default_coordinator()
    coord.note_error(
        gateway_health.key_identity(b_low),
        gateway_health.UpstreamError(message='file_upload_throttled'),
    )
    bird_seen.clear()
    async with AsyncClient(transport=MockTransport(bird_handler)) as client:
        with pytest.raises(RuntimeError, match='cooldown'):
            await vision_birdsun.generate_birdsun(
                api_keys=[b_low, b_high],
                base_url='https://birdsun.example/v1',
                masked_key='',
                prompt='must refuse',
                model='gpt-image-2.5-sunburst',
                aspect_ratio='3:4',
                client=client,
            )
    assert bird_seen == []


async def test_gateway_health_api_lists_fingerprints_and_clears_24h_cooldown():
    secret_a = 'sk-secret-alpha-7777'
    secret_b = 'sk-secret-beta-8888'
    fp_a = gateway_health.key_identity(secret_a)
    fp_b = gateway_health.key_identity(secret_b)
    _seed_two_key_provider('pool', 'https://pool.example', secret_a, secret_b)

    coord = gateway_health.get_default_coordinator()
    noted, ppath = coord.note_error(
        fp_b, gateway_health.UpstreamError(message='file_upload_throttled')
    )
    assert noted is True and ppath is not None
    coord.persist_cooldowns(ppath)

    async with _api_client('member') as member_c:
        health_res = await member_c.get('/api/vision/gateways/health')
        assert health_res.status_code == 200
        assert secret_a not in health_res.text and secret_b not in health_res.text
        gw = next(g for g in health_res.json()['gateways'] if g['id'] == 'pool')
        assert gw['key_count'] == 2
        assert gw['cooled_count'] == 1
        by_fp = {k['identity']: k for k in gw['keys']}
        assert by_fp[fp_a]['health_score'] == 1000
        assert by_fp[fp_a]['cooldown_blocked'] is False
        assert by_fp[fp_b]['health_score'] == 5000
        assert by_fp[fp_b]['cooldown_blocked'] is True
        assert by_fp[fp_b]['cooldown_until'] is not None

        denied = await member_c.post(
            '/api/vision/gateways/cooldown/clear', json={'identity': fp_b}
        )
        assert denied.status_code == 403

    async with _api_client('admin') as admin_c:
        bad = await admin_c.post(
            '/api/vision/gateways/cooldown/clear', json={'identity': secret_b}
        )
        assert bad.status_code == 400

        cleared = await admin_c.post(
            '/api/vision/gateways/cooldown/clear', json={'identity': fp_b}
        )
        assert cleared.status_code == 200
        body = cleared.json()
        assert body['ok'] is True and body['cleared'] is True
        assert secret_a not in cleared.text and secret_b not in cleared.text
        gw_after = next(g for g in body['gateways'] if g['id'] == 'pool')
        assert gw_after['cooled_count'] == 0

    # Reload coordinator from disk to verify persistence was cleared too.
    gateway_health.reset_default_coordinator()
    assert gateway_health.get_default_coordinator().is_blocked(fp_b) is False


async def test_model_list_four_conflict_fixes_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
):
    vision.save_vision_config(
        magpie_base_url='https://magpie.example',
        magpie_api_key='sk-magpie-1111',
    )

    def handler(request: httpx.Request) -> Response:
        if request.url.host == 'magpie.example' and request.url.path == '/v1/models':
            return Response(
                200,
                json={
                    'data': [
                        {'id': 'gpt-image-1', 'type': 'image'},
                        {'id': 'auto/gpt-image-old', 'type': 'image'},
                        {'id': 'gpt-4o'},
                        {'id': 'auto/vision-old'},
                    ]
                },
            )
        if request.url.host == 'nr.example':
            if request.url.path == '/v1/models':
                return Response(200, json={'data': [{'id': 'openai/gpt-5'}]})
            if request.url.path == '/v1/models/image':
                return Response(
                    200, json={'data': [{'id': 'google/nano-banana-2'}]}
                )
        return Response(404)

    _install_models_transport(monkeypatch, handler)

    async with _api_client('admin') as client:
        # 4.2: Even with empty cache (after PUT /api/vision/config), PUT workbench-models
        # refreshes catalog first and accepts slashless discovered models (gpt-image-1, gpt-4o).
        assert gateway_models.cached_gateway_catalog() is None
        put_slashless = await client.put(
            '/api/vision/workbench-models',
            json={
                'generation_models': ['gpt-image-1'],
                'review_models': ['gpt-4o'],
            },
        )
        assert put_slashless.status_code == 200, put_slashless.text
        assert put_slashless.json()['generation_models'] == ['gpt-image-1']
        assert put_slashless.json()['review_models'] == ['gpt-4o']

        # 4.1: Now add a brand-new gateway (9Router). Its discovered models must merge
        # automatically without being shadowed by the saved custom list, while explicitly
        # removed models (auto/gpt-image-old, auto/vision-old) stay hidden!
        add_gw = await client.put(
            '/api/vision/config',
            json={
                'image_providers': [
                    {
                        'id': 'ninerouter',
                        'name': '9Router',
                        'base_url': 'https://nr.example',
                        'api_key': 'sk-nr-2222',
                    }
                ]
            },
        )
        assert add_gw.status_code == 200
        wb = await client.get('/api/vision/workbench-models')
        assert wb.status_code == 200
        wb_body = wb.json()
        assert wb_body['generation_models'] == [
            'gpt-image-1',
            'ninerouter:google/nano-banana-2',
        ]
        assert 'auto/gpt-image-old' not in wb_body['generation_models']
        assert wb_body['review_models'] == [
            'gpt-4o',
            'ninerouter:openai/gpt-5',
        ]
        assert 'auto/vision-old' not in wb_body['review_models']

        # User can manually add a slashless 9Router reasoning model not listed in /v1/models
        # and it stays visible without being silently dropped by is_online_model!
        manual_put = await client.put(
            '/api/vision/workbench-models',
            json={
                'review_models': [
                    'gpt-4o',
                    'ninerouter:openai/gpt-5',
                    'ninerouter:claude-sonnet-4-6',
                ]
            },
        )
        assert manual_put.status_code == 200, manual_put.text
        assert 'ninerouter:claude-sonnet-4-6' in manual_put.json()['review_models']

        # 4.4: Unconfigured legacy birdsun/nano models do not bypass online verification
        # when unified gateways are online.
        catalog = gateway_models.cached_gateway_catalog()
        assert catalog is not None and catalog.online_gateways
        assert gateway_models.is_online_model('birdsun:gpt-image-2.5-sunburst', catalog) is False
        assert gateway_models.is_online_model('nano:gemini-nano-banana-2.1', catalog) is False


async def test_unified_gemini_delegation_does_not_double_count_inflight(
    tmp_path: Path,
):
    key = 'sk-single-inflight-1111'
    fp = gateway_health.key_identity(key)
    vision.save_vision_config(
        extra={
            'image_providers': [
                {
                    'id': 'g-gw',
                    'name': 'G GW',
                    'base_url': 'https://ggw.example',
                    'api_key': key,
                }
            ]
        }
    )
    coord = gateway_health.get_default_coordinator()
    observed_inflight: list[int] = []
    png = _png_bytes(768, 1024)
    b64 = base64.b64encode(png).decode('ascii')

    def handler(_request: httpx.Request) -> Response:
        observed_inflight.append(coord.inflight_count(fp))
        part = {'inlineData': {'mimeType': 'image/png', 'data': b64}}
        return Response(200, json={'candidates': [{'content': {'parts': [part]}}]})

    async with AsyncClient(transport=MockTransport(handler)) as client:
        out = await vision.generate_image(
            prompt='demo',
            model='g-gw:gemini-nano-banana-2.1',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='magpie',
            client=client,
        )
    assert len(out) > 0
    assert observed_inflight == [1]
    assert coord.snapshot_inflight() == {}
