"""Offline unit tests for AI 3:4 outpaint generation and text-density advisory."""

from __future__ import annotations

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

from app import vision, vision_models
from app.main_3_4 import (
    ai_generator,
    ai_generator_prompts,
    ai_orchestration,
    orchestrator,
)
from app.main_3_4.ai_generator import (
    AI_QC_CHECK_MAP,
    DEFAULT_AI_ASPECT_RATIO,
    DEFAULT_WORKBENCH_AI_MODEL,
    RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_NONE,
    RISK_TEXT_HEAVY,
    RISK_VISIBLE_SEAM,
    SEAM_VISIBLE_COLOR_STEP_THRESHOLD,
    AIGenerationError,
    AIGenerationFailureReason,
    AIMode,
    GenerationMethod,
    ai_candidate_filename,
    ai_review_extra_instructions,
    build_ai_generation_prompt,
    build_outpaint_reference,
    build_slot_options,
    compose_outpaint_canvas,
    detect_text_heavy,
    generate_ai_3_4_image,
    measure_seam_color_step,
    resolve_slot_method,
    scale_source_for_outpaint,
)
from app.main_3_4.ai_generator_prompts import (
    extract_generation_request_kwargs,
    parse_ai_mode,
)
from app.main_3_4.generator import (
    TARGET_HEIGHT,
    TARGET_WIDTH,
    candidate_filename,
)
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


def _make_white_bg_product_bytes(
    *,
    size: int = 800,
    center_color: tuple[int, int, int] = (210, 175, 185),
) -> bytes:
    img = Image.new('RGB', (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    m = size // 4
    draw.rectangle([m, m, size - m, size - m], fill=center_color)
    return _png_bytes(img)


def _make_text_heavy_product_bytes(
    *,
    size: int = 800,
    edge_bg: tuple[int, int, int] = (242, 238, 232),
    mid_color: tuple[int, int, int] = (40, 110, 210),
) -> bytes:
    img = Image.new('RGB', (size, size), edge_bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([160, 180, size - 160, size - 200], fill=mid_color)
    for y in range(20, 140, 16):
        draw.text(
            (16, y),
            'PROMO 4 PACK COTTON AAA SALE NEW HOT DEAL LIMITED OFFER 100% PURE COTTON SOFT FIT EXTRA',
            fill=(25, 25, 25),
        )
    for y in range(size - 160, size - 24, 16):
        draw.text(
            (16, y),
            'LIMITED OFFER BUY 3 GET 1 FREE QUALITY ASSURANCE TOP RATED FACTORY DIRECT FAST SHIP NOW',
            fill=(25, 25, 25),
        )
    return _png_bytes(img)


def _make_ai_3_4_bytes(
    *,
    width: int = 1086,
    height: int = 1448,
    fill: tuple[int, int, int] = (242, 238, 232),
) -> bytes:
    img = Image.new('RGB', (width, height), fill)
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [width // 4, height // 4, 3 * width // 4, 3 * height // 4],
        fill=(90, 60, 170),
    )
    return _png_bytes(img)


def _path_exists(p: Path) -> bool:
    return p.exists()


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


def test_resolve_slot_method_never_silently_downgrades_user_ai_choice():
    white = detect_text_heavy(_make_white_bg_product_bytes())
    heavy = detect_text_heavy(_make_text_heavy_product_bytes())

    d_default = resolve_slot_method(1, heavy, opts=None)
    assert d_default.effective_method is GenerationMethod.EXTEND
    assert d_default.risk == RISK_NONE

    opts_item_ai = build_slot_options(generation_method='ai')
    d_heavy_out = resolve_slot_method(1, heavy, opts=opts_item_ai)
    assert d_heavy_out.effective_method is GenerationMethod.AI
    assert d_heavy_out.ai_mode is AIMode.OUTPAINT
    assert d_heavy_out.risk == RISK_TEXT_HEAVY

    d_white_out = resolve_slot_method(2, white, opts=opts_item_ai)
    assert d_white_out.effective_method is GenerationMethod.AI
    assert d_white_out.risk == RISK_NONE

    # Legacy alias maps cleanly to OUTPAINT.
    assert AIMode.CROP_RECOMPOSITE is AIMode.OUTPAINT
    assert parse_ai_mode('crop_recomposite') is AIMode.OUTPAINT

    opts_full = build_slot_options(generation_method='ai', ai_mode='full_image')
    assert resolve_slot_method(1, white, opts=opts_full).risk == (
        RISK_FULL_IMAGE_TEXT_DISTORTION
    )
    assert resolve_slot_method(1, heavy, opts=opts_full).risk == (
        f'{RISK_TEXT_HEAVY},{RISK_FULL_IMAGE_TEXT_DISTORTION}'
    )


def test_prompt_styles_are_short_image_to_image_briefs():
    # Every addition the old briefs named is still named: price, promotion,
    # brand, frame line, watermark, extra product.
    additions = (
        'Do not add any new text, price, promotional wording, brand, logo, '
        'frame line, watermark or extra product.'
    )

    extend = build_ai_generation_prompt('Acme Briefs', 2)
    assert extend.startswith('Extend the background')
    # The product itself must not be altered.
    assert 'the product, its shape, colour, print and stitching' in extend
    # Existing copy is a selling point, not clutter: it must be named as kept.
    assert 'all existing text, labels, badges and selling points' in extend
    assert additions in extend
    # A blanket "no text" deletes the product's own copy (the 2026-11 bug).
    assert 'No text, no logos' not in extend

    white = build_ai_generation_prompt('Acme Briefs', 2, prompt_style='white')
    assert 'Replace only the background' in white
    assert 'white studio backdrop' in white
    assert 'all existing text, labels, badges and selling points' in white
    assert additions in white

    scene = build_ai_generation_prompt('Acme Briefs', 2, prompt_style='scene')
    assert scene.startswith('Product: Acme Briefs.')
    assert 'ivory linen' in scene
    assert 'all existing text, labels, badges and selling points' in scene
    assert additions in scene

    for prompt in (extend, white, scene):
        # Still a brief, not a wall of constraints.
        assert len(prompt) < 600
        assert 'No text, no logos' not in prompt


def test_invalid_prompt_style_is_rejected():
    with pytest.raises(AIGenerationError):
        build_ai_generation_prompt('x', 1, prompt_style='collage')


def test_qc_mapping_and_review_instructions_still_cover_checks():
    extra = ai_review_extra_instructions('{"seam_y":[240,1680]}')
    assert '无乱码' in extra and 'text_matches_original' in extra
    assert '货对版' in extra and 'same_product' in extra
    assert '无变形' in extra and 'no_artifacts' in extra
    assert '接缝' in extra and 'seam_y' in extra
    assert set(AI_QC_CHECK_MAP) >= {'货对版', '无乱码', '无变形'}


def test_compose_outpaint_canvas_keeps_center_pixels_bit_identical():
    src = Image.new('RGB', (1440, 1440), (242, 238, 232))
    draw = ImageDraw.Draw(src)
    draw.rectangle([200, 200, 1240, 1240], fill=(35, 115, 205))
    draw.text((40, 40), 'ORIGINAL CORNER TEXT 123', fill=(15, 15, 15))
    draw.text((40, 1360), 'BOTTOM CORNER BADGE 4X', fill=(210, 40, 40))

    # Build reference and verify reference size + top/bottom edge mean fill.
    ref_img, y0, top_c, bot_c = build_outpaint_reference(src)
    assert ref_img.size == (TARGET_WIDTH, TARGET_HEIGHT)
    assert y0 == 240
    assert all(abs(top_c[c] - (242, 238, 232)[c]) <= 4 for c in range(3))
    assert all(abs(bot_c[c] - (242, 238, 232)[c]) <= 4 for c in range(3))

    # AI returns a matching 3:4 background (smooth seam) with a completely
    # different middle colour — pasting original must overwrite the middle 100%.
    ai_match = Image.new('RGB', (1086, 1448), (242, 238, 232))
    ImageDraw.Draw(ai_match).rectangle(
        [200, 300, 880, 1140], fill=(10, 200, 10)
    )
    final, geom = compose_outpaint_canvas(
        src, ai_match, source_size=(1440, 1440)
    )
    assert geom.placed_box == (0, 240, 1440, 1680)
    assert geom.seam_y == (240, 1680)
    assert final.crop(geom.placed_box).tobytes() == src.tobytes()
    assert geom.seam_color_step_max <= SEAM_VISIBLE_COLOR_STEP_THRESHOLD

    # Mismatched AI background colour must produce a high measured seam step.
    ai_clash = Image.new('RGB', (1086, 1448), (40, 40, 40))
    final_clash, geom_clash = compose_outpaint_canvas(
        src, ai_clash, source_size=(1440, 1440)
    )
    assert final_clash.crop(geom_clash.placed_box).tobytes() == src.tobytes()
    assert geom_clash.seam_color_step_max > SEAM_VISIBLE_COLOR_STEP_THRESHOLD
    assert (
        measure_seam_color_step(final_clash, 240)
        > SEAM_VISIBLE_COLOR_STEP_THRESHOLD
    )


async def test_generate_ai_outpaint_default_preserves_original_center_and_records_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    captured: dict = {}
    edge_bg = (242, 238, 232)
    ai_png = _make_ai_3_4_bytes(width=1086, height=1448, fill=edge_bg)

    async def _stub_generate_image(**kwargs):
        captured.update(kwargs)
        ref_path = Path(kwargs['task_dir']) / kwargs['reference_images'][0]
        with Image.open(ref_path) as ref_im:
            captured['ref_size'] = ref_im.size
            captured['ref_format'] = ref_im.format
        return ai_png

    monkeypatch.setattr(vision, 'generate_image', _stub_generate_image)

    src_bytes = _make_text_heavy_product_bytes(
        size=800, edge_bg=edge_bg, mid_color=(40, 110, 210)
    )
    out_dir = tmp_path / 'out'
    res = await generate_ai_3_4_image(
        src_bytes,
        '100000000001',
        2,
        title='Widget Pack',
        output_dir=out_dir,
        staging_dir=tmp_path / 'stage',
        ai_mode='outpaint',
    )

    # Verify Magpie contract via app.vision.generate_image & workbench default model.
    assert captured['provider'] == 'magpie'
    assert captured['aspect_ratio'] == DEFAULT_AI_ASPECT_RATIO == '3:4'
    assert captured['model'] == DEFAULT_WORKBENCH_AI_MODEL
    assert vision_models.MAGPIE_MODEL_IDS[0] == 'auto/MiniMax-Image'
    assert len(captured['reference_images']) == 1
    assert captured['ref_size'] == (1440, 1920)
    assert captured['ref_format'] == 'JPEG'
    assert not _path_exists(Path(captured['task_dir']))

    # Output dimensions, filename, and risk.
    assert res.filename == '1_100000000001_2_ai.jpg'
    assert res.filename != candidate_filename('100000000001', 2)
    assert res.output_path == out_dir / '1_100000000001_2_ai.jpg'
    assert res.output_path.is_file()
    assert (res.width, res.height) == (TARGET_WIDTH, TARGET_HEIGHT)
    assert (res.raw_ai_width, res.raw_ai_height) == (1086, 1448)
    assert res.generation_method is GenerationMethod.AI
    assert res.ai_mode is AIMode.OUTPAINT
    assert res.risk == RISK_TEXT_HEAVY

    geom = res.outpaint_geometry
    assert geom is not None
    assert geom.placed_box == (0, 240, 1440, 1680)
    assert geom.seam_y == (240, 1680)
    assert geom.seam_color_step_max <= SEAM_VISIBLE_COLOR_STEP_THRESHOLD

    # Saved JPEG center matches JPEG-encoded source byte-for-byte on 16x16 MCU grid.
    with Image.open(io.BytesIO(src_bytes)) as src_im:
        src_placed = scale_source_for_outpaint(src_im.convert('RGB'))
    ref_buf = io.BytesIO()
    src_placed.save(
        ref_buf,
        format='JPEG',
        quality=res.jpeg_quality,
        subsampling=0,
        optimize=True,
    )
    with (
        Image.open(res.output_path) as out_im,
        Image.open(io.BytesIO(ref_buf.getvalue())) as ref_sq,
    ):
        assert out_im.format == 'JPEG'
        assert out_im.size == (1440, 1920)
        out_center = out_im.convert('RGB').crop(geom.placed_box)
        assert out_center.tobytes() == ref_sq.convert('RGB').tobytes()
        diff = ImageChops.difference(out_center, src_placed)
        assert sum(ImageStat.Stat(diff).mean) / 3.0 < 1.0

    # generation_note records outpaint geometry, seam steps, and text analysis.
    note = json.loads(res.generation_note)
    assert note['generation_method'] == 'ai'
    assert note['ai_mode'] == 'outpaint'
    assert note['aspect_ratio'] == '3:4'
    assert note['model'] == DEFAULT_WORKBENCH_AI_MODEL
    assert note['seam_y'] == [240, 1680]
    assert 'seam_color_step_top' in note
    assert 'seam_color_step_bottom' in note
    assert len(note['text_analysis']['block_densities']) == 16


async def test_outpaint_flags_visible_seam_and_handles_non_square_source(
    tmp_path: Path,
):
    # Non-square landscape 1200x900 (>= 750 on both sides) scales to 1440x1080.
    wide = Image.new('RGB', (1200, 900), (250, 250, 250))
    ImageDraw.Draw(wide).rectangle([200, 150, 1000, 750], fill=(60, 120, 200))

    async def _clashing_ai(**_kwargs):
        # Dark background clashes with bright white edges -> visible_seam risk.
        return _make_ai_3_4_bytes(width=1086, height=1448, fill=(30, 30, 30))

    res = await generate_ai_3_4_image(
        _png_bytes(wide),
        'widget-006',
        1,
        output_dir=tmp_path / 'out_wide',
        ai_mode='outpaint',
        generate_image_fn=_clashing_ai,
    )
    geom = res.outpaint_geometry
    assert geom is not None
    assert geom.source_size == (1200, 900)
    assert geom.placed_size == (1440, 1080)
    assert geom.placed_box == (0, 420, 1440, 1500)
    assert geom.top_band_px == 420
    assert geom.bottom_band_px == 420
    assert geom.seam_y == (420, 1500)
    assert geom.seam_color_step_max > SEAM_VISIBLE_COLOR_STEP_THRESHOLD
    assert RISK_VISIBLE_SEAM in res.risk.split(',')


async def test_generate_ai_full_image_sends_full_source_and_marks_risk(
    tmp_path: Path,
):
    captured: dict = {}

    async def _stub(**kwargs):
        captured.update(kwargs)
        ref_path = Path(kwargs['task_dir']) / kwargs['reference_images'][0]
        with Image.open(ref_path) as im:
            captured['ref_size'] = im.size
        return _make_ai_3_4_bytes(width=900, height=1200)

    res = await generate_ai_3_4_image(
        _make_white_bg_product_bytes(size=800),
        'widget-006',
        1,
        title='Demo Widget',
        output_dir=tmp_path / 'out',
        model='gptfree-pool/gpt-image-2.6',
        ai_mode='full_image',
        generate_image_fn=_stub,
    )
    assert captured['ref_size'] == (800, 800)
    assert captured['aspect_ratio'] == '3:4'
    assert captured['model'] == 'gptfree-pool/gpt-image-2.6'
    assert captured['prompt'].startswith('Extend the background')
    assert res.ai_mode is AIMode.FULL_IMAGE
    assert res.risk == RISK_FULL_IMAGE_TEXT_DISTORTION
    assert res.outpaint_geometry is None
    assert res.output_path.is_file()


@pytest.mark.parametrize(
    ('error_or_bytes', 'expected_reason'),
    [
        (
            vision.VisionConfigError('magpie API key not configured'),
            AIGenerationFailureReason.MAGPIE_NOT_CONFIGURED,
        ),
        (
            httpx.ReadTimeout('gateway timed out'),
            AIGenerationFailureReason.AI_TIMEOUT,
        ),
        (
            TimeoutError('timed out'),
            AIGenerationFailureReason.AI_TIMEOUT,
        ),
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
        (
            _png_bytes(Image.new('RGB', (1024, 1024), (100, 120, 140))),
            AIGenerationFailureReason.AI_ASPECT_RATIO_MISMATCH,
        ),
        (
            _png_bytes(Image.new('RGB', (600, 800), (100, 120, 140))),
            AIGenerationFailureReason.AI_OUTPUT_TOO_SMALL,
        ),
        (
            b'not-a-valid-image-payload',
            AIGenerationFailureReason.AI_OUTPUT_CORRUPT,
        ),
        (
            b'',
            AIGenerationFailureReason.AI_OUTPUT_CORRUPT,
        ),
    ],
)
async def test_honest_typed_failures_write_no_candidate_file(
    tmp_path: Path,
    error_or_bytes: Exception | bytes,
    expected_reason: AIGenerationFailureReason,
):
    async def _stub(**_kwargs):
        if isinstance(error_or_bytes, Exception):
            raise error_or_bytes
        return error_or_bytes

    out_dir = tmp_path / 'fail_out'
    with pytest.raises(AIGenerationError) as exc_info:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(),
            'widget-006',
            1,
            output_dir=out_dir,
            generate_image_fn=_stub,
        )
    assert exc_info.value.reason is expected_reason
    assert not _path_exists(out_dir / '1_widget-006_1_ai.jpg')
    assert not _path_exists(out_dir / '1_widget-006_1.jpg')


async def test_source_below_750_repo_guard_model_check_and_size_limit(
    tmp_path: Path,
):
    white = _make_white_bg_product_bytes(size=800)

    async def _ok_stub(**_kwargs):
        return _make_ai_3_4_bytes(width=900, height=1200)

    # Source smaller than 750x750 fails with SOURCE_TOO_SMALL.
    with pytest.raises(AIGenerationError) as small_exc:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(size=600),
            'widget-006',
            1,
            output_dir=tmp_path / 'out_small',
            generate_image_fn=_ok_stub,
        )
    assert small_exc.value.reason is AIGenerationFailureReason.SOURCE_TOO_SMALL

    # Repo output_dir rejected.
    with pytest.raises(AIGenerationError) as repo_exc:
        await generate_ai_3_4_image(
            white,
            'widget-006',
            1,
            output_dir=_REPO_ROOT / 'app' / 'main_3_4',
            generate_image_fn=_ok_stub,
        )
    assert (
        repo_exc.value.reason
        is AIGenerationFailureReason.OUTPUT_DIR_INSIDE_REPO
    )

    # Kie catalog model rejected for Magpie.
    with pytest.raises(AIGenerationError) as model_exc:
        await generate_ai_3_4_image(
            white,
            'widget-006',
            1,
            output_dir=tmp_path / 'out',
            model='nano-banana-pro-2k',
            generate_image_fn=_ok_stub,
        )
    assert model_exc.value.reason is AIGenerationFailureReason.INVALID_REQUEST

    # Output size cap enforced honestly.
    with pytest.raises(AIGenerationError) as cap_exc:
        await generate_ai_3_4_image(
            white,
            'widget-006',
            1,
            output_dir=tmp_path / 'out_cap',
            max_bytes=128,
            generate_image_fn=_ok_stub,
        )
    assert cap_exc.value.reason is AIGenerationFailureReason.AI_OUTPUT_TOO_LARGE
    assert not _path_exists(tmp_path / 'out_cap' / '1_widget-006_1_ai.jpg')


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
    body = GenerateRequest(generation_method='ai', prompt_style='scene')
    kwargs = extract_generation_request_kwargs(body)
    opts = build_slot_options(**kwargs)

    assert kwargs['prompt_style'] == 'scene'
    assert opts is not None
    assert str(opts.prompt_style) == 'scene'


async def test_ratio_noncompliant_codex_model_refused_before_any_api_call(
    tmp_path,
):
    called = False

    async def _stub(**_kwargs):
        nonlocal called
        called = True
        return _make_ai_3_4_bytes()

    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            _make_white_bg_product_bytes(),
            'widget-006',
            1,
            output_dir=tmp_path / 'out',
            model='codex/gpt-image-2',
            generate_image_fn=_stub,
        )
    assert exc.value.reason is AIGenerationFailureReason.INVALID_REQUEST
    assert '1536x1024' in str(exc.value.detail)
    assert called is False


def test_workbench_generation_models_exclude_ratio_noncompliant_codex():
    ids = generation_model_ids()
    assert 'codex/gpt-image-2' not in ids
    assert 'gptfree-pool/gpt-image-2.6' in ids
    assert 'gptfree-pool/gpt-image-2.6-flare' in ids
    assert 'gptfree-pool/gpt-image-2.6-sunburst' in ids
    assert 'birdsun:gpt-image-2.5-sunburst' in ids
    assert 'nano:gemini-nano-banana-2.1' in ids


async def test_nano_prefixed_model_routes_to_nano_provider(tmp_path):
    captured: dict = {}

    async def _stub(**kwargs):
        captured.update(kwargs)
        return _make_ai_3_4_bytes()

    res = await generate_ai_3_4_image(
        _make_white_bg_product_bytes(),
        'widget-006',
        1,
        output_dir=tmp_path / 'out',
        model='nano:gemini-nano-banana-2.1',
        generate_image_fn=_stub,
    )
    assert captured['provider'] == 'nano'
    assert captured['model'] == 'gemini-nano-banana-2.1'
    assert res.model_used == 'gemini-nano-banana-2.1'
    assert res.output_path.is_file()


async def test_birdsun_prefixed_model_routes_to_birdsun_provider(tmp_path):
    captured: dict = {}

    async def _stub(**kwargs):
        captured.update(kwargs)
        return _make_ai_3_4_bytes()

    res = await generate_ai_3_4_image(
        _make_white_bg_product_bytes(),
        'widget-006',
        1,
        output_dir=tmp_path / 'out',
        model='birdsun:gpt-image-2.5-sunburst',
        generate_image_fn=_stub,
    )
    assert captured['provider'] == 'birdsun'
    assert captured['model'] == 'gpt-image-2.5-sunburst'
    assert res.model_used == 'gpt-image-2.5-sunburst'
    assert res.output_path.is_file()
