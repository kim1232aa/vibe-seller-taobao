"""Offline unit tests for pure-AI 3:4 and 1:1 main-image generation."""

from __future__ import annotations

import base64
import http.client
import io
import json
from pathlib import Path
import re
import socket
import urllib.request

import aiohttp
import httpx
from PIL import Image, ImageChops, ImageDraw, ImageStat
import pytest

from app import vision
from app.main_3_4 import (
    ai_generator,
    ai_generator_prompts,
    ai_orchestration,
    orchestrator,
)
from app.main_3_4.ai_generator import (
    AI_QC_CHECK_MAP,
    DEFAULT_WORKBENCH_AI_MODEL,
    MIN_AI_SOURCE_SIDE_PX,
    RATIO_NONCOMPLIANT_GENERATION_MODELS,
    RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_TEXT_HEAVY,
    AIGenerationError,
    AIGenerationFailureReason,
    AIMode,
    GenerationMethod,
    PromptStyle,
    ai_candidate_filename,
    build_slot_options,
    detect_text_heavy,
    extract_generation_request_kwargs,
    generate_ai_3_4_image,
    requested_model_for_slot,
    resolve_slot_method,
)
from app.main_3_4.ai_generator_prompts import AUTO_BRIEF_INSTRUCTION
from app.main_3_4.generator import candidate_filename
from app.main_3_4.qianniu_spec import MODAL_MIN_SIDE_PX
from app.main_3_4.schemas import GenerateRequest
from app.main_3_4.vision_models_export import generation_model_ids

pytestmark = pytest.mark.unit
_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _block_real_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def _deny(*_args, **_kwargs):
        raise AssertionError('Real network call attempted in offline unit test')

    monkeypatch.setattr(urllib.request, 'urlopen', _deny)
    monkeypatch.setattr(urllib.request.OpenerDirector, 'open', _deny)
    monkeypatch.setattr(http.client.HTTPConnection, 'request', _deny)
    monkeypatch.setattr(http.client.HTTPSConnection, 'request', _deny)
    monkeypatch.setattr(socket, 'create_connection', _deny)
    monkeypatch.setattr(httpx.AsyncClient, 'send', _deny)
    monkeypatch.setattr(httpx.Client, 'send', _deny)
    monkeypatch.setattr(httpx, 'get', _deny)
    monkeypatch.setattr(aiohttp.ClientSession, '_request', _deny)
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.delenv('MAGPIE_API_KEY', raising=False)
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    monkeypatch.delenv('VISION_FAKE', raising=False)


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _make_white_bg_product_bytes(*, size: int = 800) -> bytes:
    img = Image.new('RGB', (size, size), (255, 255, 255))
    m = size // 4
    ImageDraw.Draw(img).rectangle(
        (m, m, size - m, size - m), fill=(210, 175, 185)
    )
    return _png_bytes(img)


def _make_text_heavy_product_bytes() -> bytes:
    size = 800
    img = Image.new('RGB', (size, size), (242, 238, 232))
    draw = ImageDraw.Draw(img)
    draw.rectangle((160, 180, size - 160, size - 200), fill=(40, 110, 210))
    for y in range(20, 140, 16):
        draw.text(
            (16, y),
            'PROMO 4 PACK COTTON AAA SALE NEW HOT DEAL LIMITED OFFER '
            '100% PURE COTTON SOFT FIT EXTRA',
            fill=(25, 25, 25),
        )
    for y in range(size - 160, size - 24, 16):
        draw.text(
            (16, y),
            'LIMITED OFFER BUY 3 GET 1 FREE QUALITY ASSURANCE TOP RATED '
            'FACTORY DIRECT FAST SHIP NOW',
            fill=(25, 25, 25),
        )
    return _png_bytes(img)


def _make_ai_render_bytes(size: tuple[int, int] = (1086, 1448)) -> bytes:
    width, height = size
    img = Image.new('RGB', size, (40, 70, 110))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width // 2, height // 8), fill=(180, 60, 40))
    draw.rectangle((width // 2, 0, width, height // 8), fill=(50, 130, 80))
    draw.rectangle((0, 7 * height // 8, width // 2, height), fill=(60, 60, 170))
    draw.rectangle(
        (width // 2, 7 * height // 8, width, height), fill=(180, 110, 50)
    )
    draw.rectangle(
        (width // 4, height // 3, 3 * width // 4, 3 * height // 4),
        fill=(90, 60, 170),
    )
    return _png_bytes(img)


_BRIEF = 'Recompose the product edge to edge without added borders.'


async def _stub_brief(*_args, **_kwargs) -> str:
    return _BRIEF


async def _unexpected_brief(*_args, **_kwargs) -> str:
    pytest.fail('Brief must not be requested for an invalid input')


async def _stub_generate_3_4(**_kwargs) -> bytes:
    return _make_ai_render_bytes()


def _assert_full_image_jpeg(
    output_path: Path,
    ai_png: bytes,
    expected_size: tuple[int, int],
    expected_ratio: float,
) -> None:
    assert output_path.is_file()
    with (
        Image.open(output_path) as saved,
        Image.open(io.BytesIO(ai_png)) as ai_rgb,
    ):
        assert saved.format == 'JPEG'
        assert saved.size == expected_size
        assert saved.width / saved.height == expected_ratio
        expected = ai_rgb.resize(expected_size, Image.Resampling.LANCZOS)
        diff = ImageChops.difference(saved.convert('RGB'), expected)
        assert sum(ImageStat.Stat(diff).mean) / 3 < 1.0
        for x in (0, saved.width - 1):
            for y in (0, saved.height - 1):
                assert max(diff.getpixel((x, y))) <= 4


def test_detect_text_heavy_distinguishes_white_bg_and_text_heavy():
    white_res = detect_text_heavy(_make_white_bg_product_bytes())
    text_res = detect_text_heavy(_make_text_heavy_product_bytes())

    assert white_res.is_text_heavy is False
    assert white_res.total_blocks == 16
    assert len(white_res.block_densities) == 16
    assert white_res.heavy_block_ratio < white_res.heavy_block_ratio_threshold

    assert text_res.is_text_heavy is True
    assert text_res.total_blocks == 16
    assert len(text_res.block_densities) == 16
    assert text_res.heavy_block_count >= 3
    assert text_res.heavy_block_ratio >= text_res.heavy_block_ratio_threshold
    assert text_res.top_band_density > white_res.top_band_density
    assert text_res.bottom_band_density > white_res.bottom_band_density
    assert '启发式' in text_res.disclaimer


@pytest.mark.parametrize('text_heavy', [False, True])
def test_resolve_slot_method_uses_full_image_with_advisory_risk(text_heavy):
    source = (
        _make_text_heavy_product_bytes()
        if text_heavy
        else _make_white_bg_product_bytes()
    )
    decision = resolve_slot_method(2, detect_text_heavy(source))

    assert decision.slot_index == 2
    assert decision.requested_method is GenerationMethod.AI
    assert decision.effective_method is GenerationMethod.AI
    assert decision.ai_mode is AIMode.FULL_IMAGE
    assert decision.text_heavy_advisory is text_heavy
    expected = [RISK_FULL_IMAGE_TEXT_DISTORTION]
    if text_heavy:
        expected.insert(0, RISK_TEXT_HEAVY)
    assert decision.risk.split(',') == expected


def test_auto_brief_instruction_requests_full_bleed_and_preserves_text():
    assert 'full-bleed 3:4 frame' in AUTO_BRIEF_INSTRUCTION
    assert (
        'without adding solid white borders, letterbox padding, or pasted frames'
        in AUTO_BRIEF_INSTRUCTION
    )
    assert (
        'Never ask to remove or rewrite existing text' in AUTO_BRIEF_INSTRUCTION
    )


@pytest.mark.parametrize(
    'overrides',
    [
        {'generation_method': 'manual'},
        {'ai_mode': 'background_only'},
        {'prompt_style': 'collage'},
    ],
)
def test_slot_options_reject_non_ai_full_image_auto_options(overrides):
    with pytest.raises(AIGenerationError) as exc:
        build_slot_options(**overrides)
    assert exc.value.reason is AIGenerationFailureReason.INVALID_REQUEST


def test_qc_mapping_covers_checks():
    assert set(AI_QC_CHECK_MAP) >= {'货对版', '无乱码', '无变形', '无新增元素'}


@pytest.mark.parametrize(
    ('aspect', 'raw_size', 'output_size', 'ratio', 'filename'),
    [
        ('3:4', (900, 1200), (900, 1200), 0.75, '1_widget-006_2_ai.jpg'),
        ('3:4', (1440, 1920), (1440, 1920), 0.75, '1_widget-006_2_ai.jpg'),
        ('3:4', (1728, 2304), (1440, 1920), 0.75, '1_widget-006_2_ai.jpg'),
        ('1:1', (1000, 1000), (1000, 1000), 1.0, '1_widget-006_2_1x1_ai.jpg'),
        ('1:1', (1440, 1440), (1440, 1440), 1.0, '1_widget-006_2_1x1_ai.jpg'),
        ('1:1', (2048, 2048), (1440, 1440), 1.0, '1_widget-006_2_1x1_ai.jpg'),
    ],
)
async def test_generate_ai_full_image_scales_entire_response(
    tmp_path: Path,
    aspect: str,
    raw_size: tuple[int, int],
    output_size: tuple[int, int],
    ratio: float,
    filename: str,
):
    captured: dict = {}
    ai_png = _make_ai_render_bytes(raw_size)
    staging_dir = tmp_path / 'stage'
    output_dir = tmp_path / 'out'

    async def _brief(
        reference_path, *, extra_reference_paths, target_aspect, model
    ):
        with Image.open(reference_path) as reference:
            assert reference.size == (640, 640)
            assert reference.format == 'JPEG'
        assert extra_reference_paths == []
        assert target_aspect == aspect
        assert model == 'review/model'
        captured['brief_reference'] = reference_path
        return _BRIEF

    async def _generate(**kwargs):
        captured.update(kwargs)
        return ai_png

    result = await generate_ai_3_4_image(
        _make_white_bg_product_bytes(size=640),
        'widget-006',
        2,
        output_dir=output_dir,
        staging_dir=staging_dir,
        target_aspect=aspect,
        prompt_model='review/model',
        generate_image_fn=_generate,
        brief_fn=_brief,
    )

    assert captured['aspect_ratio'] == aspect
    assert captured['provider'] == 'magpie'
    assert captured['model'] == DEFAULT_WORKBENCH_AI_MODEL
    assert captured['prompt'] == _BRIEF
    task_dir = captured['task_dir']
    assert captured['brief_reference'] == task_dir / 'slot_2_full.jpg'
    assert captured['reference_images'] == ['slot_2_full.jpg']
    assert task_dir.parent == staging_dir
    assert not task_dir.exists()

    assert result.filename == filename
    assert result.output_path == output_dir / filename
    assert (result.width, result.height) == output_size
    assert (result.raw_ai_width, result.raw_ai_height) == raw_size
    assert result.aspect_ratio == aspect
    assert result.generation_method is GenerationMethod.AI
    assert result.ai_mode is AIMode.FULL_IMAGE
    assert result.risk == RISK_FULL_IMAGE_TEXT_DISTORTION
    _assert_full_image_jpeg(result.output_path, ai_png, output_size, ratio)

    note = json.loads(result.generation_note)
    assert note['generation_method'] == 'ai'
    assert note['ai_mode'] == 'full_image'
    assert note['prompt_style'] == 'auto'
    assert note['aspect_ratio'] == aspect
    assert note['raw_ai_size'] == list(raw_size)
    assert note['output_size'] == list(output_size)
    assert len(note['text_analysis']['block_densities']) == 16


async def test_generate_ai_1_1_retries_when_output_duplicates_reference(
    tmp_path: Path,
):
    source = _make_white_bg_product_bytes(size=1024)
    fresh = _make_ai_render_bytes((1024, 1024))
    prompts: list[str] = []

    async def _generate(**kwargs):
        prompts.append(kwargs['prompt'])
        return source if len(prompts) == 1 else fresh

    result = await generate_ai_3_4_image(
        source,
        'widget-006',
        5,
        output_dir=tmp_path / 'out',
        target_aspect='1:1',
        generate_image_fn=_generate,
        brief_fn=_stub_brief,
    )

    assert len(prompts) == 2
    assert prompts[0] != prompts[1]
    assert result.output_path.is_file()


async def test_generate_ai_1_1_rejects_output_still_copying_reference(
    tmp_path: Path,
):
    source = _make_white_bg_product_bytes(size=1024)
    calls = 0

    async def _generate(**_kwargs):
        nonlocal calls
        calls += 1
        return source

    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            source,
            'widget-006',
            5,
            output_dir=tmp_path / 'out',
            target_aspect='1:1',
            generate_image_fn=_generate,
            brief_fn=_stub_brief,
        )

    assert calls == 2
    assert exc.value.reason is AIGenerationFailureReason.AI_REFERENCE_DUPLICATE
    assert not (tmp_path / 'out' / '1_widget-006_5_1x1_ai.jpg').exists()


async def test_generate_ai_3_4_keeps_existing_duplicate_behavior(
    tmp_path: Path,
):
    source = _make_white_bg_product_bytes(size=1024)
    with Image.open(io.BytesIO(source)) as opened:
        stretched = opened.convert('RGB').resize((1086, 1448))
        rendered = _png_bytes(stretched)
    calls = 0

    async def _generate(**_kwargs):
        nonlocal calls
        calls += 1
        return rendered

    result = await generate_ai_3_4_image(
        source,
        'widget-006',
        1,
        output_dir=tmp_path / 'out',
        target_aspect='3:4',
        generate_image_fn=_generate,
        brief_fn=_stub_brief,
    )

    assert calls == 1
    assert result.output_path.is_file()


@pytest.mark.parametrize(
    ('error', 'expected_reason'),
    [
        (
            vision.VisionConfigError('magpie API key not configured'),
            AIGenerationFailureReason.MAGPIE_NOT_CONFIGURED,
        ),
        (
            httpx.ReadTimeout('gateway timed out'),
            AIGenerationFailureReason.AI_TIMEOUT,
        ),
        (TimeoutError('timed out'), AIGenerationFailureReason.AI_TIMEOUT),
        (
            RuntimeError('magpie generation failed: HTTP 502'),
            AIGenerationFailureReason.AI_HTTP_ERROR,
        ),
        (
            httpx.ConnectError('connection refused'),
            AIGenerationFailureReason.AI_HTTP_ERROR,
        ),
        (
            vision.AspectRatioMismatch('returned 1024x1024, not 3:4'),
            AIGenerationFailureReason.AI_ASPECT_RATIO_MISMATCH,
        ),
    ],
)
async def test_honest_typed_failures_write_no_candidate_file(
    tmp_path: Path,
    error: Exception,
    expected_reason: AIGenerationFailureReason,
):
    async def _stub(**_kwargs):
        raise error

    out_dir = tmp_path / 'fail_out'
    with pytest.raises(AIGenerationError) as exc_info:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(),
            'widget-006',
            output_dir=out_dir,
            generate_image_fn=_stub,
            brief_fn=_stub_brief,
        )
    assert exc_info.value.reason is expected_reason
    assert not (out_dir / '1_widget-006_1_ai.jpg').exists()
    assert not (out_dir / '1_widget-006_1.jpg').exists()


async def test_generate_ai_rejects_source_below_200_px(tmp_path: Path):
    assert MIN_AI_SOURCE_SIDE_PX == MODAL_MIN_SIDE_PX == 200
    out_dir = tmp_path / 'out'
    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(size=199),
            'widget-006',
            output_dir=out_dir,
            generate_image_fn=_stub_generate_3_4,
            brief_fn=_unexpected_brief,
        )
    assert exc.value.reason is AIGenerationFailureReason.SOURCE_TOO_SMALL
    assert (exc.value.width, exc.value.height) == (199, 199)
    assert not out_dir.exists()


@pytest.mark.parametrize('directory', ['output_dir', 'staging_dir'])
async def test_generate_ai_rejects_repo_paths(tmp_path: Path, directory: str):
    dirs = {'output_dir': tmp_path / 'out', directory: _REPO_ROOT / 'app'}
    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(),
            'widget-006',
            generate_image_fn=_stub_generate_3_4,
            brief_fn=_unexpected_brief,
            **dirs,
        )
    assert exc.value.reason is AIGenerationFailureReason.OUTPUT_DIR_INSIDE_REPO


async def test_generate_ai_rejects_kie_catalog_model(tmp_path: Path):
    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(),
            'widget-006',
            output_dir=tmp_path / 'out',
            model='nano-banana-pro-2k',
            generate_image_fn=_stub_generate_3_4,
            brief_fn=_unexpected_brief,
        )
    assert exc.value.reason is AIGenerationFailureReason.INVALID_REQUEST


async def test_generate_ai_enforces_output_size_cap(tmp_path: Path):
    out_dir = tmp_path / 'out'
    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(),
            'widget-006',
            output_dir=out_dir,
            max_bytes=128,
            generate_image_fn=_stub_generate_3_4,
            brief_fn=_stub_brief,
        )
    assert exc.value.reason is AIGenerationFailureReason.AI_OUTPUT_TOO_LARGE
    assert not (out_dir / '1_widget-006_1_ai.jpg').exists()


def test_filename_uniqueness_and_module_line_limit_hygiene():
    for slot in range(1, 6):
        ext_name = candidate_filename('100000000001', slot)
        ai_name = ai_candidate_filename('100000000001', slot)
        assert ext_name == f'1_100000000001_{slot}.jpg'
        assert ai_name == f'1_100000000001_{slot}_ai.jpg'
        assert ext_name != ai_name

    drive_re = re.compile(r'(?:^|[\s\'"])[A-Za-z]:(?:\\|/(?!/))')
    exe_re = re.compile(r'[A-Za-z0-9_-]+\.exe\b', re.IGNORECASE)
    os_path_tok = 'os.' + 'path'
    for mod in (
        ai_generator,
        ai_generator_prompts,
        ai_orchestration,
        orchestrator,
    ):
        path = Path(mod.__file__)
        text = path.read_text(encoding='utf-8')
        assert len(text.splitlines()) <= 800, f'{path} exceeded 800 lines'
        assert os_path_tok not in text
        assert not drive_re.search(text)
        assert not exe_re.search(text)


def test_generate_request_carries_prompt_style_into_options():
    body = GenerateRequest(
        generation_method='ai',
        target_aspect='1:1',
        prompt_style='auto',
        prompt_model='review/model',
    )
    kwargs = extract_generation_request_kwargs(body)
    opts = build_slot_options(**kwargs)

    assert kwargs['prompt_style'] == 'auto'
    assert opts.prompt_style is PromptStyle.AUTO
    assert opts.target_aspect == '1:1'
    assert opts.prompt_model == 'review/model'


def test_requested_model_for_slot_prefers_slot_override():
    opts = build_slot_options(
        ai_model=' gptfree-pool/gpt-image-2.6 ',
        ai_models={'2': ' nano:gemini-nano-banana-2.1 '},
    )
    assert requested_model_for_slot(2, opts) == 'nano:gemini-nano-banana-2.1'
    assert requested_model_for_slot(1, opts) == 'gptfree-pool/gpt-image-2.6'
    assert requested_model_for_slot(1, None) is None


class _CapturedPost:
    status_code = 200

    def __init__(self, url: str, headers: dict, body: dict):
        self.url, self.headers, self.body = url, headers, body

    def json(self):
        return {
            'data': [
                {
                    'b64_json': base64.b64encode(
                        _make_ai_render_bytes()
                    ).decode(),
                }
            ]
        }


class _CapturingClient:
    """Stands in for httpx.AsyncClient: records the request, never dials out."""

    def __init__(self):
        self.calls: list[_CapturedPost] = []

    async def post(self, url, headers=None, json=None):
        call = _CapturedPost(url, dict(headers or {}), dict(json or {}))
        self.calls.append(call)
        return call


async def test_magpie_loopback_base_needs_no_key(tmp_path, monkeypatch):
    model = 'gptfree-pool/gpt-image-2'
    vision.save_vision_config(
        extra={
            'magpie_base_url': 'http://127.0.0.1:12345/v1',
        }
    )
    monkeypatch.delenv('MAGPIE_BASE_URL', raising=False)
    client = _CapturingClient()

    png = await vision.generate_image(
        prompt='make a 3:4 main image',
        model=model,
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
        client=client,
    )

    assert png.startswith(b'\x89PNG')
    call = client.calls[0]
    assert call.url == 'http://127.0.0.1:12345/v1/images/generations'
    assert 'Authorization' not in call.headers
    assert call.body['model'] == model
    assert call.body['aspect_ratio'] == '3:4'


async def test_custom_gateway_prefix_uses_its_url_and_key(tmp_path):
    vision.save_vision_config(
        extra={
            'magpie_base_url': 'https://gateway.example',
            'magpie_api_key': 'default-key',
            'image_providers': [
                {
                    'id': 'local',
                    'name': 'Local Magpie',
                    'base_url': 'http://127.0.0.1:34251',
                    'api_key': 'local-key',
                }
            ],
        }
    )
    client = _CapturingClient()

    await vision.generate_image(
        prompt='make a 3:4 main image',
        model='local:gptfree-pool/gpt-image-2',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
        client=client,
    )

    call = client.calls[0]
    assert call.url == 'http://127.0.0.1:34251/v1/images/generations'
    assert call.headers['Authorization'] == 'Bearer local-key'
    assert call.body['model'] == 'gptfree-pool/gpt-image-2'


async def test_missing_gateway_model_stops_before_sending(tmp_path):
    vision.save_vision_config(magpie_base_url='https://gateway.example')
    client = _CapturingClient()

    with pytest.raises(vision.VisionConfigError, match='missing'):
        await vision.generate_image(
            prompt='x',
            model='missing:vendor/model',
            reference_images=[],
            task_dir=tmp_path,
            aspect_ratio='3:4',
            provider='magpie',
            client=client,
        )
    assert client.calls == []


async def test_unprefixed_model_keeps_the_default_gateway(tmp_path):
    vision.save_vision_config(
        extra={
            'magpie_base_url': 'https://gateway.example',
            'magpie_api_key': 'default-key',
        }
    )
    client = _CapturingClient()

    await vision.generate_image(
        prompt='x',
        model='gptfree-pool/gpt-image-2',
        reference_images=[],
        task_dir=tmp_path,
        aspect_ratio='3:4',
        provider='magpie',
        client=client,
    )

    assert (
        client.calls[0].url == 'https://gateway.example/v1/images/generations'
    )
    assert client.calls[0].body['model'] == 'gptfree-pool/gpt-image-2'


async def test_ratio_noncompliant_codex_model_refused_before_any_api_call(
    tmp_path,
):
    called = False

    async def _stub(**_kwargs):
        nonlocal called
        called = True
        return _make_ai_render_bytes()

    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(),
            'widget-006',
            1,
            output_dir=tmp_path / 'out',
            model='codex/gpt-image-2',
            generate_image_fn=_stub,
            brief_fn=_unexpected_brief,
        )
    assert exc.value.reason is AIGenerationFailureReason.INVALID_REQUEST
    assert '1536x1024' in str(exc.value.detail)
    assert called is False


def test_workbench_generation_models_exclude_ratio_noncompliant_codex():
    ids = generation_model_ids()
    assert RATIO_NONCOMPLIANT_GENERATION_MODELS == frozenset({
        'codex/gpt-image-2'
    })
    assert 'codex/gpt-image-2' not in ids
    assert 'gptfree-pool/gpt-image-2.6' in ids
    assert 'gptfree-pool/gpt-image-2.6-flare' in ids
    assert 'gptfree-pool/gpt-image-2.6-sunburst' in ids
    assert 'birdsun:gpt-image-2.5-sunburst' in ids
    assert 'nano:gemini-nano-banana-2.1' in ids


async def test_nano_prefixed_model_routes_to_nano_provider(tmp_path):
    captured: dict = {}
    ai_png = _make_ai_render_bytes()

    async def _stub(**kwargs):
        captured.update(kwargs)
        return ai_png

    res = await generate_ai_3_4_image(
        _make_white_bg_product_bytes(),
        'widget-006',
        1,
        output_dir=tmp_path / 'out',
        model='nano:gemini-nano-banana-2.1',
        generate_image_fn=_stub,
        brief_fn=_stub_brief,
    )
    assert captured['provider'] == 'nano'
    assert captured['model'] == 'gemini-nano-banana-2.1'
    assert res.model_used == 'gemini-nano-banana-2.1'
    assert res.output_path == tmp_path / 'out' / '1_widget-006_1_ai.jpg'
    _assert_full_image_jpeg(res.output_path, ai_png, (1086, 1448), 0.75)


async def test_birdsun_prefixed_model_routes_to_birdsun_provider(tmp_path):
    captured: dict = {}
    ai_png = _make_ai_render_bytes()

    async def _stub(**kwargs):
        captured.update(kwargs)
        return ai_png

    res = await generate_ai_3_4_image(
        _make_white_bg_product_bytes(),
        'widget-006',
        1,
        output_dir=tmp_path / 'out',
        model='birdsun:gpt-image-2.5-sunburst',
        generate_image_fn=_stub,
        brief_fn=_stub_brief,
    )
    assert captured['provider'] == 'birdsun'
    assert captured['model'] == 'gpt-image-2.5-sunburst'
    assert res.model_used == 'gpt-image-2.5-sunburst'
    assert res.output_path == tmp_path / 'out' / '1_widget-006_1_ai.jpg'
    _assert_full_image_jpeg(res.output_path, ai_png, (1086, 1448), 0.75)
