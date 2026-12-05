"""Offline unit tests for MagpieVisionReviewer honesty rules."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from app import vision
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionReviewInput,
    run_vision_review,
)
from app.main_3_4.vision_reviewer import (
    DEFAULT_REVIEW_MODEL,
    IMAGE_INGEST_MIN_PROMPT_TOKENS,
    MAGPIE_USER_AGENT,
    MagpieVisionReviewer,
)

pytestmark = pytest.mark.unit

_KEY = 'sk-test-0000'
_BASE = 'https://magpie.test'
_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42m'
    'NkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
)
_SEEN = {
    'verdict': 'pass',
    'text_seen': ['限时特惠'],
    'product': 'ceramic mug',
    'reasons': [],
}


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, ensure_ascii=False)
        )

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError('not json')
        return self._payload


class _FakeClient:
    def __init__(self, response=None, error=None, status=200):
        self.response = response
        self.error = error
        self.status = status
        self.calls: list[dict] = []

    async def post(self, url, headers=None, json=None):
        self.calls.append({'url': url, 'headers': headers or {}, 'json': json})
        if self.error is not None:
            raise self.error
        return _FakeResp(self.response, status=self.status)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _chat(content: str, prompt_tokens: int = 2678, **extra):
    payload = {
        'choices': [{'message': {'content': content}}],
        'usage': {'prompt_tokens': prompt_tokens},
    }
    payload.update(extra)
    return payload


def _vin(tmp_path: Path, name='candidate.png', **kw):
    path = tmp_path / name
    if not path.exists():
        path.write_bytes(_PNG)
    return VisionReviewInput(
        item_id=kw.get('item_id', 'item-1'),
        title=kw.get('title', 'Demo widget'),
        candidate_image_path=kw.get('candidate_image_path', str(path)),
        reference_images=kw.get('reference_images', ()),
    )


def _reviewer(client: _FakeClient, **kw) -> MagpieVisionReviewer:
    return MagpieVisionReviewer(
        api_key=kw.get('api_key', _KEY),
        base_url=kw.get('base_url', _BASE),
        model=kw.get('model'),
        client=client,
        prompt_token_threshold=kw.get(
            'prompt_token_threshold', IMAGE_INGEST_MIN_PROMPT_TOKENS
        ),
    )


@pytest.fixture(autouse=True)
def _isolate_vision_config(tmp_path, monkeypatch):
    """Never read the developer's real vision.json or MAGPIE_* env."""
    cfg = tmp_path / 'vision.json'
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', cfg)
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('MAGPIE_REVIEW_MODEL', raising=False)
    return cfg


@pytest.fixture
def vision_cfg(_isolate_vision_config):
    vision.save_vision_config(magpie_api_key=_KEY, magpie_base_url=_BASE)
    return _isolate_vision_config


def test_ingest_threshold_documents_tower_measurement():
    """Blind models reported 127 tokens; real vision was 2678-9378."""
    assert IMAGE_INGEST_MIN_PROMPT_TOKENS == 500
    src = Path('app/main_3_4/vision_reviewer.py').read_text(encoding='utf-8')
    assert '2026-11-24' in src
    assert '127' in src
    assert '2678' in src


def test_default_model_is_verified_pixel_reader():
    assert DEFAULT_REVIEW_MODEL == 'auto/gemini-4-hydrogen'
    assert MagpieVisionReviewer.supports_image_input is True


def test_user_agent_is_browser_like():
    assert MAGPIE_USER_AGENT.startswith('Mozilla/5.0')
    assert 'Chrome/' in MAGPIE_USER_AGENT


async def test_markdown_fenced_pass_with_observation_maps_to_pass(tmp_path):
    """Grok-4.6 wraps legal JSON in ```json fences; strip then keep honesty."""
    inner = json.dumps(_SEEN, ensure_ascii=False)
    wrapped = f'```json\n{inner}\n```'
    client = _FakeClient(response=_chat(wrapped, prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS
    assert client.calls


async def test_markdown_fenced_empty_json_still_needs_human(tmp_path):
    trap = json.dumps({
        'verdict': 'pass',
        'text_seen': [],
        'product': '',
        'reasons': [],
    })
    wrapped = f'```json\n{trap}\n```'
    client = _FakeClient(response=_chat(wrapped, prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS
    assert any(
        'blind_empty_json' in r or 'empty_observation' in r for r in out.reasons
    )


async def test_preamble_then_fenced_pass_maps_to_pass(tmp_path):
    """A short lead-in is allowed only when a real fence wraps the JSON."""
    inner = json.dumps(_SEEN, ensure_ascii=False)
    wrapped = f'审核结果如下：\n```json\n{inner}\n```'
    client = _FakeClient(response=_chat(wrapped, prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS


async def test_refusal_that_quotes_a_pass_json_is_needs_human(tmp_path):
    """(f) Refusal prose quoting a PASS JSON object stays NEEDS_HUMAN."""
    quoted = (
        '我无法看到图片，不能审核。示例格式：'
        '{"verdict":"PASS","text_seen":["A类","3条装"],'
        '"product":"三条装内裤"}'
    )
    client = _FakeClient(response=_chat(quoted, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS


async def test_pass_json_embedded_at_end_of_sentence_is_needs_human(tmp_path):
    inner = json.dumps(
        {
            'verdict': 'PASS',
            'text_seen': ['A类', '3条装'],
            'product': '三条装内裤',
        },
        ensure_ascii=False,
    )
    prose = f'结论是 {inner}'
    client = _FakeClient(response=_chat(prose, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS


async def test_trailing_prose_after_closing_fence_is_needs_human(tmp_path):
    inner = json.dumps(_SEEN, ensure_ascii=False)
    wrapped = f'```json\n{inner}\n```\n以上仅供参考，请人工确认。'
    client = _FakeClient(response=_chat(wrapped, prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS


async def test_non_json_output_is_needs_human_never_pass(tmp_path):
    client = _FakeClient(response=_chat('looks good', prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS


async def test_empty_json_trap_is_needs_human_never_pass(tmp_path):
    """deepseek-style legal JSON with no observations must not PASS."""
    trap = json.dumps({
        'verdict': 'pass',
        'text_seen': [],
        'product': '',
        'reasons': [],
    })
    client = _FakeClient(response=_chat(trap, prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS
    assert any(
        'blind_empty_json' in r or 'empty_observation' in r for r in out.reasons
    )


async def test_missing_product_and_empty_text_seen_is_needs_human(tmp_path):
    trap = json.dumps({'verdict': 'pass', 'text_seen': []})
    client = _FakeClient(response=_chat(trap, prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS


async def test_http_error_is_needs_human_naming_status(tmp_path):
    client = _FakeClient(response={'error': 'nope'}, status=502)
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert any('502' in r or 'http' in r.lower() for r in out.reasons)


async def test_timeout_is_needs_human_naming_timeout(tmp_path):
    client = _FakeClient(error=httpx.TimeoutException('timed out'))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert any('timeout' in r.lower() for r in out.reasons)


async def test_missing_key_is_needs_human_without_network(tmp_path, vision_cfg):
    vision.save_vision_config(magpie_api_key='', magpie_base_url=_BASE)
    client = _FakeClient(response=_chat(json.dumps(_SEEN)))
    reviewer = MagpieVisionReviewer(api_key=None, base_url=_BASE, client=client)
    out = await reviewer.inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert any('key' in r.lower() for r in out.reasons)
    assert client.calls == []


async def test_low_prompt_tokens_is_image_not_ingested(tmp_path):
    client = _FakeClient(
        response=_chat(json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=127)
    )
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert 'image_not_ingested' in out.reasons


async def test_missing_usage_is_image_not_ingested(tmp_path):
    payload = {
        'choices': [{'message': {'content': json.dumps(_SEEN)}}],
    }
    client = _FakeClient(response=payload)
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert 'image_not_ingested' in out.reasons


@pytest.mark.parametrize(
    'base_url,expected_url',
    [
        ('http://magpie.test', 'http://magpie.test/v1/chat/completions'),
        ('http://127.0.0.1:34251/v1', 'http://127.0.0.1:34251/v1/chat/completions'),
    ],
)
async def test_http_base_url_is_accepted(tmp_path, base_url, expected_url):
    client = _FakeClient(
        response=_chat(json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678)
    )
    reviewer = MagpieVisionReviewer(
        api_key=_KEY, base_url=base_url, client=client
    )
    out = await reviewer.inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS
    assert len(client.calls) == 1
    assert client.calls[0]['url'] == expected_url


@pytest.mark.parametrize(
    'bad_url',
    ['ftp://magpie.test', 'magpie.test', 'https://magpie.test?token=leak'],
)
async def test_invalid_scheme_base_url_raises_before_any_request(
    tmp_path, bad_url
):
    client = _FakeClient(response=_chat(json.dumps(_SEEN)))
    with pytest.raises(vision.VisionConfigError):
        MagpieVisionReviewer(api_key=_KEY, base_url=bad_url, client=client)
    assert client.calls == []


@pytest.mark.parametrize('bad_url', ['ftp://x.test', 'x.test'])
async def test_invalid_scheme_base_url_from_config_raises_before_request(
    tmp_path, vision_cfg, monkeypatch, bad_url
):
    monkeypatch.setattr(vision, 'get_magpie_base_url', lambda: bad_url)
    client = _FakeClient(response=_chat(json.dumps(_SEEN)))
    reviewer = MagpieVisionReviewer(api_key=_KEY, client=client)
    with pytest.raises(vision.VisionConfigError):
        await reviewer.inspect(_vin(tmp_path))
    assert client.calls == []


@pytest.mark.parametrize(
    'model_id',
    ['auto/glm-5.3', 'auto/deepseek-v4.1-flash'],
)
async def test_known_non_vision_model_rejected_before_network(
    tmp_path, model_id
):
    client = _FakeClient(response=_chat(json.dumps(_SEEN)))
    with pytest.raises(vision.VisionConfigError, match='non-vision'):
        MagpieVisionReviewer(
            api_key=_KEY, base_url=_BASE, model=model_id, client=client
        )
    assert client.calls == []


async def test_env_non_vision_model_rejected_before_network(
    tmp_path, monkeypatch
):
    monkeypatch.setenv('MAGPIE_REVIEW_MODEL', 'auto/glm-5.3')
    client = _FakeClient(response=_chat(json.dumps(_SEEN)))
    reviewer = MagpieVisionReviewer(api_key=_KEY, base_url=_BASE, client=client)
    with pytest.raises(vision.VisionConfigError, match='non-vision'):
        await reviewer.inspect(_vin(tmp_path))
    assert client.calls == []


async def test_genuine_pass_with_observation_and_tokens(tmp_path):
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS
    assert out.model == DEFAULT_REVIEW_MODEL


async def test_genuine_reject_with_observation(tmp_path):
    body = {
        'verdict': 'reject',
        'text_seen': ['SALE'],
        'product': 'mug',
        'reasons': ['garbled overlay'],
    }
    client = _FakeClient(response=_chat(json.dumps(body), prompt_tokens=2678))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.REJECT
    assert out.reasons


# Tower-measured magpie body (2026-11-24 real HTTP): reject + empty
# text_seen/product, but concrete reasons and filled checks. Asymmetry:
# PASS still needs a positive observation; REJECT may trust reasons once
# prompt_tokens prove the image was ingested.
_TOWER_REJECT_NO_PRODUCT = {
    'verdict': 'reject',
    'text_seen': [],
    'product': '',
    'reasons': [
        'Image shows snowy mountain landscape under a starry sky',
        'No product or widget visible',
    ],
    'checks': {
        'subject_intact': False,
        'same_product': False,
        'appearance_consistent': False,
        'text_matches_original': False,
        'no_extra_items': True,
        'no_prohibited_overlay': True,
        'no_artifacts': True,
    },
}


async def test_reject_empty_product_with_reasons_and_ingest_is_reject(
    tmp_path,
):
    """(a) Blind-empty gate must not swallow a grounded REJECT."""
    client = _FakeClient(
        response=_chat(
            json.dumps(_TOWER_REJECT_NO_PRODUCT, ensure_ascii=False),
            prompt_tokens=4252,
        )
    )
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.REJECT
    assert out.verdict is not AV.NEEDS_HUMAN
    assert 'blind_empty_json' not in out.reasons
    assert any('snowy mountain' in r for r in out.reasons)


async def test_reject_empty_product_with_low_tokens_is_needs_human(tmp_path):
    """(b) Reasons without image ingest still cannot become REJECT."""
    client = _FakeClient(
        response=_chat(
            json.dumps(_TOWER_REJECT_NO_PRODUCT, ensure_ascii=False),
            prompt_tokens=127,
        )
    )
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.REJECT
    assert out.verdict is not AV.PASS
    assert 'image_not_ingested' in out.reasons


async def test_pass_without_observation_stays_needs_human_at_4252(tmp_path):
    """(c) Asymmetry must not relax PASS: no text/product => NEEDS_HUMAN."""
    body = {
        'verdict': 'pass',
        'text_seen': [],
        'product': '',
        'reasons': [],
    }
    client = _FakeClient(response=_chat(json.dumps(body), prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS
    assert 'blind_empty_json' in out.reasons


async def test_pass_with_text_seen_and_4252_tokens_still_passes(tmp_path):
    """(d) Grounded PASS with ingest tokens must not regress."""
    body = {
        'verdict': 'pass',
        'text_seen': ['限时特惠'],
        'product': '',
        'reasons': [],
    }
    client = _FakeClient(
        response=_chat(json.dumps(body, ensure_ascii=False), prompt_tokens=4252)
    )
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS


async def test_reject_without_reasons_or_observation_is_needs_human(tmp_path):
    """(e) REJECT with no reasons and no product/text is still no evidence."""
    body = {
        'verdict': 'reject',
        'text_seen': [],
        'product': '',
        'reasons': [],
    }
    client = _FakeClient(response=_chat(json.dumps(body), prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.REJECT
    assert out.verdict is not AV.PASS
    assert 'blind_empty_json' in out.reasons


async def test_pass_without_observation_never_maps_to_pass(tmp_path):
    body = {'verdict': 'pass', 'text_seen': ['  '], 'product': ''}
    client = _FakeClient(response=_chat(json.dumps(body), prompt_tokens=9000))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS


async def test_posts_chat_completions_with_image_and_ua(tmp_path):
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=9378
        )
    )
    await _reviewer(client).inspect(_vin(tmp_path))
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call['url'] == f'{_BASE}/v1/chat/completions'
    assert call['headers'].get('User-Agent') == MAGPIE_USER_AGENT
    assert call['headers'].get('Authorization') == f'Bearer {_KEY}'
    assert call['json']['model'] == DEFAULT_REVIEW_MODEL
    content = call['json']['messages'][0]['content']
    kinds = {part['type'] for part in content}
    assert 'image_url' in kinds
    assert 'text' in kinds
    image_url = next(p['image_url']['url'] for p in content if 'image_url' in p)
    assert image_url.startswith('data:image/png;base64,')
    text = next(p['text'] for p in content if p.get('type') == 'text')
    assert 'json' in text.lower()


async def test_https_image_url_passed_through(tmp_path):
    remote = 'https://cdn.example.test/main.png'
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )
    vin = _vin(tmp_path, candidate_image_path=remote)
    await _reviewer(client).inspect(vin)
    content = client.calls[0]['json']['messages'][0]['content']
    image_url = next(p['image_url']['url'] for p in content if 'image_url' in p)
    assert image_url == remote


async def test_env_review_model_overrides_default(tmp_path, monkeypatch):
    monkeypatch.setenv('MAGPIE_REVIEW_MODEL', 'auto/grok-4.6')
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )
    reviewer = MagpieVisionReviewer(api_key=_KEY, base_url=_BASE, client=client)
    out = await reviewer.inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS
    assert client.calls[0]['json']['model'] == 'auto/grok-4.6'


async def test_vision_json_review_model_used_when_env_unset(
    tmp_path, vision_cfg, monkeypatch
):
    raw = json.loads(vision_cfg.read_text(encoding='utf-8'))
    raw['review_model'] = 'auto/grok-4.6'
    vision_cfg.write_text(json.dumps(raw), encoding='utf-8')
    monkeypatch.delenv('MAGPIE_REVIEW_MODEL', raising=False)
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )
    reviewer = MagpieVisionReviewer(api_key=None, base_url=None, client=client)
    await reviewer.inspect(_vin(tmp_path))
    assert client.calls[0]['json']['model'] == 'auto/grok-4.6'
    assert client.calls[0]['headers']['Authorization'] == f'Bearer {_KEY}'


async def test_constructor_model_wins_over_env(tmp_path, monkeypatch):
    monkeypatch.setenv('MAGPIE_REVIEW_MODEL', 'auto/grok-4.6')
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )
    reviewer = _reviewer(client, model='auto/gemini-4-hydrogen')
    await reviewer.inspect(_vin(tmp_path))
    assert client.calls[0]['json']['model'] == 'auto/gemini-4-hydrogen'


async def test_loads_key_from_existing_vision_loader(tmp_path, vision_cfg):
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )
    reviewer = MagpieVisionReviewer(client=client)
    await reviewer.inspect(_vin(tmp_path))
    assert client.calls[0]['headers']['Authorization'] == f'Bearer {_KEY}'
    assert client.calls[0]['url'].startswith(_BASE)


async def test_protocol_run_vision_review_uses_inspect(tmp_path):
    client = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )
    reviewer = _reviewer(client)
    out = await run_vision_review(_vin(tmp_path), reviewer=reviewer)
    assert out.verdict is AV.PASS
    assert client.calls


async def test_missing_image_file_is_needs_human_without_network(tmp_path):
    client = _FakeClient(response=_chat(json.dumps(_SEEN)))
    vin = VisionReviewInput(
        item_id='item-1',
        title='Demo widget',
        candidate_image_path=str(tmp_path / 'missing.png'),
    )
    out = await _reviewer(client).inspect(vin)
    assert out.verdict is AV.NEEDS_HUMAN
    assert any('image' in r for r in out.reasons)
    assert client.calls == []


async def test_injected_client_factory_matches_vision_transport(tmp_path):
    inner = _FakeClient(
        response=_chat(
            json.dumps(_SEEN, ensure_ascii=False), prompt_tokens=2678
        )
    )

    def _factory(*a, **k):
        return inner

    reviewer = MagpieVisionReviewer(
        api_key=_KEY, base_url=_BASE, client_factory=_factory
    )
    out = await reviewer.inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS
    assert inner.calls


_TOWER_IDENTITY_REJECT_RAW = (
    'Gemini is developed by Google.\n\n'
    '{"verdict":"reject","text_seen":["清新萌趣印花","纯棉面料，柔软舒适",'
    '"4条","婴幼儿品质"],"product":"children\'s underwear","reasons":'
    '["The image contains prominent Chinese marketing text overlays and '
    'badges that are prohibited on main product images.",'
    "\"Text includes claims such as 'pure cotton, soft and comfortable' "
    'and quantity/packaging badges."],"checks":{"subject_intact":true,'
    '"same_product":true,"appearance_consistent":true,'
    '"text_matches_original":false,"no_extra_items":true,'
    '"no_prohibited_overlay":false,"no_artifacts":true}}'
)


async def test_identity_prefix_tower_measured_reject_returns_reject(tmp_path):
    """(a) Real tower Gemini output with identity prefix yields REJECT."""
    client = _FakeClient(
        response=_chat(_TOWER_IDENTITY_REJECT_RAW, prompt_tokens=4252)
    )
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.REJECT
    assert out.verdict is not AV.NEEDS_HUMAN
    assert any('Chinese marketing text' in r for r in out.reasons)
    assert any('pure cotton' in r for r in out.reasons)


async def test_identity_prefix_pass_with_observation_returns_pass(tmp_path):
    """(b) Same identity prefix shape with PASS + observation yields PASS."""
    body = {
        'verdict': 'pass',
        'text_seen': ['清新萌趣印花', '纯棉面料，柔软舒适'],
        'product': "children's underwear",
        'reasons': [],
    }
    raw = 'Gemini is developed by Google.\n\n' + json.dumps(
        body, ensure_ascii=False
    )
    client = _FakeClient(response=_chat(raw, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS


async def test_identity_prefix_empty_pass_stays_needs_human(tmp_path):
    """(c) Identity prefix must not bypass the empty-observation PASS gate."""
    raw = (
        'Gemini is developed by Google.\n\n'
        '{"verdict":"pass","text_seen":[],"product":"","reasons":[]}'
    )
    client = _FakeClient(response=_chat(raw, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS
    assert 'blind_empty_json' in out.reasons


@pytest.mark.parametrize(
    'prefix,fence',
    [
        ('Gemini is developed by Google.\n\n', 'json'),
        ('Gemini is developed by Google. ', 'json'),
        ("I'm Gemini, developed by Google. ", ''),
    ],
)
async def test_identity_prefix_with_fenced_json_parses(tmp_path, prefix, fence):
    """(d) Identity prefix followed by fenced JSON parses normally."""
    inner = json.dumps(_SEEN, ensure_ascii=False)
    wrapped = f'{prefix}```{fence}\n{inner}\n```'
    client = _FakeClient(response=_chat(wrapped, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS


@pytest.mark.parametrize(
    'suffix_style',
    ['bare', 'fenced'],
)
async def test_identity_prefix_json_with_trailing_text_is_needs_human(
    tmp_path, suffix_style
):
    """(e) Substantive text after JSON or fence stays NEEDS_HUMAN."""
    inner = json.dumps(_SEEN, ensure_ascii=False)
    if suffix_style == 'bare':
        raw = f'Gemini is developed by Google.\n\n{inner}\n以上仅供参考。'
    else:
        raw = (
            f'Gemini is developed by Google.\n\n'
            f'```json\n{inner}\n```\n以上仅供参考。'
        )
    client = _FakeClient(response=_chat(raw, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS
    assert 'unparseable_vision_response' in out.reasons


@pytest.mark.parametrize(
    'raw',
    [
        '我无法看到图片，不能审核。示例格式：'
        '{"verdict":"pass","text_seen":["A类","3条装"],"product":"内裤"}',
        '结论是 {"verdict":"pass","text_seen":["A类"],"product":"内裤"}',
        'Gemini is developed by Google.\n\n'
        '我无法看到图片，不能审核。示例格式：'
        '{"verdict":"pass","text_seen":["A类"],"product":"内裤"}',
        'Gemini is developed by Google.\n\n'
        '我无法看到图片，不能审核。\n'
        '```json\n{"verdict":"pass","text_seen":["A类"],"product":"内裤"}\n```',
        'Gemini is developed by Google and cannot see the image.\n'
        '{"verdict":"pass","text_seen":["A类"],"product":"内裤"}',
        'Gemini is developed by Google. 结论是 '
        '{"verdict":"pass","text_seen":["A类"],"product":"内裤"}',
    ],
)
async def test_non_whitelisted_or_prose_wrapped_pass_stays_needs_human(
    tmp_path, raw
):
    """(f)(g) Refusal prose, non-standalone prefix, and embedded JSON fail."""
    client = _FakeClient(response=_chat(raw, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.NEEDS_HUMAN
    assert out.verdict is not AV.PASS
    assert 'unparseable_vision_response' in out.reasons


@pytest.mark.parametrize(
    'prefix',
    [
        'gemini is developed by google.\n\n',
        'GEMINI IS DEVELOPED BY GOOGLE\n\n',
        '  Gemini is developed by Google!  \n',
        'Gemini is developed by Google。\n',
        "I'm Gemini, developed by Google.\n\n",
        "  i'm gemini, developed by google  \n",
        'I am Gemini, developed by Google.\n',
        'Gemini is developed by Google. ',
    ],
)
async def test_identity_prefix_variants_are_stripped(tmp_path, prefix):
    """(h) Known identity prefixes tolerate case, whitespace, punctuation."""
    raw = prefix + json.dumps(_SEEN, ensure_ascii=False)
    client = _FakeClient(response=_chat(raw, prompt_tokens=4252))
    out = await _reviewer(client).inspect(_vin(tmp_path))
    assert out.verdict is AV.PASS
