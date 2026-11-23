"""Offline unit tests for AI 3:4 main-image generation and text-density guard."""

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
from PIL import Image, ImageDraw
import pytest

from app import vision, vision_models
from app.main_3_4 import ai_generator, ai_generator_prompts
from app.main_3_4.ai_generator import (
    AI_QC_CHECK_MAP,
    DEFAULT_AI_ASPECT_RATIO,
    DEFAULT_BOTTOM_BAND_RATIO,
    DEFAULT_TOP_BAND_RATIO,
    RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_NONE,
    RISK_TEXT_HEAVY,
    AIGenerationError,
    AIGenerationFailureReason,
    AIMode,
    GenerationMethod,
    ai_candidate_filename,
    ai_review_extra_instructions,
    build_ai_generation_prompt,
    build_slot_options,
    detect_text_heavy,
    generate_ai_3_4_image,
    resolve_slot_method,
)
from app.main_3_4.generator import (
    TARGET_HEIGHT,
    TARGET_WIDTH,
    candidate_filename,
)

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
    top_bg: tuple[int, int, int] = (230, 50, 50),
    mid_color: tuple[int, int, int] = (40, 110, 210),
    bot_bg: tuple[int, int, int] = (40, 175, 70),
) -> bytes:
    img = Image.new('RGB', (size, size), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    top_h = round(size * DEFAULT_TOP_BAND_RATIO)
    bot_h = round(size * DEFAULT_BOTTOM_BAND_RATIO)
    draw.rectangle([0, 0, size, top_h], fill=top_bg)
    draw.rectangle([0, size - bot_h, size, size], fill=bot_bg)
    draw.rectangle(
        [160, top_h + 40, size - 160, size - bot_h - 40], fill=mid_color
    )
    for y in range(14, top_h - 10, 16):
        draw.text(
            (16, y),
            'PROMO 4 PACK COTTON AAA SALE NEW HOT DEAL LIMITED OFFER 100% PURE COTTON SOFT FIT EXTRA',
            fill=(255, 255, 255),
        )
    for y in range(size - bot_h + 10, size - 16, 16):
        draw.text(
            (16, y),
            'LIMITED OFFER BUY 3 GET 1 FREE QUALITY ASSURANCE TOP RATED FACTORY DIRECT FAST SHIP NOW',
            fill=(255, 255, 255),
        )
    return _png_bytes(img)


def _make_ai_3_4_bytes(
    *,
    width: int = 1086,
    height: int = 1448,
    fill: tuple[int, int, int] = (180, 140, 220),
) -> bytes:
    img = Image.new('RGB', (width, height), fill)
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [width // 4, height // 4, 3 * width // 4, 3 * height // 4],
        fill=(90, 60, 170),
    )
    return _png_bytes(img)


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

    # Default when omitted is extend.
    d_default = resolve_slot_method(1, heavy, opts=None)
    assert d_default.effective_method is GenerationMethod.EXTEND
    assert d_default.risk == RISK_NONE

    # Item-level 'ai' honors 'ai' even on text-heavy slots and annotates risk.
    opts_item_ai = build_slot_options(generation_method='ai')
    d_heavy_crop = resolve_slot_method(1, heavy, opts=opts_item_ai)
    assert d_heavy_crop.effective_method is GenerationMethod.AI
    assert d_heavy_crop.ai_mode is AIMode.CROP_RECOMPOSITE
    assert d_heavy_crop.risk == RISK_TEXT_HEAVY

    d_white_crop = resolve_slot_method(2, white, opts=opts_item_ai)
    assert d_white_crop.effective_method is GenerationMethod.AI
    assert d_white_crop.risk == RISK_NONE

    # full_image adds full_image_text_distortion risk.
    opts_full = build_slot_options(generation_method='ai', ai_mode='full_image')
    assert resolve_slot_method(1, white, opts=opts_full).risk == (
        RISK_FULL_IMAGE_TEXT_DISTORTION
    )
    assert resolve_slot_method(1, heavy, opts=opts_full).risk == (
        f'{RISK_TEXT_HEAVY},{RISK_FULL_IMAGE_TEXT_DISTORTION}'
    )


def test_prompts_and_qc_mapping_cover_required_constraints():
    crop_prompt = build_ai_generation_prompt(
        'Acme Cotton Briefs', 2, ai_mode='crop_recomposite'
    )
    assert '3:4' in crop_prompt
    assert '第 2 张' in crop_prompt
    assert '不许改变商品本身' in crop_prompt
    assert '禁止出现任何文字' in crop_prompt
    assert '禁止乱码' in crop_prompt

    full_prompt = build_ai_generation_prompt(
        'Acme Cotton Briefs', 3, ai_mode='full_image'
    )
    assert '3:4' in full_prompt
    assert '逐字保留' in full_prompt
    assert (
        '中文' in full_prompt
        and '数字' in full_prompt
        and '英文' in full_prompt
    )
    assert '不许改商品本身' in full_prompt
    assert '卖点' in full_prompt and '价格' in full_prompt
    assert '促销语' in full_prompt and '品牌' in full_prompt

    extra = ai_review_extra_instructions('{"seam_y":[259,1603]}')
    assert '无乱码' in extra and 'text_matches_original' in extra
    assert '货对版' in extra and 'same_product' in extra
    assert '无变形' in extra and 'no_artifacts' in extra
    assert '新增' in extra and '接缝' in extra
    assert 'seam_y' in extra
    assert set(AI_QC_CHECK_MAP) >= {'货对版', '无乱码', '无变形'}


async def test_generate_ai_crop_recomposite_passes_middle_crop_and_pastes_bands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    captured: dict = {}
    ai_fill = (175, 130, 225)
    ai_png = _make_ai_3_4_bytes(width=1086, height=1448, fill=ai_fill)

    async def _stub_generate_image(**kwargs):
        captured.update(kwargs)
        ref_path = Path(kwargs['task_dir']) / kwargs['reference_images'][0]
        with Image.open(ref_path) as ref_im:
            captured['ref_size'] = ref_im.size
            captured['ref_center_rgb'] = ref_im.convert('RGB').getpixel((
                ref_im.width // 2,
                ref_im.height // 2,
            ))
        return ai_png

    monkeypatch.setattr(vision, 'generate_image', _stub_generate_image)

    src_bytes = _make_text_heavy_product_bytes(
        size=800,
        top_bg=(220, 40, 40),
        mid_color=(40, 110, 210),
        bot_bg=(40, 175, 70),
    )
    out_dir = tmp_path / 'out'
    res = await generate_ai_3_4_image(
        src_bytes,
        '100000000001',
        2,
        title='Widget Pack',
        output_dir=out_dir,
        staging_dir=tmp_path / 'stage',
    )

    # Verify Magpie contract via app.vision.generate_image.
    assert captured['provider'] == 'magpie'
    assert captured['aspect_ratio'] == DEFAULT_AI_ASPECT_RATIO == '3:4'
    assert captured['model'] == vision_models.MAGPIE_MODEL_IDS[0]
    assert len(captured['reference_images']) == 1
    expected_mid_h = 800 - round(800 * 0.18) - round(800 * 0.22)
    assert captured['ref_size'] == (800, expected_mid_h)
    assert captured['ref_center_rgb'] == (40, 110, 210)

    # Temp task_dir cleaned up after completion.
    def _exists(p: Path) -> bool:
        return p.exists()

    assert not _exists(Path(captured['task_dir']))

    # Verify output path, dimensions, and non-colliding filename.
    assert res.filename == '1_100000000001_2_ai.jpg'
    assert res.filename != candidate_filename('100000000001', 2)
    assert res.output_path == out_dir / '1_100000000001_2_ai.jpg'
    assert res.output_path.is_file()
    assert (res.width, res.height) == (TARGET_WIDTH, TARGET_HEIGHT)
    assert (res.raw_ai_width, res.raw_ai_height) == (1086, 1448)
    assert res.generation_method is GenerationMethod.AI
    assert res.ai_mode is AIMode.CROP_RECOMPOSITE
    assert res.risk == RISK_TEXT_HEAVY

    # Verify original top/bottom bands were hard-pasted onto 1440x1920 canvas.
    geom = res.recomposite_geometry
    assert geom is not None
    assert geom.top_band_ratio == DEFAULT_TOP_BAND_RATIO
    assert geom.bottom_band_ratio == DEFAULT_BOTTOM_BAND_RATIO
    assert geom.top_paste_box is not None
    assert geom.bottom_paste_box is not None
    assert len(geom.seam_y) == 2

    with Image.open(res.output_path) as out_im:
        assert out_im.format == 'JPEG'
        assert out_im.size == (1440, 1920)
        rgb = out_im.convert('RGB')
        # Top-right corner of top band stays red from original top band.
        top_px = rgb.getpixel((1380, 10))
        assert top_px[0] > 180 and top_px[1] < 80
        # Bottom-right corner of bottom band stays green from original band.
        bot_px = rgb.getpixel((1380, 1910))
        assert bot_px[1] > 140 and bot_px[0] < 80
        # Middle band comes from AI output (purple/lavender), not original blue.
        mid_px = rgb.getpixel((20, 960))
        assert mid_px[0] > 140 and mid_px[2] > 180

    # Verify generation_note transparently records thresholds, blocks, and seams.
    note = json.loads(res.generation_note)
    assert note['generation_method'] == 'ai'
    assert note['ai_mode'] == 'crop_recomposite'
    assert note['aspect_ratio'] == '3:4'
    assert note['model'] == vision_models.MAGPIE_MODEL_IDS[0]
    assert note['risk'] == RISK_TEXT_HEAVY
    assert len(note['text_analysis']['block_densities']) == 16
    assert note['recomposite']['seam_y'] == list(geom.seam_y)
    assert note['recomposite']['top_paste_box'] == list(geom.top_paste_box)
    assert note['recomposite']['bottom_paste_box'] == list(
        geom.bottom_paste_box
    )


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
        _make_white_bg_product_bytes(size=600),
        'widget-006',
        1,
        title='Demo Widget',
        output_dir=tmp_path / 'out',
        model='gptfree-pool/gpt-image-2.6',
        ai_mode='full_image',
        generate_image_fn=_stub,
    )
    assert captured['ref_size'] == (600, 600)
    assert captured['aspect_ratio'] == '3:4'
    assert captured['model'] == 'gptfree-pool/gpt-image-2.6'
    assert '逐字保留' in captured['prompt']
    assert res.ai_mode is AIMode.FULL_IMAGE
    assert res.risk == RISK_FULL_IMAGE_TEXT_DISTORTION
    assert res.recomposite_geometry is None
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
    assert not (out_dir / '1_widget-006_1_ai.jpg').exists()
    assert not (out_dir / '1_widget-006_1.jpg').exists()


async def test_invalid_inputs_repo_guard_and_size_limit(tmp_path: Path):
    white = _make_white_bg_product_bytes()

    async def _ok_stub(**_kwargs):
        return _make_ai_3_4_bytes(width=900, height=1200)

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

    # Invalid crop ratios rejected.
    with pytest.raises(AIGenerationError) as ratio_exc:
        await generate_ai_3_4_image(
            white,
            'widget-006',
            1,
            output_dir=tmp_path / 'out',
            top_band_ratio=0.5,
            generate_image_fn=_ok_stub,
        )
    assert ratio_exc.value.reason is AIGenerationFailureReason.INVALID_REQUEST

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
    assert not (tmp_path / 'out_cap' / '1_widget-006_1_ai.jpg').exists()


def test_filename_uniqueness_and_module_hygiene():
    for slot in range(1, 6):
        ext_name = candidate_filename('100000000001', slot)
        ai_name = ai_candidate_filename('100000000001', slot)
        assert ext_name == f'1_100000000001_{slot}.jpg'
        assert ai_name == f'1_100000000001_{slot}_ai.jpg'
        assert ext_name != ai_name

    drive_re = re.compile(r'(?:^|[\s\'"])[A-Za-z]:(?:\\|/(?!/))')
    exe_re = re.compile(r'[A-Za-z0-9_-]+\.exe\b', re.IGNORECASE)
    os_path_tok = 'os.' + 'path'
    for mod in (ai_generator, ai_generator_prompts):
        path = Path(mod.__file__)
        text = path.read_text(encoding='utf-8')
        assert len(text.splitlines()) <= 800, f'{path} exceeded 800 lines'
        assert os_path_tok not in text
        assert not drive_re.search(text)
        assert not exe_re.search(text)
