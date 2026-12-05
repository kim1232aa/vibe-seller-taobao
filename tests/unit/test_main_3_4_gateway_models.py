"""Unit tests for live /v1/models discovery, registry honesty, sizing, and auto_brief."""

from __future__ import annotations

import http.client
import io
from pathlib import Path
import socket
import urllib.request

import aiohttp
from fastapi import FastAPI
import httpx
from httpx import ASGITransport, AsyncClient, MockTransport, Response
from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import auto_brief, gateway_models, model_registry
from app.main_3_4.ai_generator import (
    DEFAULT_WORKBENCH_AI_MODEL,
    MIN_AI_SOURCE_SIDE_PX,
    RATIO_NONCOMPLIANT_GENERATION_MODELS,
    AIGenerationError,
    AIGenerationFailureReason,
    generate_ai_3_4_image,
)
from app.main_3_4.qianniu_spec import MODAL_MIN_SIDE_PX
from app.main_3_4.review import AIReviewVerdict as AV, VisionReviewInput
from app.main_3_4.vision_models_export import (
    all_model_options,
    builtin_generation_model_ids,
)
from app.main_3_4.vision_reviewer import (
    KNOWN_NON_VISION_MODELS,
    VERIFIED_REVIEW_MODEL_IDS,
    MagpieVisionReviewer,
)
from app.models.store import Store
from app.models.user import User
from app.routers import main_3_4 as main_3_4_router, vision as vision_router
from app.vision_birdsun import BIRDSUN_MODEL_IDS
from app.vision_nano_banana import NANO_BANANA_MODEL_IDS

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_and_block_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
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
    yield
    gateway_models.clear_gateway_models_cache()


def _install_gateway_transport(
    monkeypatch: pytest.MonkeyPatch, handler
) -> None:
    transport = MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        gateway_models.httpx,
        'AsyncClient',
        lambda *args, **kwargs: real_async_client(
            *args,
            transport=transport,
            **{k: v for k, v in kwargs.items() if k != 'transport'},
        ),
    )


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _make_square_png(size: int, color: tuple[int, int, int] = (240, 240, 240)) -> bytes:
    img = Image.new('RGB', (size, size), color)
    if size >= 40:
        m = size // 4
        ImageDraw.Draw(img).rectangle(
            (m, m, size - m, size - m), fill=(45, 110, 190)
        )
    return _png_bytes(img)


def _make_marked_render(width: int, height: int) -> bytes:
    """Create a render with bright edge strips on all 4 sides to detect cropping."""
    img = Image.new('RGB', (width, height), (235, 235, 235))
    draw = ImageDraw.Draw(img)
    band = 24
    # Top (red), bottom (green), left (blue), right (yellow) edge markers.
    draw.rectangle((width // 3, 0, 2 * width // 3, band), fill=(220, 30, 30))
    draw.rectangle(
        (width // 3, height - band, 2 * width // 3, height), fill=(30, 190, 60)
    )
    draw.rectangle((0, height // 3, band, 2 * height // 3), fill=(30, 70, 220))
    draw.rectangle(
        (width - band, height // 3, width, 2 * height // 3), fill=(220, 190, 20)
    )
    return _png_bytes(img)


def _dominant_channel_ok(
    rgb: tuple[int, int, int], expected: tuple[int, int, int], tol: int = 45
) -> bool:
    return all(abs(rgb[i] - expected[i]) <= tol for i in range(3))


async def _stub_brief(*_args, **_kwargs) -> str:
    return 'Recompose product cleanly into target aspect ratio.'


async def test_live_models_discovery_classifies_filters_and_preserves_gateway_order(
    monkeypatch: pytest.MonkeyPatch,
):
    vision.save_vision_config(
        magpie_base_url='https://gw.example',
        magpie_api_key='sk-gw-test',
        extra={
            'image_providers': [
                {
                    'id': 'local',
                    'name': 'Local GW',
                    'base_url': 'http://127.0.0.1:34251',
                    'api_key': '',
                }
            ]
        },
    )

    def handler(request: httpx.Request) -> Response:
        if request.url.host == 'gw.example':
            return Response(
                200,
                json={
                    'data': [
                        # Channel-prefixed generation models out of alphabetical order
                        # and out of any legacy preferred_gen order.
                        {'id': 'gptfree-pool/gpt-image-2'},
                        {'id': 'gptfree-pool/gpt-image-2.6'},
                        {'id': 'codex/gpt-image-2'},  # ratio-noncompliant -> filtered
                        {'id': 'auto/MiniMax-Image'},
                        {
                            'id': 'top-painter',
                            'display_name': 'Top Painter',
                            'modalities': {'input': ['text', 'image'], 'output': ['image']},
                        },
                        # Vision & non-vision models
                        {'id': 'auto/glm-5.3'},  # KNOWN_NON_VISION_MODELS
                        {'id': 'auto/gpt-6.1-sol'},  # KNOWN_NON_VISION_MODELS
                        {'id': 'text-embedding-3-large'},  # _NON_CHAT_HINTS
                        {
                            'id': 'auto/text-only-chat',
                            'modalities': {'input': ['text'], 'output': ['text']},
                        },
                        {
                            'id': 'auto/custom-vision-z',
                            'display_name': 'Custom Vision Z',
                            'modalities': {'input': ['text', 'image'], 'output': ['text']},
                        },
                        {'id': 'auto/gemini-4-hydrogen'},
                        {'id': 'vendor/custom-vision-a'},
                    ]
                },
            )
        if request.url.host == '127.0.0.1':
            return Response(
                200,
                json={
                    'data': [
                        {'id': 'studio-painter', 'type': 'image'},
                        {'id': 'auto/local-vision', 'display_name': 'Local Vision'},
                    ]
                },
            )
        return Response(404)

    _install_gateway_transport(monkeypatch, handler)
    catalog = await gateway_models.refresh_gateway_catalog(force=True)

    assert catalog.online_gateways == frozenset({'', 'local'})
    # Prioritizes auto/ and top-level models first, preserving exact /v1/models order.
    assert catalog.generation_models == (
        'auto/MiniMax-Image',
        'top-painter',
        'local:studio-painter',
        'gptfree-pool/gpt-image-2',
        'gptfree-pool/gpt-image-2.6',
    )
    assert 'codex/gpt-image-2' not in catalog.generation_models
    assert 'codex/gpt-image-2' not in catalog.review_models

    # Default review models keep gateway order (NOT sorted by VERIFIED_REVIEW_MODEL_IDS).
    assert catalog.review_models == (
        'auto/custom-vision-z',
        'auto/gemini-4-hydrogen',
        'local:auto/local-vision',
    )
    assert catalog.available_review_models == (
        'auto/custom-vision-z',
        'auto/gemini-4-hydrogen',
        'local:auto/local-vision',
        'vendor/custom-vision-a',
    )
    for bad in KNOWN_NON_VISION_MODELS | {'text-embedding-3-large', 'auto/text-only-chat'}:
        assert bad not in catalog.review_models
        assert bad not in catalog.available_review_models

    # Default selection uses gateway's prioritized first item, NOT forced hardcoded default.
    assert model_registry.generation_ids() == list(catalog.generation_models)
    assert model_registry.default_generation() == 'auto/MiniMax-Image'
    assert DEFAULT_WORKBENCH_AI_MODEL in catalog.generation_models
    assert model_registry.review_ids() == list(catalog.review_models)
    assert model_registry.default_review() == 'auto/custom-vision-z'
    assert catalog.model_labels['top-painter'] == 'Magpie / Top Painter'
    assert catalog.model_labels['local:auto/local-vision'] == 'Local GW / Local Vision'

    # Dedicated backends appear only when configured, derived dynamically from module lists.
    vision.save_vision_config(
        extra={
            'birdsun_keys': ['sk-bird-test'],
            'nano_banana_base': 'https://nano.example',
            'nano_banana_key': 'sk-nano-test',
        }
    )
    # Re-refresh after config change because config fingerprint doesn't include birdsun/nano,
    # and cached catalog stays valid for the Magpie/local gateways.
    gen_with_dedicated = model_registry.generation_ids()
    for mid in BIRDSUN_MODEL_IDS:
        assert f'birdsun:{mid}' in gen_with_dedicated
    for mid in NANO_BANANA_MODEL_IDS:
        assert f'nano:{mid}' in gen_with_dedicated


async def test_removed_models_are_excluded_and_online_empty_never_leaks_builtins(
    monkeypatch: pytest.MonkeyPatch,
):
    vision.save_vision_config(
        magpie_base_url='https://gw.example',
        magpie_api_key='sk-gw-test',
    )
    phase = {'step': 1}

    def handler(_request: httpx.Request) -> Response:
        if phase['step'] == 1:
            return Response(
                200,
                json={
                    'data': [
                        {'id': 'auto/gpt-image-keep'},
                        {'id': 'auto/gpt-image-gone'},
                        {'id': 'auto/vision-keep'},
                        {'id': 'auto/vision-gone'},
                    ]
                },
            )
        if phase['step'] == 2:
            return Response(
                200,
                json={
                    'data': [
                        {'id': 'auto/gpt-image-keep'},
                        {'id': 'auto/vision-keep'},
                    ]
                },
            )
        return Response(
            200,
            json={
                'data': [
                    {'id': 'codex/gpt-image-2'},
                    {'id': 'auto/glm-5.3'},
                ]
            },
        )

    _install_gateway_transport(monkeypatch, handler)
    await gateway_models.refresh_gateway_catalog(force=True)

    # Admin saves custom lists naming both keep & gone models.
    vision.save_vision_config(
        extra={
            'workbench_generation_models': [
                'auto/gpt-image-gone',
                'auto/gpt-image-keep',
            ],
            'workbench_default_generation_model': 'auto/gpt-image-gone',
            'workbench_review_models': [
                'auto/vision-gone',
                'auto/vision-keep',
            ],
            'workbench_default_review_model': 'auto/vision-gone',
        }
    )
    assert model_registry.generation_ids() == [
        'auto/gpt-image-gone',
        'auto/gpt-image-keep',
    ]
    assert model_registry.review_ids() == [
        'auto/vision-gone',
        'auto/vision-keep',
    ]

    # Step 2: gateway removes *-gone models -> saved custom lists drop them automatically.
    phase['step'] = 2
    await gateway_models.refresh_gateway_catalog(force=True)
    assert model_registry.generation_ids() == ['auto/gpt-image-keep']
    assert model_registry.default_generation() == 'auto/gpt-image-keep'
    assert model_registry.review_ids() == ['auto/vision-keep']
    assert model_registry.default_review() == 'auto/vision-keep'

    # Step 3: online gateway has zero usable models -> NEVER leaks builtin baseline models!
    phase['step'] = 3
    vision.save_vision_config(
        extra={
            'workbench_generation_models': None,
            'workbench_review_models': None,
        }
    )
    catalog = await gateway_models.refresh_gateway_catalog(force=True)
    assert catalog.online_gateways == frozenset({''})
    assert model_registry.generation_ids() == []
    assert model_registry.review_ids() == []
    assert model_registry.default_generation() == ''
    assert model_registry.default_review() == ''
    for builtin_id in VERIFIED_REVIEW_MODEL_IDS:
        assert builtin_id not in model_registry.review_ids()
    for builtin_id in builtin_generation_model_ids():
        assert builtin_id not in model_registry.generation_ids()


async def test_failed_configured_gateways_return_empty_and_surface_honest_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    vision.save_vision_config(
        magpie_base_url='https://broken.example',
        magpie_api_key='sk-broken',
    )

    def failing_handler(_request: httpx.Request) -> Response:
        return Response(502, json={'error': 'bad gateway'})

    _install_gateway_transport(monkeypatch, failing_handler)
    catalog = await gateway_models.refresh_gateway_catalog(force=True)

    assert not catalog.online_gateways
    assert len(catalog.gateway_statuses) == 1
    assert catalog.gateway_statuses[0]['ok'] is False
    assert catalog.gateway_statuses[0]['error'] == 'http_502'

    assert model_registry.generation_ids() == []
    assert model_registry.review_ids() == []
    assert model_registry.default_generation() == ''
    assert model_registry.default_review() == ''

    opts = all_model_options()
    assert opts['generation_models'] == []
    assert opts['review_models'] == []
    assert opts['default_generation_model'] == ''
    assert opts['default_review_model'] == ''

    # Downstream generation & review fail honestly instead of falling back to hardcoded ids.
    with pytest.raises(AIGenerationError) as gen_exc:
        await generate_ai_3_4_image(
            _make_square_png(640),
            'widget-empty',
            output_dir=tmp_path / 'out',
            brief_fn=_stub_brief,
        )
    assert gen_exc.value.reason is AIGenerationFailureReason.MAGPIE_NOT_CONFIGURED

    cand = tmp_path / 'cand.png'
    cand.write_bytes(_make_square_png(640))
    reviewer = MagpieVisionReviewer(api_key='sk-broken', base_url='https://broken.example')
    outcome = await reviewer.inspect(
        VisionReviewInput(
            item_id='widget-empty',
            title='Demo',
            candidate_image_path=str(cand),
        )
    )
    assert outcome.verdict is AV.NEEDS_HUMAN
    assert outcome.reasons == ('missing_review_model',)

    # Ratio-noncompliant refusal message does not hardcode any concrete fallback model id.
    with pytest.raises(AIGenerationError) as codex_exc:
        await generate_ai_3_4_image(
            _make_square_png(640),
            'widget-codex',
            output_dir=tmp_path / 'out',
            model=next(iter(RATIO_NONCOMPLIANT_GENERATION_MODELS)),
            brief_fn=_stub_brief,
        )
    assert DEFAULT_WORKBENCH_AI_MODEL not in codex_exc.value.detail
    assert '工作台' in codex_exc.value.detail


async def test_refresh_cache_and_refresh_query_param_on_endpoints(
    async_db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    vision.save_vision_config(
        magpie_base_url='https://gw.example',
        magpie_api_key='sk-gw-test',
    )
    store = Store(name='acme-refresh', platforms='["taobao"]')
    async_db_session.add(store)
    await async_db_session.commit()
    await async_db_session.refresh(store)

    call_count = 0

    def handler(_request: httpx.Request) -> Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return Response(
                200,
                json={'data': [{'id': 'auto/gpt-image-v1'}, {'id': 'auto/vision-v1'}]},
            )
        return Response(
            200,
            json={
                'data': [
                    {'id': 'auto/gpt-image-v2'},
                    {'id': 'auto/vision-v2'},
                ]
            },
        )

    _install_gateway_transport(monkeypatch, handler)

    # First call populates cache; second non-force call hits cache without extra HTTP.
    cat1 = await gateway_models.refresh_gateway_catalog()
    cat2 = await gateway_models.refresh_gateway_catalog(force=False)
    assert call_count == 1
    assert cat1.generation_models == cat2.generation_models == ('auto/gpt-image-v1',)

    app = FastAPI()
    app.include_router(vision_router.router)
    app.include_router(main_3_4_router.router)
    app.dependency_overrides[get_current_user] = lambda: User(
        id='u-admin', username='admin', role='admin'
    )
    app.dependency_overrides[get_db] = lambda: async_db_session

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url='http://test'
    ) as client:
        # Cached hit (refresh omitted / 0)
        wb_cached = await client.get('/api/vision/workbench-models')
        assert wb_cached.status_code == 200
        assert wb_cached.json()['generation_models'] == ['auto/gpt-image-v1']
        assert call_count == 1

        # ?refresh=1 forces live re-query of /v1/models
        wb_fresh = await client.get('/api/vision/workbench-models?refresh=1')
        assert wb_fresh.status_code == 200
        assert wb_fresh.json()['generation_models'] == ['auto/gpt-image-v2']
        assert wb_fresh.json()['review_models'] == ['auto/vision-v2']
        assert call_count == 2

        # /ai-models?refresh=1 also forces live re-query
        ai_fresh = await client.get(
            f'/api/stores/{store.id}/main-3-4/ai-models?refresh=1'
        )
        assert ai_fresh.status_code == 200
        assert ai_fresh.json()['generation_models'] == ['auto/gpt-image-v2']
        assert ai_fresh.json()['default_generation_model'] == 'auto/gpt-image-v2'
        assert ai_fresh.json()['default_review_model'] == 'auto/vision-v2'
        assert call_count == 3


async def test_live_gateway_unseen_model_not_blocked_by_builtins(
    monkeypatch: pytest.MonkeyPatch,
):
    unseen_gen = 'vendor/brand-new-flux-v9'
    unseen_review = 'auto/future-vision-x'
    banned_gen = sorted(RATIO_NONCOMPLIANT_GENERATION_MODELS)[0]
    banned_review = sorted(KNOWN_NON_VISION_MODELS)[0]

    assert unseen_gen not in builtin_generation_model_ids()
    assert unseen_review not in VERIFIED_REVIEW_MODEL_IDS

    vision.save_vision_config(
        magpie_base_url='https://gw.example',
        magpie_api_key='sk-gw-test',
    )

    def handler(_request: httpx.Request) -> Response:
        return Response(
            200,
            json={
                'data': [
                    {'id': unseen_gen},
                    {'id': unseen_review},
                    {'id': banned_gen},
                    {'id': banned_review},
                ]
            },
        )

    _install_gateway_transport(monkeypatch, handler)
    await gateway_models.refresh_gateway_catalog(force=True)

    assert unseen_gen in model_registry.generation_ids()
    assert unseen_review in model_registry.review_ids()
    assert model_registry.default_generation() == unseen_gen
    assert model_registry.default_review() == unseen_review
    assert banned_gen not in model_registry.generation_ids()
    assert banned_review not in model_registry.review_ids()

    gateway_models.clear_gateway_models_cache()
    app = FastAPI()
    app.include_router(vision_router.router)
    app.dependency_overrides[get_current_user] = lambda: User(
        id='u-admin', username='admin', role='admin'
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url='http://test'
    ) as client:
        resp = await client.get('/api/vision/workbench-models')

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert unseen_gen in body['generation_models']
    assert unseen_gen in body['available_generation_models']
    assert unseen_gen not in body['builtin_generation_models']
    assert unseen_review in body['review_models']
    assert unseen_review in body['available_review_models']
    assert unseen_review not in body['builtin_review_models']
    assert body['default_generation_model'] == unseen_gen
    assert body['default_review_model'] == unseen_review

    for key in (
        'generation_models',
        'available_generation_models',
        'review_models',
        'available_review_models',
    ):
        assert banned_gen not in body[key]
        assert banned_review not in body[key]


async def test_640x640_source_allowed_and_below_200_rejected(tmp_path: Path):
    assert MODAL_MIN_SIDE_PX == 200
    assert MIN_AI_SOURCE_SIDE_PX == 200

    async def _stub_gen(**_kwargs) -> bytes:
        return _make_marked_render(1086, 1448)

    for ok_side in (640, 200):
        out_dir = tmp_path / f'ok_{ok_side}'
        res = await generate_ai_3_4_image(
            _make_square_png(ok_side),
            f'item-{ok_side}',
            slot_index=1,
            output_dir=out_dir,
            model='gptfree-pool/gpt-image-2.6',
            generate_image_fn=_stub_gen,
            brief_fn=_stub_brief,
        )
        assert (res.width, res.height) == (1086, 1448)
        assert res.output_path.is_file()

    for bad_side in (199, 120):
        with pytest.raises(AIGenerationError) as exc:
            await generate_ai_3_4_image(
                _make_square_png(bad_side),
                f'item-{bad_side}',
                slot_index=1,
                output_dir=tmp_path / f'bad_{bad_side}',
                model='gptfree-pool/gpt-image-2.6',
                generate_image_fn=_stub_gen,
                brief_fn=_stub_brief,
            )
        assert exc.value.reason is AIGenerationFailureReason.SOURCE_TOO_SMALL


@pytest.mark.parametrize(
    ('aspect', 'raw_size', 'expected_size'),
    [
        ('3:4', (1086, 1448), (1086, 1448)),
        ('3:4', (896, 1200), (896, 1200)),
        ('3:4', (1440, 1920), (1440, 1920)),
        ('3:4', (1728, 2304), (1440, 1920)),
        ('1:1', (1024, 1024), (1024, 1024)),
        ('1:1', (1440, 1440), (1440, 1440)),
        ('1:1', (2048, 2048), (1440, 1440)),
    ],
)
async def test_output_resize_preserves_full_frame_without_cropping(
    tmp_path: Path,
    aspect: str,
    raw_size: tuple[int, int],
    expected_size: tuple[int, int],
):
    raw_png = _make_marked_render(*raw_size)

    async def _stub_gen(**_kwargs) -> bytes:
        return raw_png

    res = await generate_ai_3_4_image(
        _make_square_png(640),
        'item-nocrop',
        slot_index=1,
        output_dir=tmp_path / f'nocrop_{aspect.replace(":", "x")}_{raw_size[0]}',
        target_aspect=aspect,
        model='gptfree-pool/gpt-image-2.6',
        generate_image_fn=_stub_gen,
        brief_fn=_stub_brief,
    )
    assert (res.width, res.height) == expected_size
    assert (res.raw_ai_width, res.raw_ai_height) == raw_size

    out_w, out_h = expected_size
    with Image.open(res.output_path) as out_im:
        assert out_im.format == 'JPEG'
        assert out_im.size == expected_size
        rgb = out_im.convert('RGB')
        # Verify outer edge markers survived scaling without ImageOps.fit cropping.
        assert _dominant_channel_ok(rgb.getpixel((out_w // 2, 4)), (220, 30, 30))
        assert _dominant_channel_ok(
            rgb.getpixel((out_w // 2, out_h - 5)), (30, 190, 60)
        )
        assert _dominant_channel_ok(rgb.getpixel((4, out_h // 2)), (30, 70, 220))
        assert _dominant_channel_ok(
            rgb.getpixel((out_w - 5, out_h // 2)), (220, 190, 20)
        )


def test_auto_brief_truncate_handles_short_sentence_and_word_boundaries():
    short = 'Keep the ceramic mug centered in a full-bleed 3:4 studio background.'
    assert len(short) <= auto_brief.AUTO_BRIEF_MAX_CHARS
    assert auto_brief._truncate_brief(short) == short

    exact_1200 = 'a' * 1200
    assert auto_brief._truncate_brief(exact_1200) == exact_1200

    # 1201..2200 with sentence boundaries after 600 chars cuts at the last sentence end.
    first_part = 'Keep the blue jacket intact. ' * 35  # 1015 chars
    second_part = 'Preserve every label cleanly! ' * 12  # 360 chars -> 1375 chars
    long_sentence = f'{first_part}{second_part}trailing fragment'
    assert 1200 < len(long_sentence) <= 2200
    truncated = auto_brief._truncate_brief(long_sentence)
    assert len(truncated) <= auto_brief.AUTO_BRIEF_TRUNCATE_CHARS
    assert truncated == (first_part + second_part).strip()
    assert 'trailing fragment' not in truncated

    # Also verifies `.\n` and `? ` sentence boundaries.
    question_brief = ('Keep product details sharp.\n' * 30) + (
        'Are all labels readable? ' * 25
    ) + 'incomplete tail'
    assert 1200 < len(question_brief) <= 2200
    q_cut = auto_brief._truncate_brief(question_brief)
    assert q_cut.endswith('readable?')
    assert 'incomplete tail' not in q_cut

    # When total > 1200 and last sentence boundary <= 2200, cuts there instead of mid-sentence.
    rambling = (
        ('Keep the red mug centered cleanly. ' * 38)  # 1330 chars
        + 'Extra sentence without final period ' * 20
    )
    assert 1200 < len(rambling) <= 2200
    cut_res = auto_brief._truncate_brief(rambling)
    assert cut_res.endswith('cleanly.')
    assert 'Extra sentence' not in cut_res

    # Word-boundary fallback when there is no sentence end past 600 chars.
    no_punct = ('word ' * 300).strip()  # 1499 chars
    assert 1200 < len(no_punct) <= 2200
    word_cut = auto_brief._truncate_brief(no_punct)
    assert word_cut.endswith('.')
    assert len(word_cut) <= len(no_punct)


async def test_write_auto_brief_truncates_mid_range_and_rejects_over_2200(
    tmp_path: Path,
):
    vision.save_vision_config(
        magpie_base_url='https://gw.example',
        magpie_api_key='sk-gw-test',
    )
    ref = tmp_path / 'ref.jpg'
    ref.write_bytes(_make_square_png(640))

    mid_reply = (
        ('Keep the product centered and all existing text intact. ' * 24)
        + 'Trailing unfinished clause without punctuation'
    )
    assert 1200 < len(mid_reply) <= 2200

    too_long_reply = 'word ' * 500  # 2500 chars > 2200
    assert len(too_long_reply) > auto_brief.AUTO_BRIEF_TRUNCATE_CHARS

    class _FakeBriefClient:
        def __init__(self, reply: str):
            self._reply = reply

        async def post(self, _url, headers=None, json=None):
            return Response(
                200,
                json={'choices': [{'message': {'content': self._reply}}]},
            )

    brief_ok = await auto_brief.write_auto_brief(
        ref, model='auto/vision-test', client=_FakeBriefClient(mid_reply)
    )
    assert brief_ok.endswith('intact.')
    assert 'Trailing unfinished' not in brief_ok

    with pytest.raises(AIGenerationError) as exc:
        await auto_brief.write_auto_brief(
            ref,
            model='auto/vision-test',
            client=_FakeBriefClient(too_long_reply),
        )
    assert exc.value.reason is AIGenerationFailureReason.GENERATION_FAILED
