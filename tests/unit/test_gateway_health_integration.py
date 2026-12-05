"""Offline integration tests for gateway_health in unified gateway dispatch & discovery."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import http.client
import io
import json
import logging
from pathlib import Path
import socket
import urllib.request

import aiohttp
from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient, MockTransport, Response
from PIL import Image
import pytest

from app import config, vision, vision_gateways, vision_magpie
from app.auth import get_current_user
from app.main_3_4 import gateway_health, gateway_models, model_registry
from app.models.user import User
from app.rest_secret_guard import SecretGuardMiddleware
from app.routers import vision as vision_router

pytestmark = pytest.mark.unit


def _png_bytes(width: int = 768, height: int = 1024) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), (235, 240, 245)).save(buf, format='PNG')
    return buf.getvalue()


def _gemini_ok_response(b64_png: str) -> Response:
    part = {'inlineData': {'mimeType': 'image/png', 'data': b64_png}}
    return Response(200, json={'candidates': [{'content': {'parts': [part]}}]})


def _magpie_ok_response(b64_png: str) -> Response:
    return Response(200, json={'data': [{'b64_json': b64_png}]})


async def _gen(
    task_dir: Path,
    model: str,
    prompt: str = 'demo',
    client: AsyncClient | None = None,
) -> bytes:
    return await vision.generate_image(
        prompt=prompt,
        model=model,
        reference_images=[],
        task_dir=task_dir,
        aspect_ratio='3:4',
        provider='magpie',
        client=client,
    )


def _install_gateway_transport(
    monkeypatch: pytest.MonkeyPatch, handler
) -> MockTransport:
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
    return transport


def _save_provider(
    pid: str,
    base_url: str,
    keys: list[str],
    *,
    key_health: dict | None = None,
    extra: dict | None = None,
) -> None:
    provider: dict = {
        'id': pid,
        'name': pid,
        'base_url': base_url,
        'api_key': '\n'.join(keys),
    }
    if key_health is not None:
        provider['key_health'] = key_health
    payload: dict = {'image_providers': [provider]}
    if extra:
        payload.update(extra)
    vision.save_vision_config(extra=payload)


@pytest.fixture(autouse=True)
def _isolated_offline_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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

    user_dir = tmp_path / 'user_data'
    user_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, 'VIBE_SELLER_DIR', user_dir)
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
    ):
        monkeypatch.delenv(env, raising=False)
    gateway_models.clear_gateway_models_cache()
    gateway_health.reset_default_coordinator()
    yield user_dir
    gateway_models.clear_gateway_models_cache()
    gateway_health.reset_default_coordinator()


async def test_legacy_order_and_defaults_preserved_without_health_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Reverse alphabetical order intentionally: without health config, exact order stays.
    key_first = 'sk-fake-zeta-first-1111'
    key_second = 'sk-fake-alpha-second-2222'
    _save_provider('pool-gw', 'https://pool.example', [key_first, key_second])

    assert vision.get_default_provider() == 'kie'
    assert model_registry.default_generation()
    assert model_registry.default_review()

    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen_auth.append(auth)
        if request.url.path == '/v1/models':
            return Response(200, json={'data': [{'id': 'auto/gpt-image-demo', 'type': 'image'}]})
        if auth == f'Bearer {key_first}':
            return Response(429, json={'error': {'message': 'rate limited'}})
        return _magpie_ok_response(b64)

    transport = _install_gateway_transport(monkeypatch, handler)

    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert 'pool-gw:auto/gpt-image-demo' in catalog.generation_models
    assert seen_auth == [f'Bearer {key_first}']

    seen_auth.clear()
    async with AsyncClient(transport=transport) as client:
        out = await _gen(tmp_path, 'pool-gw:auto/demo-image', 'product studio', client)
        assert len(out) > 0
        # Normal 429 did not reorder or cool down key_first; next call tries key_first again.
        out2 = await _gen(tmp_path, 'pool-gw:auto/demo-image', 'product studio 2', client)
        assert len(out2) > 0

    assert seen_auth == [
        f'Bearer {key_first}',
        f'Bearer {key_second}',
        f'Bearer {key_first}',
        f'Bearer {key_second}',
    ]


async def test_health_score_descending_ordering_in_generation_and_models_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    key_weak = 'sk-fake-weak-0001'
    key_mid = 'sk-fake-mid-0002'
    key_best = 'sk-fake-best-0003'

    vision.save_vision_config(
        extra={
            'image_providers': [
                {
                    'id': 'health-gw',
                    'name': 'Health GW',
                    'base_url': 'https://health.example',
                    'api_key': f'{key_weak}\n{key_mid}\n{key_best}',
                    'key_health': {
                        gateway_health.key_identity(key_weak): {
                            'upload_count_today': 9,
                            'access_token_status': 'expiring',
                            'last_remote_check_result': 'error',
                        },
                        gateway_health.key_identity(key_mid): {
                            'upload_count_today': 3,
                            'access_token_status': 'valid',
                        },
                        gateway_health.key_identity(key_best): {
                            'upload_count_today': 0,
                            'access_token_status': 'valid',
                            'last_remote_check_result': 'ok',
                            'status_category': 'normal',
                            'quota': 20,
                            'success': 10,
                            'fail': 0,
                        },
                    },
                }
            ]
        }
    )

    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    probe_auths: list[str] = []
    gen_auths: list[str] = []

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        if request.url.path == '/v1/models':
            probe_auths.append(auth)
            return Response(200, json={'data': [{'id': 'gemini-nano-banana-2.1'}]})
        gen_auths.append(auth)
        # Force failover down the sorted order: best -> mid -> weak succeeds.
        if auth != f'Bearer {key_weak}':
            return Response(429, json={'error': {'message': 'rate limited'}})
        return _gemini_ok_response(b64)

    transport = _install_gateway_transport(monkeypatch, handler)

    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert 'health-gw:gemini-nano-banana-2.1' in catalog.generation_models
    assert probe_auths == [f'Bearer {key_best}']

    async with AsyncClient(transport=transport) as client:
        out = await _gen(tmp_path, 'health-gw:gemini-nano-banana-2.1', 'clean bottle', client)
    assert len(out) > 0
    assert gen_auths == [
        f'Bearer {key_best}',
        f'Bearer {key_mid}',
        f'Bearer {key_weak}',
    ]


async def test_inflight_penalty_spreads_concurrent_requests_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    key_a = 'sk-fake-inflight-a-1111'
    key_b = 'sk-fake-inflight-b-2222'
    # Difference is 50 (< 150 per inflight penalty), so 1 inflight flips priority to B.
    vision.save_vision_config(
        extra={
            'gateway_health': {
                'conc-gw': {
                    gateway_health.key_identity(key_a): {'health_score': 5000},
                    gateway_health.key_identity(key_b): {'health_score': 4950},
                }
            },
            'image_providers': [
                {
                    'id': 'conc-gw',
                    'name': 'Concurrent GW',
                    'base_url': 'https://conc.example',
                    'api_key': f'{key_a}\n{key_b}',
                }
            ],
        }
    )

    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    seen_order: list[str] = []
    coord = gateway_health.get_default_coordinator()
    mid_inflight_snapshot: dict[str, int] = {}

    async def _fake_magpie(**kwargs) -> bytes:
        active_key = kwargs['api_key']
        seen_order.append(active_key)
        if active_key == key_a and not first_entered.is_set():
            first_entered.set()
            await release_first.wait()
        else:
            mid_inflight_snapshot.update(coord.snapshot_inflight())
        return base64.b64decode(b64)

    monkeypatch.setattr(vision_magpie, 'generate_magpie', _fake_magpie)

    t1 = asyncio.create_task(_gen(tmp_path, 'conc-gw:auto/image-1', 'shot 1'))
    await first_entered.wait()
    fp_a = gateway_health.key_identity(key_a)
    fp_b = gateway_health.key_identity(key_b)
    assert coord.inflight_count(fp_a) == 1
    assert coord.inflight_count(fp_b) == 0

    t2 = asyncio.create_task(_gen(tmp_path, 'conc-gw:auto/image-1', 'shot 2'))
    out2 = await t2
    assert len(out2) > 0
    assert seen_order == [key_a, key_b]
    assert mid_inflight_snapshot == {fp_a: 1, fp_b: 1}

    release_first.set()
    out1 = await t1
    assert len(out1) > 0
    assert coord.snapshot_inflight() == {}

    # Also verify inflight returns to 0 on error and task cancellation.
    async def _failing_or_blocking(**kwargs) -> bytes:
        if kwargs['api_key'] == key_a:
            first_entered.set()
            await asyncio.sleep(10)
        raise RuntimeError('magpie generation failed (HTTP 400): bad prompt')

    first_entered.clear()
    monkeypatch.setattr(vision_magpie, 'generate_magpie', _failing_or_blocking)
    cancellable = asyncio.create_task(_gen(tmp_path, 'conc-gw:auto/image-1', 'cancel me'))
    await first_entered.wait()
    assert coord.inflight_count(fp_a) == 1
    cancellable.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancellable
    assert coord.snapshot_inflight() == {}

    with pytest.raises(RuntimeError, match='HTTP 400'):
        await _gen(tmp_path, 'conc-gw:auto/image-1', 'bad')
    assert coord.snapshot_inflight() == {}


@pytest.mark.parametrize(
    ('status_code', 'body_payload'),
    [
        (
            429,
            {
                'error': {
                    'code': 'file_upload_throttled',
                    'message': 'upload throttled',
                }
            },
        ),
        (403, {'error': {'message': '已达到文件上传上限'}}),
    ],
)
async def test_upload_quota_error_triggers_24h_cooldown_and_skips_key(
    tmp_path: Path, status_code: int, body_payload: dict
):
    key_quota = 'sk-fake-quota-hit-1111'
    key_backup = 'sk-fake-backup-ok-2222'
    _save_provider('quota-gw', 'https://quota.example', [key_quota, key_backup])

    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    seen_auths: list[str] = []
    phase = {'fail_backup': False}

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen_auths.append(auth)
        if auth == f'Bearer {key_quota}':
            return Response(status_code, json=body_payload)
        if phase['fail_backup']:
            return Response(429, json={'error': {'message': 'rate limited'}})
        return _magpie_ok_response(b64)

    async with AsyncClient(transport=MockTransport(handler)) as client:
        out = await _gen(tmp_path, 'quota-gw:auto/demo', 'studio mug', client)
        assert len(out) > 0
        assert seen_auths == [f'Bearer {key_quota}', f'Bearer {key_backup}']

        coord = gateway_health.get_default_coordinator()
        assert coord.is_blocked(gateway_health.key_identity(key_quota)) is True
        assert coord.is_blocked(gateway_health.key_identity(key_backup)) is False

        seen_auths.clear()
        out2 = await _gen(tmp_path, 'quota-gw:auto/demo', 'studio mug 2', client)
        assert len(out2) > 0
        assert seen_auths == [f'Bearer {key_backup}']

        # Even if backup fails 429, the 24h-cooled key_quota is skipped, not retried.
        seen_auths.clear()
        phase['fail_backup'] = True
        with pytest.raises(RuntimeError, match='HTTP 429'):
            await _gen(tmp_path, 'quota-gw:auto/demo', 'studio mug 3', client)
        assert seen_auths == [f'Bearer {key_backup}']


@pytest.mark.parametrize(
    ('status_code', 'error_msg'),
    [
        (401, 'invalid api key'),
        (402, 'insufficient balance'),
        (429, 'rate limited'),
        (429, 'Too Many Requests'),
    ],
)
async def test_normal_401_402_429_failover_without_24h_cooldown(
    tmp_path: Path, status_code: int, error_msg: str
):
    key_1 = 'sk-fake-normal-err-1111'
    key_2 = 'sk-fake-normal-ok-2222'
    _save_provider('failover-gw', 'https://failover.example', [key_1, key_2])

    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    seen_auths: list[str] = []

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen_auths.append(auth)
        if auth == f'Bearer {key_1}':
            return Response(status_code, json={'error': {'message': error_msg}})
        return _magpie_ok_response(b64)

    async with AsyncClient(transport=MockTransport(handler)) as client:
        await _gen(tmp_path, 'failover-gw:auto/demo', 'first call', client)
        coord = gateway_health.get_default_coordinator()
        assert coord.is_blocked(gateway_health.key_identity(key_1)) is False
        assert coord.snapshot_cooldowns() == {}
        assert not gateway_health.default_cooldown_path().exists()

        await _gen(tmp_path, 'failover-gw:auto/demo', 'second call', client)

    assert seen_auths == [
        f'Bearer {key_1}',
        f'Bearer {key_2}',
        f'Bearer {key_1}',
        f'Bearer {key_2}',
    ]


async def test_cooldown_persisted_in_user_data_dir_and_survives_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolated_offline_env: Path
):
    user_dir = _isolated_offline_env
    key_bad = 'sk-fake-restart-bad-8888'
    key_good = 'sk-fake-restart-good-9999'
    _save_provider('persist-gw', 'https://persist.example', [key_bad, key_good])

    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    seen_auths: list[str] = []

    def handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        seen_auths.append(auth)
        if request.url.path == '/v1/models':
            return Response(200, json={'data': [{'id': 'auto/gpt-image-demo', 'type': 'image'}]})
        if auth == f'Bearer {key_bad}':
            return Response(429, text='file_upload_throttled: 文件上传上限')
        return _magpie_ok_response(b64)

    transport = _install_gateway_transport(monkeypatch, handler)

    async with AsyncClient(transport=transport) as client:
        out = await _gen(tmp_path, 'persist-gw:auto/demo', 'before restart', client)
    assert len(out) > 0
    assert seen_auths == [f'Bearer {key_bad}', f'Bearer {key_good}']

    cooldown_file = gateway_health.default_cooldown_path()
    assert cooldown_file.is_file()
    assert cooldown_file.is_relative_to(user_dir)
    assert not cooldown_file.is_relative_to(config.BASE_DIR)

    # Simulate server restart by clearing all in-memory coordinator & catalog state.
    gateway_health.reset_default_coordinator()
    gateway_models.clear_gateway_models_cache()

    seen_auths.clear()
    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert 'persist-gw:auto/gpt-image-demo' in catalog.generation_models
    assert seen_auths == [f'Bearer {key_good}']

    seen_auths.clear()
    async with AsyncClient(transport=transport) as client:
        out2 = await _gen(tmp_path, 'persist-gw:auto/demo', 'after restart', client)
    assert len(out2) > 0
    assert seen_auths == [f'Bearer {key_good}']

    # Verify cooldown expires cleanly after 24h on a new coordinator with future clock.
    future = datetime.now(UTC) + timedelta(hours=24, minutes=1)
    expired_coord = gateway_health.GatewayKeyCoordinator(
        cooldown_path=cooldown_file, clock=lambda: future
    )
    assert expired_coord.is_blocked(gateway_health.key_identity(key_bad)) is False
    assert expired_coord.snapshot_cooldowns() == {}


async def test_identity_is_irreversible_short_fingerprint_with_no_raw_key_stored_or_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    raw_secret_a = 'sk-fake-very-sensitive-alpha-7391'
    raw_secret_b = 'sk-fake-very-sensitive-beta-8402'

    fp_a = gateway_health.key_identity(raw_secret_a)
    fp_b = gateway_health.key_identity(raw_secret_b)
    assert fp_a.startswith('key:') and len(fp_a) == 20 and fp_a != fp_b
    assert gateway_health.key_identity(f'  {raw_secret_a}  ') == fp_a
    assert gateway_health.key_identity('') == ''
    assert gateway_health.key_identity(None) == ''
    for fragment in ('sk-fake', 'sensitive', 'alpha', '7391', '8402'):
        assert fragment not in fp_a and fragment not in fp_b

    # Coordinator and config parsers strictly reject raw keys as health/cooldown identities.
    coord = gateway_health.get_default_coordinator()
    with pytest.raises(ValueError, match='fingerprint'):
        coord.is_blocked(raw_secret_a)
    with pytest.raises(ValueError, match='fingerprint'):
        coord.inflight_count(raw_secret_a)
    with pytest.raises(ValueError, match='fingerprint'):
        coord.acquire_key(
            [raw_secret_a],
            health_by_key={raw_secret_a: gateway_health.Health(identity=raw_secret_a)},
        )

    mini = FastAPI()
    mini.include_router(vision_router.router)
    mini.dependency_overrides[get_current_user] = lambda: User(
        id='u-admin', username='admin', role='admin'
    )
    async with AsyncClient(
        transport=ASGITransport(app=SecretGuardMiddleware(mini)),
        base_url='http://test',
    ) as api_client:
        rejected = await api_client.put(
            '/api/vision/config',
            json={
                'image_providers': [
                    {
                        'id': 'sec-gw',
                        'base_url': 'https://sec.example',
                        'api_key': raw_secret_a,
                        'key_health': {raw_secret_a: {'upload_count_today': 1}},
                    }
                ]
            },
        )
        assert rejected.status_code == 400
        assert not vision.VISION_CONFIG_PATH.exists()

        resp = await api_client.put(
            '/api/vision/config',
            json={
                'image_providers': [
                    {
                        'id': 'sec-gw',
                        'name': 'Sec GW',
                        'base_url': 'https://sec.example',
                        'api_key': f'{raw_secret_a}\n{raw_secret_b}',
                        'key_health': {
                            fp_a: {'upload_count_today': 8, 'access_token_status': 'valid'},
                            fp_b: {'upload_count_today': 0, 'access_token_status': 'valid'},
                        },
                    }
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        assert raw_secret_a not in resp.text and raw_secret_b not in resp.text
        assert resp.json()['image_providers'][0]['key_health_count'] == 2

    saved_cfg = json.loads(vision.VISION_CONFIG_PATH.read_text(encoding='utf-8'))
    stored_health = saved_cfg['image_providers'][0]['key_health']
    assert set(stored_health.keys()) == {fp_a, fp_b}
    assert raw_secret_a not in json.dumps(stored_health)
    assert raw_secret_b not in json.dumps(stored_health)

    resolved = vision_gateways.resolve_gateway_key_health(
        saved_cfg, base_url='https://sec.example', keys=[raw_secret_a, raw_secret_b]
    )
    assert set(resolved.keys()) == {fp_a, fp_b}
    assert resolved[fp_a].identity == fp_a and resolved[fp_b].identity == fp_b

    # Trigger 24h cooldown on raw_secret_b and verify neither disk nor logs hold raw keys.
    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')

    def handler(request: httpx.Request) -> Response:
        if request.headers.get('Authorization') == f'Bearer {raw_secret_b}':
            return Response(429, json={'error': {'code': 'file_upload_throttled'}})
        return _magpie_ok_response(b64)

    caplog.set_level(logging.INFO)
    async with AsyncClient(transport=MockTransport(handler)) as client:
        out = await _gen(tmp_path, 'sec-gw:auto/demo', 'fingerprint check', client)
    assert len(out) > 0

    cooldown_text = gateway_health.default_cooldown_path().read_text(encoding='utf-8')
    assert fp_b in cooldown_text
    for leak in (raw_secret_a, raw_secret_b, '7391', '8402'):
        assert leak not in cooldown_text
    assert fp_b in caplog.text
    assert raw_secret_a not in caplog.text and raw_secret_b not in caplog.text


async def test_models_probe_failover_and_field_based_inflight_burst(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    key_1 = 'sk-fake-probe-one-1111'
    key_2 = 'sk-fake-probe-two-2222'
    # Field-based health: quota=5 (+100) vs quota=0 (+0); 1 inflight (-150) flips preference.
    _save_provider(
        'burst-gw',
        'https://burst.example',
        [key_1, key_2],
        key_health={
            gateway_health.key_identity(key_1): {'quota': 5},
            gateway_health.key_identity(key_2): {'quota': 0},
        },
    )

    probe_auths: list[str] = []

    def probe_handler(request: httpx.Request) -> Response:
        auth = request.headers.get('Authorization', '')
        probe_auths.append(auth)
        if auth == f'Bearer {key_1}':
            return Response(429, json={'error': {'message': 'rate limited'}})
        return Response(200, json={'data': [{'id': 'auto/gpt-image-burst', 'type': 'image'}]})

    _install_gateway_transport(monkeypatch, probe_handler)

    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert 'burst-gw:auto/gpt-image-burst' in catalog.generation_models
    assert probe_auths == [f'Bearer {key_1}', f'Bearer {key_2}']
    coord = gateway_health.get_default_coordinator()
    assert coord.is_blocked(gateway_health.key_identity(key_1)) is False
    assert coord.snapshot_inflight() == {}

    # Concurrent burst of 12 generations: spreads across keys & leaves inflight at 0.
    b64 = base64.b64encode(_png_bytes(768, 1024)).decode('ascii')
    used_keys: list[str] = []

    async def _slow_gen(**kwargs) -> bytes:
        used_keys.append(kwargs['api_key'])
        await asyncio.sleep(0.01)
        return base64.b64decode(b64)

    monkeypatch.setattr(vision_magpie, 'generate_magpie', _slow_gen)
    results = await asyncio.gather(
        *[_gen(tmp_path, 'burst-gw:auto/gpt-image-burst', f'burst {i}') for i in range(12)]
    )
    assert len(results) == 12
    assert set(used_keys) == {key_1, key_2}
    assert coord.snapshot_inflight() == {}


async def test_all_keys_cooled_down_refuses_without_calling_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    key_1 = 'sk-fake-all-cool-1111'
    key_2 = 'sk-fake-all-cool-2222'
    _save_provider('cooled-gw', 'http://127.0.0.1:45555', [key_1, key_2])
    calls: list[str] = []

    def handler(request: httpx.Request) -> Response:
        calls.append(f'{request.method} {request.url.path}')
        return Response(429, json={'error': {'code': 'file_upload_throttled'}})

    _install_gateway_transport(monkeypatch, handler)
    async with AsyncClient(transport=MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match='file_upload_throttled'):
            await _gen(tmp_path, 'cooled-gw:auto/demo', 'exhaust all', client)
    assert len(calls) == 2

    coord = gateway_health.get_default_coordinator()
    assert coord.order_keys([key_1, key_2]) == []
    assert coord.acquire_key([key_1, key_2]) is None
    assert gateway_health.order_keys_by_health(
        ['k1', 'k2'], {}, _cooled_pair_cd()
    ) == []

    # Subsequent generation and /v1/models discovery refuse with zero upstream calls.
    calls.clear()
    async with AsyncClient(transport=MockTransport(handler)) as client:
        with pytest.raises(RuntimeError, match='cooldown'):
            await _gen(tmp_path, 'cooled-gw:auto/demo', 'must refuse', client)
    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert calls == []
    assert catalog.gateway_statuses[0]['ok'] is False
    assert catalog.gateway_statuses[0]['error'] == 'all_keys_in_cooldown'


def _cooled_pair_cd() -> gateway_health.Cooldown:
    cd = gateway_health.Cooldown()
    err = gateway_health.UpstreamError(message='file_upload_throttled')
    cd.note('k1', err)
    cd.note('k2', err)
    return cd


def test_deterministic_tie_break_and_int64_range_clamping():
    k1, k2 = 'sk-fake-tie-one-1111', 'sk-fake-tie-two-2222'
    fp1, fp2 = gateway_health.key_identity(k1), gateway_health.key_identity(k2)
    ordered_fps = sorted([(fp1, k1), (fp2, k2)], key=lambda p: p[0])
    # Put the lexicographically larger fingerprint FIRST in config; equal score picks smaller fp.
    first_in_cfg, second_in_cfg = ordered_fps[1][1], ordered_fps[0][1]
    health_map = {
        fp1: gateway_health.Health(identity=fp1, quota=10),
        fp2: gateway_health.Health(identity=fp2, quota=10),
    }
    coord = gateway_health.GatewayKeyCoordinator()
    assert coord.order_keys([first_in_cfg, second_in_cfg], health_by_key=health_map) == [
        ordered_fps[0][1],
        ordered_fps[1][1],
    ]
    picked = coord.acquire_key([first_in_cfg, second_in_cfg], health_by_key=health_map)
    assert picked == (ordered_fps[0][1], ordered_fps[0][0])
    coord.release_key(ordered_fps[0][0])

    # score_account and effective_health clamp strictly to signed int64 bounds.
    hi, lo = gateway_health.INT64_MAX, gateway_health.INT64_MIN
    assert gateway_health.score_account(gateway_health.Health(health_score=hi + 999)) == hi
    assert gateway_health.score_account(gateway_health.Health(health_score=lo - 999)) == lo
    assert gateway_health.score_account(gateway_health.Health(image_inflight=1 << 80)) == lo
    huge = gateway_health.score_account(
        gateway_health.Health(success=1 << 80, fail=1, upload_count_today=-(1 << 80))
    )
    assert lo <= huge <= hi
    eff_lo = gateway_health.effective_health(
        gateway_health.Health(identity=fp1, health_score=lo), active_inflight=3
    )
    assert eff_lo.health_score == lo
