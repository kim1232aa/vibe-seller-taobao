"""Contract and negative-control tests for vision settings and capabilities.

Covers:
  (a) kie ``catalog_public()`` capability metadata from ``RATIO_CAPABILITIES``
  (b) magpie ``magpie_catalog_public()`` capability metadata
  (c) persisted ``default_provider`` and ``resolve_provider()`` fallback
  (d) invalid ``default_provider`` fails 400 without writing ``vision.json``
  (e) non-https ``magpie_base_url`` fails 400; empty clears the field
  (f) outgoing magpie requests (POST generation + GET download) carry browser UA
  (g) ``GET /api/vision/config`` exposes plaintext ``magpie_base_url`` and
      last-4 masked keys; omitting/echoing keys on PUT preserves them
"""

from __future__ import annotations

import io
import json

from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient
from PIL import Image
import pytest

from app import vision, vision_catalog, vision_models
from app.auth import get_current_user
from app.models.user import User
from app.rest_secret_guard import SecretGuardMiddleware
from app.routers import vision as vision_router

pytestmark = pytest.mark.unit

_PLACEHOLDER_MAGPIE_KEY = 'sk-test-0000'
_PLACEHOLDER_KIE_KEY = 'sk-kie-1111'


def _png_bytes(width: int = 768, height: int = 1024) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), (20, 40, 60)).save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _isolated_vision(tmp_path, monkeypatch):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setattr(
        vision_catalog, '_cache_path', lambda: tmp_path / 'vision_catalog.json'
    )
    monkeypatch.delenv('KIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('VISION_FAKE', raising=False)
    vision_catalog.reset()
    yield
    vision_catalog.reset()


def _admin_user() -> User:
    return User(id='user-admin', username='admin', role='admin')


def _make_client() -> AsyncClient:
    mini = FastAPI()
    mini.include_router(vision_router.router)
    mini.dependency_overrides[get_current_user] = _admin_user
    guarded = SecretGuardMiddleware(mini)
    return AsyncClient(
        transport=ASGITransport(app=guarded), base_url='http://test'
    )


def test_a_kie_catalog_exposes_derived_capabilities():
    rows = vision.catalog_public()
    by_id = {m['id']: m for m in rows}

    # Families documenting 3:4 include '3:4' (including mapped Ideogram).
    for mid in (
        'nano-banana-pro-2k',
        'nano-banana-2-1-1k',
        'gpt-image-2-5-1k',
        'seedream-5-pro-basic',
        'seedream-5-flash-2k',
        'flux-2-pro-1k',
        'flux-3-klein-1k',
        'qwen3-pro-1k',
        'ideogram-v3-remix-turbo',
    ):
        row = by_id[mid]
        assert '3:4' in row['aspect_ratios'], mid
        assert 'auto' not in row['aspect_ratios'], mid
        for ratio in row['aspect_ratios']:
            vision.apply_kie_ratio({}, vision.kie_family_id(mid), ratio)

    # Families that omit 3:4 must NOT list it.
    assert '3:4' not in by_id['grok-imagine-2']['aspect_ratios']
    assert '3:4' not in by_id['gpt-image-2-6-economy']['aspect_ratios']

    # Reference capabilities follow ref_field + ref_array.
    assert by_id['nano-banana-pro-2k']['supports_references'] is True
    assert by_id['nano-banana-pro-2k']['max_references'] == 14
    assert by_id['ideogram-v3-remix-turbo']['supports_references'] is True
    assert by_id['ideogram-v3-remix-turbo']['max_references'] == 1

    # A family absent from RATIO_CAPABILITIES exposes empty aspect_ratios.
    extra_fam = {
        'id': 'custom-no-ratio',
        'slug': 'custom/no-ratio',
        'provider': 'Acme',
        'label': 'Custom No Ratio',
        'ref_field': 'image_urls',
        'ref_array': True,
        'extra': {},
        'price_key': 'custom/no-ratio',
        'tiers': [{'suffix': '', 'label': '', 'usd': 0.02, 'extra': {}}],
    }
    vision_catalog.commit(
        raw_families=vision_catalog._bundled_families() + [extra_fam],
        raw_retired={},
        catalog_sha='contract-no-ratio',
        fetched_under=vision_catalog.bundled_fingerprint(),
    )
    updated = {m['id']: m for m in vision.catalog_public()}
    assert updated['custom-no-ratio']['aspect_ratios'] == []

    # A model with no ref_field reports references unsupported and 0 max.
    text_only = vision.ImageModel(
        id='text-only',
        slug='acme/text',
        provider='Acme',
        label='Text Only',
        ref_field='',
        ref_array=False,
        usd=0.01,
    )
    assert vision.kie_reference_capability(text_only) == (False, 0)


def test_b_magpie_catalog_exposes_ratios_and_references():
    rows = vision.magpie_catalog_public()
    assert [m['id'] for m in rows] == list(vision_models.MAGPIE_MODEL_IDS)
    for row in rows:
        assert '1:1' in row['aspect_ratios']
        assert '3:4' in row['aspect_ratios']
        assert 'auto' not in row['aspect_ratios']
        assert row['supports_references'] is True
        assert row['max_references'] == 14

    card = vision.build_confirm_card(
        prompt='main shot',
        model='custom/new-magpie-model',
        provider='magpie',
    )
    custom = card['models'][0]
    assert custom['id'] == 'custom/new-magpie-model'
    assert '1:1' in custom['aspect_ratios']
    assert '3:4' in custom['aspect_ratios']
    assert custom['supports_references'] is True
    assert custom['max_references'] == 14


async def test_c_default_provider_persisted_and_used_by_resolve_provider():
    # Unset install preserves kie default.
    assert vision.resolve_provider(None, None) == 'kie'
    assert vision.resolve_provider(None, 'unknown-no-slash') == 'kie'

    async with _make_client() as client:
        g0 = await client.get('/api/vision/config')
        assert g0.status_code == 200
        assert g0.json()['default_provider'] == 'kie'

        p = await client.put(
            '/api/vision/config', json={'default_provider': 'magpie'}
        )
        assert p.status_code == 200
        assert p.json()['default_provider'] == 'magpie'

        assert vision.resolve_provider(None, None) == 'magpie'
        assert vision.resolve_provider(None, 'nano-banana-pro-2k') == 'magpie'
        assert vision.resolve_provider('kie', None) == 'kie'
        assert vision.resolve_provider(None, 'auto/MiniMax-Image') == 'magpie'

        g1 = await client.get('/api/vision/config')
        assert g1.status_code == 200
        assert g1.json()['default_provider'] == 'magpie'

    # Unknown id keeps today's behaviour (never silently mapped across).
    assert (
        vision.resolve_request_model('kie', 'unknown-id')
        == vision.default_model()
    )
    assert vision.resolve_request_model('magpie', 'unknown-id') == 'unknown-id'


async def test_d_invalid_default_provider_is_400_and_leaves_file_byte_identical():
    cfg_path = vision.VISION_CONFIG_PATH
    assert not cfg_path.exists()

    # Non-existent file stays absent on invalid save.
    with pytest.raises(vision.VisionConfigError) as exc:
        vision.save_vision_config(default_provider='bogus')
    assert exc.value.status_code == 400
    assert not cfg_path.exists()

    # Seed valid config and verify byte-identical preservation on invalid PUT.
    vision.save_vision_config(
        kie_api_key=_PLACEHOLDER_KIE_KEY,
        magpie_base_url='https://magpie.test',
        default_provider='kie',
    )
    before = cfg_path.read_bytes()

    async with _make_client() as client:
        for bad in ('openai', '', None, 123):
            r = await client.put(
                '/api/vision/config', json={'default_provider': bad}
            )
            assert r.status_code == 400, bad
            assert cfg_path.read_bytes() == before


async def test_e_base_url_scheme_validation_and_empty_clears(monkeypatch):
    cfg_path = vision.VISION_CONFIG_PATH
    vision.save_vision_config(
        magpie_api_key=_PLACEHOLDER_MAGPIE_KEY,
        magpie_base_url='https://magpie.test',
    )
    before = cfg_path.read_bytes()

    async with _make_client() as client:
        # http(s) are both accepted: a gateway on this machine uses http://.
        ok = await client.put(
            '/api/vision/config',
            json={'magpie_base_url': 'http://127.0.0.1:34251/v1'},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()['magpie_base_url'] == 'http://127.0.0.1:34251'

        # Restore the seeded URL before checking the still-rejected schemes.
        await client.put(
            '/api/vision/config', json={'magpie_base_url': 'https://magpie.test'}
        )
        for bad, expected_scheme in (
            ('ftp://magpie.test', 'ftp'),
            ('magpie.test', 'none'),
        ):
            r = await client.put(
                '/api/vision/config', json={'magpie_base_url': bad}
            )
            assert r.status_code == 400, bad
            detail = r.json()['detail'].lower()
            assert expected_scheme in detail
            assert cfg_path.read_bytes() == before

        # Empty value is allowed to clear magpie_base_url (while keeping key).
        cleared = await client.put(
            '/api/vision/config', json={'magpie_base_url': ''}
        )
        assert cleared.status_code == 200
        assert cleared.json()['magpie_base_url'] == ''
        assert cleared.json()['magpie_base_url_set'] is False
        assert cleared.json()['magpie_api_key_set'] is True
        assert vision.get_magpie_base_url() is None
        assert vision.get_magpie_api_key() == _PLACEHOLDER_MAGPIE_KEY

    # An http(s) env var passes validation; a non-http(s) one still raises.
    monkeypatch.setenv('MAGPIE_BASE_URL', 'http://env.test')
    assert vision.validate_magpie_base_url(vision.get_magpie_base_url()) == (
        'http://env.test'
    )
    monkeypatch.setenv('MAGPIE_BASE_URL', 'ftp://env.test')
    with pytest.raises(vision.VisionConfigError) as exc:
        vision.validate_magpie_base_url(vision.get_magpie_base_url())
    assert exc.value.status_code == 400


async def test_f_magpie_requests_carry_browser_user_agent(
    tmp_path, monkeypatch
):
    vision.save_vision_config(
        magpie_api_key=_PLACEHOLDER_MAGPIE_KEY,
        magpie_base_url='https://magpie.test',
    )
    seen: list[httpx.Request] = []
    png = _png_bytes(768, 1024)

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == 'POST' and request.url.path.endswith(
            '/v1/images/generations'
        ):
            return httpx.Response(
                200,
                json={'data': [{'url': 'https://cdn.magpie.test/out.png'}]},
            )
        if (
            request.method == 'GET'
            and str(request.url) == 'https://cdn.magpie.test/out.png'
        ):
            return httpx.Response(200, content=png)
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        vision.httpx,
        'AsyncClient',
        lambda *a, **kw: real_async_client(
            *a,
            transport=transport,
            **{k: v for k, v in kw.items() if k != 'transport'},
        ),
    )

    out = await vision.generate_image(
        prompt='studio bottle',
        model='auto/MiniMax-Image',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
    )

    assert out == png
    assert len(seen) == 2
    for req in seen:
        ua = req.headers.get('user-agent', '')
        assert 'Mozilla/5.0' in ua and 'Chrome/' in ua, (req.method, ua)
    assert (
        seen[0].headers.get('authorization')
        == f'Bearer {_PLACEHOLDER_MAGPIE_KEY}'
    )

    # Also verify direct client injection keeps using the injected transport.
    seen.clear()
    async with real_async_client(transport=transport) as injected:
        out2 = await vision.generate_image(
            prompt='studio bottle',
            model='auto/MiniMax-Image',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='magpie',
            client=injected,
        )
    assert out2 == png
    assert len(seen) == 2
    assert all('Chrome/' in r.headers.get('user-agent', '') for r in seen)


async def test_g_get_config_exposes_base_url_and_masks_keys():
    async with _make_client() as client:
        put = await client.put(
            '/api/vision/config',
            json={
                'kie_api_key': _PLACEHOLDER_KIE_KEY,
                'magpie_api_key': _PLACEHOLDER_MAGPIE_KEY,
                'magpie_base_url': 'https://magpie.test/',
                'default_provider': 'magpie',
            },
        )
        assert put.status_code == 200
        put_body = put.json()
        assert put_body['magpie_base_url'] == 'https://magpie.test'
        assert put_body['magpie_base_url_set'] is True
        assert put_body['default_provider'] == 'magpie'

        get = await client.get('/api/vision/config')
        assert get.status_code == 200
        body = get.json()
        assert body['magpie_base_url'] == 'https://magpie.test'
        assert body['magpie_base_url_set'] is True
        assert body['default_provider'] == 'magpie'
        assert body['magpie_api_key_set'] is True
        assert body['magpie_api_key_masked'].endswith('0000')
        assert 'sk-test' not in body['magpie_api_key_masked']
        assert _PLACEHOLDER_MAGPIE_KEY not in get.text
        assert _PLACEHOLDER_KIE_KEY not in get.text
        assert 'magpie_models' in body
        assert 'nano-banana-pro-2k' in [m['id'] for m in body['models']]

        # Omitting magpie_api_key or echoing its mask keeps the stored key.
        p2 = await client.put(
            '/api/vision/config',
            json={
                'magpie_base_url': 'https://magpie2.test',
                'magpie_api_key': body['magpie_api_key_masked'],
            },
        )
        assert p2.status_code == 200
        assert vision.get_magpie_api_key() == _PLACEHOLDER_MAGPIE_KEY
        assert vision.get_magpie_base_url() == 'https://magpie2.test'

        # Verify persisted raw file directly too.
        stored = json.loads(vision.VISION_CONFIG_PATH.read_text('utf-8'))
        assert stored['default_provider'] == 'magpie'
        assert stored['magpie_base_url'] == 'https://magpie2.test'
        assert stored['magpie_api_key'] == _PLACEHOLDER_MAGPIE_KEY
