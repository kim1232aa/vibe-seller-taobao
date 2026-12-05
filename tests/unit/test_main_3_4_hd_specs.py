"""Offline tests for 1440x1920/1440x1440 targets, never-upscale, and HD requests."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
import io
import json
from pathlib import Path

import httpx
from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision, vision_magpie
from app.main_3_4 import ai_image_ops, review
from app.main_3_4.ai_generator import (
    AIGenerationError,
    AIGenerationFailureReason,
    generate_ai_3_4_image,
)
from app.main_3_4.ai_generator_prompts import TEXT_ANALYSIS_SIZE
from app.main_3_4.ai_orchestration import generate_candidates_with_ai
from app.main_3_4.generator import (
    DEFAULT_JPEG_QUALITY,
    FALLBACK_JPEG_QUALITY,
    MAX_OUTPUT_BYTES,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE, ImageAspect

pytestmark = pytest.mark.unit
FROZEN_NOW = datetime(2026, 11, 2, 8, 30, 0, tzinfo=UTC)


def _rich_bytes(size: tuple[int, int], fmt: str = 'PNG') -> bytes:
    w, h = size
    img = Image.new('RGB', (w, h), (242, 238, 232))
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [w // 5, h // 5, 4 * w // 5, 4 * h // 5], fill=(40, 110, 210)
    )
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


class _FakeFetcher:
    def __init__(self, mapping: dict[str, bytes]) -> None:
        self._mapping = mapping
        self.called_urls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.called_urls.append(url)
        return self._mapping[url]


def test_review_min_bounds_accept_legacy_750x1000_and_reject_below_floor():
    assert (review.MIN_WIDTH, review.MIN_HEIGHT) == (750, 1000)

    assert review.check_image_bytes(
        _rich_bytes((750, 1000), 'JPEG'), filename='legacy.jpg'
    ).ok
    assert review.check_image_bytes(
        _rich_bytes((1440, 1920), 'JPEG'), filename='hd.jpg'
    ).ok
    assert review.check_image_bytes(
        _rich_bytes((750, 750), 'JPEG'),
        filename='sq_min.jpg',
        expected_aspect=ImageAspect.SQUARE,
    ).ok
    assert review.check_image_bytes(
        _rich_bytes((1440, 1440), 'JPEG'),
        filename='sq_hd.jpg',
        expected_aspect=ImageAspect.SQUARE,
    ).ok

    below_w = review.check_image_bytes(
        _rich_bytes((749, 1000), 'JPEG'), filename='small_w.jpg'
    )
    assert not below_w.ok and 'undersized_image' in below_w.reasons

    below_h = review.check_image_bytes(
        _rich_bytes((750, 999), 'JPEG'), filename='small_h.jpg'
    )
    assert not below_h.ok and 'undersized_image' in below_h.reasons


async def test_never_upscales_1086x1448_upstream_render_and_reports_true_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Mandatory control: 1086x1448 (<1440x1920, >=750x1000) must never resize."""
    orig_resize = Image.Image.resize

    def _guard_resize(self, size, *args, **kwargs):
        if size != (TEXT_ANALYSIS_SIZE, TEXT_ANALYSIS_SIZE):
            pytest.fail(
                f'Image.resize must not be called for {self.size} -> {size}'
            )
        return orig_resize(self, size, *args, **kwargs)

    monkeypatch.setattr(Image.Image, 'resize', _guard_resize)
    upstream_png = _rich_bytes((1086, 1448), 'PNG')

    # Direct _finalize_ai_output_sync verification with resize completely forbidden
    direct_out = tmp_path / 'direct.jpg'
    path, raw_w, raw_h, _, _, _, _, out_w, out_h = (
        ai_image_ops._finalize_ai_output_sync(
            upstream_png,
            target_aspect='3:4',
            output_path=direct_out,
            slot_index=1,
            max_bytes=MAX_OUTPUT_BYTES,
            aspect_tolerance=DEFAULT_ASPECT_TOLERANCE,
        )
    )
    assert (raw_w, raw_h) == (1086, 1448)
    assert (out_w, out_h) == (1086, 1448)
    with Image.open(path) as saved_direct:
        assert saved_direct.size == (1086, 1448)

    async def _stub_gen(**_kwargs) -> bytes:
        return upstream_png

    async def _stub_brief(*_args, **_kwargs) -> str:
        return 'Keep product centered on a clean 3:4 studio frame.'

    res = await generate_ai_3_4_image(
        _rich_bytes((800, 800), 'PNG'),
        '100000000088',
        1,
        output_dir=tmp_path / 'out',
        staging_dir=tmp_path / 'stage',
        model='gptfree-pool/gpt-image-2.6',
        generate_image_fn=_stub_gen,
        brief_fn=_stub_brief,
    )
    assert (res.width, res.height) == (1086, 1448)
    assert (res.raw_ai_width, res.raw_ai_height) == (1086, 1448)
    note = json.loads(res.generation_note)
    assert note['output_size'] == [1086, 1448]
    assert note['raw_ai_size'] == [1086, 1448]
    with Image.open(res.output_path) as saved:
        assert saved.format == 'JPEG'
        assert saved.size == (1086, 1448)


@pytest.mark.parametrize(
    ('model', 'ratio', 'expected_size', 'expected_res'),
    [
        ('gptfree-pool/gpt-image-2.6', '3:4', '1440x1920', '2K'),
        ('gptfree-pool/gpt-image-2.6', '1:1', '1440x1440', '2K'),
        ('auto/MiniMax-Image', '3:4', '1440x1920', '2K'),
        ('example:doubao-seedream-5-0-lite-260128', '3:4', '1728x2304', '2K'),
        ('example:doubao-seedream-5-0-lite-260128', '1:1', '2048x2048', '2K'),
        ('doubao-seedream-5-0-lite-3k', '3:4', '2592x3456', '3K'),
        ('doubao_seedream_4_5', '3:4', '1728x2304', '2K'),
        ('doubao-seedream-4-5-4k', '3:4', '1728x2304', '2K'),
        ('doubao-seedream-4-5-4k', '1:1', '4096x4096', '4K'),
        ('seedream-5-pro', '1:1', '2048x2048', '2K'),
        ('seedream-5-pro-1k', '1:1', '1024x1024', '1K'),
        ('doubao-seedream-4-0-250828', '1:1', '2048x2048', '2K'),
        (
            'external:qwen/qwen-image-2.0-pro-2026-06-22',
            '3:4',
            '1728x2368',
            '2K',
        ),
        ('qwen-image-2.0', '1:1', '2048x2048', '2K'),
    ],
)
def test_magpie_requests_legal_hd_sizes_per_model_profile(
    model: str, ratio: str, expected_size: str, expected_res: str
):
    size, res_tier = vision_magpie._resolve_magpie_profile_size(ratio, model)
    assert size == expected_size
    assert res_tier == expected_res
    assert vision_magpie.magpie_size(ratio, model=model) == expected_size


def test_magpie_refuses_unsupported_ratio_for_known_restricted_models():
    for restricted in ('seedream-5-pro', 'doubao-seedream-4-0'):
        with pytest.raises(vision_magpie.RatioUnsupported):
            vision_magpie.magpie_size('3:4', model=restricted)


async def test_magpie_1k_tier_requests_1024x1024_and_never_upscales_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setenv('VISION_FAKE', '0')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://example.test')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-0000')
    captured: list[dict] = []
    # A new composition: a render that echoes the reference is refused.
    rendered = io.BytesIO()
    frame = Image.new('RGB', (1024, 1024), (242, 238, 232))
    ImageDraw.Draw(frame).rectangle([80, 520, 560, 940], fill=(40, 110, 210))
    frame.save(rendered, format='PNG')
    b64_1k = base64.b64encode(rendered.getvalue()).decode('ascii')

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode('utf-8')))
        return httpx.Response(200, json={'data': [{'b64_json': b64_1k}]})

    async def _stub_brief(*_args, **_kwargs) -> str:
        return 'Keep product centered on clean 1:1 studio frame.'

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        res = await generate_ai_3_4_image(
            _rich_bytes((800, 800), 'PNG'),
            '100000000066',
            1,
            output_dir=tmp_path / 'out',
            staging_dir=tmp_path / 'stage',
            target_aspect='1:1',
            model='seedream-5-pro-1k',
            brief_fn=_stub_brief,
            client=client,
        )

    assert len(captured) == 1
    assert captured[0]['size'] == '1024x1024'
    assert (res.width, res.height) == (1024, 1024)
    with Image.open(res.output_path) as saved:
        assert saved.size == (1024, 1024)


async def test_generate_ai_3_4_downshifts_quality_on_20mb_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    hd_png = _rich_bytes((1440, 1920), 'PNG')
    fallback_jpeg = _rich_bytes((1440, 1920), 'JPEG')

    def _fake_encode(canvas, *, quality: int, subsampling: int) -> bytes:
        if quality == DEFAULT_JPEG_QUALITY:
            return b'x' * (MAX_OUTPUT_BYTES + 1)
        return fallback_jpeg

    monkeypatch.setattr(ai_image_ops, '_encode_jpeg_bytes', _fake_encode)

    async def _stub_gen(**_kwargs) -> bytes:
        return hd_png

    async def _stub_brief(*_args, **_kwargs) -> str:
        return 'Keep product centered on a clean 3:4 studio frame.'

    res = await generate_ai_3_4_image(
        _rich_bytes((800, 800), 'PNG'),
        '100000000077',
        1,
        output_dir=tmp_path / 'out',
        staging_dir=tmp_path / 'stage',
        model='gptfree-pool/gpt-image-2.6',
        generate_image_fn=_stub_gen,
        brief_fn=_stub_brief,
    )
    assert (res.width, res.height) == (1440, 1920)
    assert res.jpeg_quality == FALLBACK_JPEG_QUALITY
    assert res.quality_downshifted is True
    assert res.encode_attempts == 2
    assert res.size_bytes == len(fallback_jpeg) <= MAX_OUTPUT_BYTES

    def _always_huge(canvas, *, quality: int, subsampling: int) -> bytes:
        return b'x' * (MAX_OUTPUT_BYTES + 1)

    monkeypatch.setattr(ai_image_ops, '_encode_jpeg_bytes', _always_huge)
    with pytest.raises(AIGenerationError) as exc:
        await generate_ai_3_4_image(
            _rich_bytes((800, 800), 'PNG'),
            '100000000078',
            1,
            output_dir=tmp_path / 'out_fail',
            staging_dir=tmp_path / 'stage_fail',
            model='gptfree-pool/gpt-image-2.6',
            generate_image_fn=_stub_gen,
            brief_fn=_stub_brief,
        )
    assert exc.value.reason is AIGenerationFailureReason.AI_OUTPUT_TOO_LARGE
    assert not (tmp_path / 'out_fail' / '1_100000000078_1_ai.jpg').exists()


async def test_orchestrator_reuses_legacy_750x1000_and_rejects_undersized(
    async_db_session: AsyncSession, tmp_path: Path
):
    db = async_db_session
    store = Store(
        name='acme-legacy-reuse',
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(['taobao']),
        countries=json.dumps(['CN']),
        platform_countries='{}',
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)

    urls = [
        'https://img.example.test/leg_1.png',
        'https://img.example.test/leg_2.png',
    ]
    out_dir = tmp_path / 'legacy_reuse'
    out_dir.mkdir(parents=True, exist_ok=True)
    item = Main34Item(
        store_id=store.id,
        item_id='100000000099',
        title='Legacy Compat Item',
        source_images=json.dumps(urls),
        current_3_4_images='[]',
        status=WorkbenchItemStatus.GENERATING.value,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)

    legacy_path = out_dir / '1_100000000099_1_ai.jpg'
    legacy_path.write_bytes(_rich_bytes((750, 1000), 'JPEG'))
    undersized_path = out_dir / '1_100000000099_2_ai.jpg'
    undersized_path.write_bytes(_rich_bytes((600, 800), 'JPEG'))

    for idx, (path, url) in enumerate(
        [(legacy_path, urls[0]), (undersized_path, urls[1])], start=1
    ):
        db.add(
            Main34Candidate(
                workbench_item_id=item.id,
                store_id=store.id,
                item_id=item.item_id,
                slot_index=idx,
                image_path=str(path),
                prompt_version='v1',
                model='gptfree-pool/gpt-image-2.6',
                generation_method='ai',
                reference_images=json.dumps([url]),
                created_at=FROZEN_NOW.isoformat(),
            )
        )
    await db.commit()

    async def _stub_gen(**_kwargs) -> bytes:
        return _rich_bytes((1440, 1920), 'PNG')

    async def _stub_brief(*_args, **_kwargs) -> str:
        return 'Recompose into clean 3:4 studio shot.'

    fetcher = _FakeFetcher({urls[1]: _rich_bytes((800, 800), 'PNG')})
    wrapped = await generate_candidates_with_ai(
        db,
        store.id,
        item.item_id,
        fetcher=fetcher,
        output_dir=out_dir,
        clock=lambda: FROZEN_NOW,
        ai_generate_fn=_stub_gen,
        brief_fn=_stub_brief,
    )
    res = wrapped.result
    assert res.status is WorkbenchItemStatus.AI_REVIEWING
    assert fetcher.called_urls == [urls[1]]
    assert [
        (c.slot_index, c.reused_existing, c.width, c.height)
        for c in res.candidates
    ] == [
        (1, True, 750, 1000),
        (2, False, 1440, 1920),
    ]
