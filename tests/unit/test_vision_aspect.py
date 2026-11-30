"""Aspect-ratio threading, magpie provider, and pixel-level 3:4 checks."""

from __future__ import annotations

import base64
import io

from PIL import Image
import pytest

from app import mcp_server, vision, vision_catalog, vision_magpie, vision_models
from app.main_3_4.ai_generator import AI_SLOT_DEADLINE_S
from app.mcp_tool_schemas import TOOLS

pytestmark = pytest.mark.unit

_PLACEHOLDER_KEY = 'sk-test-0000'


@pytest.fixture(autouse=True)
def _bundled_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(
        vision_catalog, '_cache_path', lambda: tmp_path / 'vision_catalog.json'
    )
    vision_catalog.reset()
    yield
    vision_catalog.reset()


def _png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), (12, 24, 36)).save(buf, format='PNG')
    return buf.getvalue()


class _FakeResp:
    def __init__(self, payload=None, content=b''):
        self._p = payload
        self.content = content

    def json(self):
        return self._p


class _RecordingClient:
    """Offline httpx stand-in: records POSTs, never hits the network."""

    last_url = ''
    last_json = None
    last_headers = None
    created = 0
    posts = 0
    image_bytes = b''
    post_payload = None

    def __init__(self, *a, **k):
        type(self).created += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        cls = type(self)
        cls.posts += 1
        cls.last_url = url
        cls.last_json = json
        cls.last_headers = headers
        if cls.post_payload is not None:
            return _FakeResp(cls.post_payload)
        if 'images/generations' in (url or ''):
            b64 = base64.b64encode(cls.image_bytes).decode('ascii')
            return _FakeResp({'data': [{'b64_json': b64}]})
        return _FakeResp({'data': {'taskId': 'x'}})

    async def get(self, url, params=None, headers=None):
        if 'recordInfo' in (url or ''):
            return _FakeResp({
                'data': {
                    'state': 'success',
                    'resultJson': '{"resultUrls": ["http://img/out.png"]}',
                }
            })
        return _FakeResp(content=type(self).image_bytes or b'PNG')


def _reset_client(image_bytes=b''):
    _RecordingClient.last_url = ''
    _RecordingClient.last_json = None
    _RecordingClient.last_headers = None
    _RecordingClient.created = 0
    _RecordingClient.posts = 0
    _RecordingClient.image_bytes = image_bytes
    _RecordingClient.post_payload = None


def _no_network_magpie(monkeypatch, tmp_path):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.delenv('KIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('VISION_FAKE', raising=False)
    monkeypatch.setattr(vision.httpx, 'AsyncClient', _RecordingClient)


# ── schema + confirm-card payload ─────────────────────────────────


def test_generate_image_schema_has_aspect_ratio_field():
    tool = next(t for t in TOOLS if t['name'] == 'vibe_seller_generate_image')
    props = tool['inputSchema']['properties']
    assert 'aspect_ratio' in props
    assert props['aspect_ratio']['type'] == 'string'
    assert props['provider']['enum'] == ['kie', 'magpie']
    assert 'gptfree-pool/gpt-image-2.6' in props['model']['enum']
    assert 'auto/MiniMax-Image' in props['model']['enum']


def test_confirm_card_payload_carries_aspect_ratio():
    card = vision.build_confirm_card(
        prompt='main product shot',
        model='nano-banana-pro-2k',
        reference_images=[],
        output_name='main.png',
        kind='main',
        aspect_ratio='3:4',
        provider='kie',
    )
    assert card['aspect_ratio'] == '3:4'
    assert card['provider'] == 'kie'
    assert card['prompt'] == 'main product shot'


# ── kie capability map ────────────────────────────────────────────


def test_kie_family_3x4_capability_map_is_honest():
    """Only families whose docs list 3:4 (or an equivalent token) accept it."""
    supported = []
    unsupported = []
    for fam in vision_models.IMAGE_FAMILIES:
        fid = fam['id']
        try:
            out = vision.apply_kie_ratio({'prompt': 'p'}, fid, '3:4')
        except vision.RatioUnsupported:
            unsupported.append(fid)
            continue
        supported.append(fid)
        cap = vision_models.RATIO_CAPABILITIES[fid]
        mapped = (cap.get('map') or {}).get('3:4', '3:4')
        assert out[cap['field']] == mapped
        if cap['field'] != 'aspect_ratio':
            assert out.get('aspect_ratio') != '3:4'
    assert 'nano-banana-pro' in supported
    assert 'nano-banana-2-1' in supported
    assert 'gpt-image-2-5' in supported
    assert 'seedream-5-pro' in supported
    assert 'seedream-5-flash' in supported
    assert 'flux-2-pro' in supported
    assert 'flux-3-klein' in supported
    assert 'qwen3-pro' in supported
    assert 'ideogram-v3-remix' in supported
    assert 'grok-imagine-2' in unsupported
    assert 'gpt-image-2-6-economy' in unsupported
    fam_ids = {f['id'] for f in vision_models.IMAGE_FAMILIES}
    assert fam_ids == set(vision_models.RATIO_CAPABILITIES)


def test_ideogram_3x4_uses_portrait_token_not_colon_ratio():
    out = vision.apply_kie_ratio({}, 'ideogram-v3-remix', '3:4')
    assert out['image_size'] == 'portrait_4_3'


def test_qwen_3x4_uses_image_size_field():
    out = vision.apply_kie_ratio({'image_size': '1:1'}, 'qwen3-pro', '3:4')
    assert out['image_size'] == '3:4'


# ── (a) kie body unchanged when no ratio asked ────────────────────


async def test_kie_request_body_unchanged_when_no_ratio_asked(
    monkeypatch, tmp_path
):
    _reset_client(b'PNG')
    monkeypatch.setattr(vision.httpx, 'AsyncClient', _RecordingClient)
    monkeypatch.setattr(vision, 'get_kie_api_key', lambda: _PLACEHOLDER_KEY)

    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(vision.asyncio, 'sleep', _no_sleep)
    monkeypatch.setenv('VISION_FAKE', '0')

    await vision.generate_image(
        prompt='p',
        model='nano-banana-pro-2k',
        reference_images=[],
        task_dir=tmp_path,
    )
    body = _RecordingClient.last_json
    assert body['model'] == 'nano-banana-pro'
    assert body['input']['prompt'] == 'p'
    assert body['input']['aspect_ratio'] == '1:1'
    assert body['input']['output_format'] == 'png'
    assert body['input']['resolution'] == '2K'
    assert 'size' not in body


async def test_kie_3x4_is_a_parameter_on_createTask(monkeypatch, tmp_path):
    _reset_client(_png(768, 1024))
    monkeypatch.setattr(vision.httpx, 'AsyncClient', _RecordingClient)
    monkeypatch.setattr(vision, 'get_kie_api_key', lambda: _PLACEHOLDER_KEY)

    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(vision.asyncio, 'sleep', _no_sleep)
    monkeypatch.setenv('VISION_FAKE', '0')

    await vision.generate_image(
        prompt='p',
        model='nano-banana-pro-2k',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
    )
    assert _RecordingClient.last_json['input']['aspect_ratio'] == '3:4'


async def test_kie_grok_3x4_is_unsupported_and_skips_network(
    monkeypatch, tmp_path
):
    _reset_client(b'PNG')
    monkeypatch.setattr(vision.httpx, 'AsyncClient', _RecordingClient)
    monkeypatch.setattr(vision, 'get_kie_api_key', lambda: _PLACEHOLDER_KEY)
    monkeypatch.setenv('VISION_FAKE', '0')

    with pytest.raises(vision.RatioUnsupported) as exc:
        await vision.generate_image(
            prompt='p',
            model='grok-imagine-2',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
        )
    msg = str(exc.value).lower()
    assert 'unsupported' in msg
    assert '3:4' in str(exc.value)
    assert 'grok' in msg
    assert _RecordingClient.posts == 0
    assert _RecordingClient.created == 0


# ── (b) magpie body + URL ─────────────────────────────────────────


async def test_magpie_request_body_has_ratio_and_hits_generations(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')

    data = await vision.generate_image(
        prompt='main shot',
        model='gptfree-pool/gpt-image-2.6',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
    )
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    assert _RecordingClient.last_url == (
        'https://magpie.test/v1/images/generations'
    )
    body = _RecordingClient.last_json
    assert body['model'] == 'gptfree-pool/gpt-image-2.6'
    assert body['prompt'] == 'main shot'
    assert body['aspect_ratio'] == '3:4'
    assert 'size' in body
    w_s, h_s = body['size'].split('x')
    width, height = int(w_s), int(h_s)
    assert abs(width / height - 0.75) < 0.02
    assert body['size'] == vision.magpie_size('3:4')
    auth = (_RecordingClient.last_headers or {}).get('Authorization', '')
    assert auth == f'Bearer {_PLACEHOLDER_KEY}'


async def test_magpie_transport_does_not_cut_off_the_slot_deadline(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')
    captured = {}

    class TimeoutClient(_RecordingClient):
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(vision_magpie.httpx, 'AsyncClient', TimeoutClient)
    await vision.generate_image(
        prompt='p',
        model='gptfree-pool/gpt-image-2.6',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
    )

    assert captured['timeout'] >= AI_SLOT_DEADLINE_S


def test_magpie_size_is_computed_from_ratio_not_a_single_hardcoded_pair():
    """3:4 must not be the only baked-in WxH; 16:9 must differ and still match."""
    portrait = vision.magpie_size('3:4')
    landscape = vision.magpie_size('16:9')
    square = vision.magpie_size('1:1')
    assert portrait != landscape
    assert portrait != square
    pw, ph = (int(p) for p in portrait.split('x'))
    lw, lh = (int(p) for p in landscape.split('x'))
    sw, sh = (int(p) for p in square.split('x'))
    assert abs(pw / ph - 0.75) < 0.02
    assert abs(lw / lh - 16 / 9) < 0.02
    assert sw == sh


# ── (c) missing key: 400-style, no network ────────────────────────


async def test_magpie_missing_key_is_400_and_never_networks(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)

    with pytest.raises(vision.VisionConfigError) as exc:
        await vision.generate_image(
            prompt='p',
            model='auto/MiniMax-Image',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='magpie',
        )
    assert getattr(exc.value, 'status_code', None) == 400
    assert 'not configured' in str(exc.value).lower()
    assert _RecordingClient.created == 0
    assert _RecordingClient.posts == 0


async def test_magpie_missing_base_url_is_400_and_never_networks(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)

    with pytest.raises(vision.VisionConfigError) as exc:
        await vision.generate_image(
            prompt='p',
            model='auto/MiniMax-Image',
            reference_images=[],
            task_dir=tmp_path,
            provider='magpie',
        )
    assert getattr(exc.value, 'status_code', None) == 400
    assert 'base' in str(exc.value).lower()
    assert _RecordingClient.created == 0


# ── (d) 1:1 returned for 3:4 is rejected ──────────────────────────


async def test_one_by_one_image_is_rejected_for_3x4_request(
    monkeypatch, tmp_path
):
    _reset_client(_png(512, 512))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')

    with pytest.raises(vision.AspectRatioMismatch) as exc:
        await vision.generate_image(
            prompt='p',
            model='auto/MiniMax-Image',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='magpie',
        )
    msg = str(exc.value)
    assert 'auto/MiniMax-Image' in msg
    assert '3:4' in msg
    assert '512' in msg
    sent = _RecordingClient.last_json
    assert sent['size'] == vision.magpie_size('3:4')
    assert sent['aspect_ratio'] == '3:4'


# ── (e) genuine 3:4 passes the pixel check ────────────────────────


async def test_genuine_3x4_image_passes_ratio_check(monkeypatch, tmp_path):
    png = _png(768, 1024)
    _reset_client(png)
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')

    data = await vision.generate_image(
        prompt='p',
        model='auto/MiniMax-Image',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
    )
    assert data == png


def test_assert_image_aspect_accepts_3x4_and_rejects_1x1():
    vision.assert_image_aspect(_png(768, 1024), '3:4', model='unit-model')
    with pytest.raises(vision.AspectRatioMismatch) as exc:
        vision.assert_image_aspect(_png(1024, 1024), '3:4', model='unit-model')
    assert 'unit-model' in str(exc.value)
    assert '1:1' in str(exc.value) or '1024x1024' in str(exc.value)


def test_keys_are_masked_last4_never_full():
    masked = vision.mask_key(_PLACEHOLDER_KEY)
    assert masked.endswith('0000')
    assert 'sk-test' not in masked
    assert _PLACEHOLDER_KEY not in masked


def test_slash_model_id_selects_magpie_even_if_provider_says_kie():
    assert (
        vision.resolve_provider('kie', 'gptfree-pool/gpt-image-2.6') == 'magpie'
    )
    assert vision.resolve_provider(None, 'auto/MiniMax-Image') == 'magpie'
    assert vision.resolve_provider('magpie', 'nano-banana-pro-2k') == 'magpie'
    assert vision.resolve_provider(None, 'nano-banana-pro-2k') == 'kie'


def test_magpie_without_model_defaults_to_first_gateway_id():
    model = vision.resolve_request_model('magpie', None)
    assert model == vision_models.MAGPIE_MODEL_IDS[0]
    assert '/' in model


def test_magpie_confirm_card_lists_gateway_ids_not_kie_catalog():
    card = vision.build_confirm_card(
        prompt='p',
        model=vision_models.MAGPIE_MODEL_IDS[0],
        provider='magpie',
    )
    ids = {m['id'] for m in card['models']}
    assert vision_models.MAGPIE_MODEL_IDS[0] in ids
    assert 'nano-banana-pro-2k' not in ids


def test_explicit_magpie_request_stays_magpie_when_user_does_not_change_provider():
    assert (
        vision.resolve_confirm_provider(
            decision_provider=None,
            request_provider='magpie',
            model='nano-banana-pro-2k',
        )
        == 'magpie'
    )


def test_magpie_plus_kie_catalog_model_is_rejected_before_the_card():
    with pytest.raises(vision.VisionConfigError) as exc:
        vision.resolve_request_model('magpie', 'nano-banana-pro-2k')
    assert exc.value.status_code == 400
    assert 'nano-banana-pro-2k' in str(exc.value)


def test_similar_prefix_family_does_not_inherit_ratio_capability():
    plus = {
        'id': 'nano-banana-pro-plus',
        'slug': 'nano-banana-pro-plus',
        'provider': 'Google',
        'label': 'Nano Banana Pro Plus',
        'ref_field': 'image_input',
        'ref_array': True,
        'extra': {'aspect_ratio': '1:1', 'output_format': 'png'},
        'price_key': 'nano-banana-pro-plus',
        'tiers': [
            {
                'suffix': '2k',
                'label': '2K',
                'usd': 0.09,
                'extra': {'resolution': '2K'},
                'price_terms': ['2k'],
            }
        ],
    }
    validated = vision_catalog.validate_family(plus)
    assert validated is not None
    vision_catalog.commit(
        raw_families=vision_catalog._bundled_families() + [validated],
        raw_retired={},
        catalog_sha='unit-plus',
        fetched_under=vision_catalog.bundled_fingerprint(),
    )
    assert 'nano-banana-pro-plus-2k' in vision.model_ids()
    assert vision.kie_family_id('nano-banana-pro-plus-2k') != 'nano-banana-pro'
    assert vision.kie_family_id('nano-banana-pro-plus-2k') == (
        'nano-banana-pro-plus'
    )
    with pytest.raises(vision.RatioUnsupported) as exc:
        vision.apply_kie_ratio({}, 'nano-banana-pro-plus', '3:4')
    assert 'unsupported-for-ratio' in str(exc.value)


async def test_magpie_local_reference_becomes_data_url(monkeypatch, tmp_path):
    png = _png(32, 32)
    (tmp_path / 'ref.png').write_bytes(png)
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')

    await vision.generate_image(
        prompt='p',
        model='auto/MiniMax-Image',
        reference_images=['ref.png'],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
    )
    body = _RecordingClient.last_json
    assert body['image'].startswith('data:image/png;base64,')
    assert 'images' not in body


async def test_magpie_url_references_go_in_images_array(monkeypatch, tmp_path):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')
    urls = [
        'https://example.com/a.png',
        'https://example.com/b.png',
    ]
    await vision.generate_image(
        prompt='p',
        model='auto/MiniMax-Image',
        reference_images=urls,
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
    )
    body = _RecordingClient.last_json
    assert body['images'] == urls
    assert 'image' not in body


async def test_magpie_without_references_omits_image_fields(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')
    await vision.generate_image(
        prompt='p',
        model='auto/MiniMax-Image',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
    )
    body = _RecordingClient.last_json
    assert 'image' not in body
    assert 'images' not in body


async def test_magpie_missing_local_reference_fails_before_network(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')
    with pytest.raises(vision.VisionConfigError) as exc:
        await vision.generate_image(
            prompt='p',
            model='auto/MiniMax-Image',
            reference_images=['missing.png'],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='magpie',
        )
    assert 'missing.png' in str(exc.value)
    assert _RecordingClient.posts == 0
    assert _RecordingClient.created == 0


async def test_kie_auto_ratio_skips_pixel_check_and_still_sends_auto(
    monkeypatch, tmp_path
):
    _reset_client(_png(512, 512))
    monkeypatch.setattr(vision.httpx, 'AsyncClient', _RecordingClient)
    monkeypatch.setattr(vision, 'get_kie_api_key', lambda: _PLACEHOLDER_KEY)

    async def _no_sleep(*a, **k):
        return None

    monkeypatch.setattr(vision.asyncio, 'sleep', _no_sleep)
    monkeypatch.setenv('VISION_FAKE', '0')

    data = await vision.generate_image(
        prompt='p',
        model='nano-banana-pro-2k',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='auto',
    )
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    assert _RecordingClient.last_json['input']['aspect_ratio'] == 'auto'


async def test_magpie_invalid_ratio_is_400_before_any_network(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')

    with pytest.raises(vision.RatioUnsupported) as exc:
        await vision.generate_image(
            prompt='p',
            model='auto/MiniMax-Image',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3/4',
            provider='magpie',
        )
    assert '3/4' in str(exc.value)
    assert _RecordingClient.created == 0
    assert _RecordingClient.posts == 0


async def test_magpie_auto_ratio_is_400_before_any_network(
    monkeypatch, tmp_path
):
    _reset_client(_png(768, 1024))
    _no_network_magpie(monkeypatch, tmp_path)
    monkeypatch.setenv('MAGPIE_API_KEY', _PLACEHOLDER_KEY)
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://magpie.test')

    with pytest.raises(vision.RatioUnsupported):
        await vision.generate_image(
            prompt='p',
            model='auto/MiniMax-Image',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='auto',
            provider='magpie',
        )
    assert _RecordingClient.posts == 0


async def test_mcp_generate_image_forwards_aspect_ratio_and_provider(
    monkeypatch,
):
    captured = {}

    async def _fake_call(method, path, body=None, timeout=60, **k):
        captured['method'] = method
        captured['path'] = path
        captured['body'] = body
        captured['timeout'] = timeout
        return {'status': 'ok'}

    monkeypatch.setattr(mcp_server, 'call_api', _fake_call)
    mcp_server._config['task_id'] = 'task-unit'
    await mcp_server.handle_tool_call(
        'vibe_seller_generate_image',
        {
            'prompt': 'main shot',
            'model': 'gptfree-pool/gpt-image-2.6',
            'aspect_ratio': '3:4',
            'provider': 'magpie',
        },
    )
    assert captured['method'] == 'POST'
    assert captured['path'].endswith('/image/generate')
    assert captured['body']['aspect_ratio'] == '3:4'
    assert captured['body']['provider'] == 'magpie'
    assert captured['body']['model'] == 'gptfree-pool/gpt-image-2.6'
    assert captured['timeout'] is None
