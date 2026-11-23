"""Offline unit tests for per-slot AI orchestration, coexistence, and review."""

from __future__ import annotations

from datetime import UTC, datetime
import io
import json
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import orchestrator
from app.main_3_4.ai_generator import (
    RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_NONE,
    RISK_TEXT_HEAVY,
)
from app.main_3_4.orchestrator import (
    OrchestrationError,
    OrchestrationFailureReason,
    generate_candidates_for_item,
)
from app.main_3_4.review import (
    AIReviewVerdict as AV,
    VisionCheckItem,
    VisionReviewInput,
    VisionReviewOutcome,
    run_ai_review,
)
from app.main_3_4.schemas import CandidateOut, GenerateRequest, RetryRequest
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_2,
    FakeFetcher,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit
FROZEN_NOW = datetime(2026, 11, 2, 10, 0, 0, tzinfo=UTC)


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _white_square(
    size: int = 800, color: tuple[int, int, int] = (200, 160, 175)
) -> bytes:
    img = Image.new('RGB', (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    m = size // 4
    draw.rectangle([m, m, size - m, size - m], fill=color)
    return _png_bytes(img)


def _text_heavy_square(
    size: int = 800, mid_color: tuple[int, int, int] = (50, 120, 210)
) -> bytes:
    img = Image.new('RGB', (size, size), (245, 245, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, size, 144], fill=(220, 45, 45))
    draw.rectangle([0, size - 176, size, size], fill=(45, 170, 75))
    draw.rectangle([160, 180, size - 160, size - 210], fill=mid_color)
    for y in range(10, 134, 16):
        draw.text(
            (16, y),
            'PROMO 4 PACK COTTON AAA QUALITY SALE NEW HOT DEAL LIMITED OFFER 100% PURE COTTON SOFT FIT',
            fill=(255, 255, 255),
        )
    for y in range(size - 166, size - 12, 16):
        draw.text(
            (16, y),
            'BUY 3 GET 1 FREE LIMITED OFFER HOT DEAL QUALITY ASSURANCE FACTORY DIRECT FAST SHIPPING NOW',
            fill=(255, 255, 255),
        )
    return _png_bytes(img)


def _ai_portrait(
    w: int = 1086, h: int = 1448, fill: tuple[int, int, int] = (170, 135, 220)
) -> bytes:
    img = Image.new('RGB', (w, h), fill)
    draw = ImageDraw.Draw(img)
    draw.rectangle([w // 4, h // 4, 3 * w // 4, 3 * h // 4], fill=(95, 65, 165))
    return _png_bytes(img)


async def test_per_slot_mixed_extend_and_ai_preserves_index_and_metadata(
    async_db_session: AsyncSession, tmp_path: Path
):
    store = await mk_store(async_db_session, name='acme-mixed')
    urls = [f'{CDN_BASE}/mix_{i}.png' for i in range(1, 4)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        urls[0]: _text_heavy_square(mid_color=(210, 60, 60)),
        urls[1]: _text_heavy_square(mid_color=(40, 110, 210)),
        urls[2]: _white_square(color=(45, 175, 90)),
    })

    ai_calls: list[dict[str, Any]] = []

    async def _stub_ai(**kwargs):
        ref_path = Path(kwargs['task_dir']) / kwargs['reference_images'][0]
        with Image.open(ref_path) as ref_im:
            center = ref_im.convert('RGB').getpixel((
                ref_im.width // 2,
                ref_im.height // 2,
            ))
            size = ref_im.size
        ai_calls.append({
            'aspect_ratio': kwargs['aspect_ratio'],
            'provider': kwargs['provider'],
            'model': kwargs['model'],
            'ref_size': size,
            'ref_center': center,
            'prompt': kwargs['prompt'],
        })
        return _ai_portrait()

    out_dir = tmp_path / 'mixed_out'
    res = await generate_candidates_for_item(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=out_dir,
        clock=lambda: FROZEN_NOW,
        generation_methods={'1': 'extend', '2': 'ai', '3': 'ai'},
        ai_modes={'2': 'crop_recomposite', '3': 'full_image'},
        ai_model='gptfree-pool/gpt-image-2.6',
        ai_generate_fn=_stub_ai,
    )

    assert res.status is WorkbenchItemStatus.AI_REVIEWING
    assert res.produced_count == 3
    assert res.is_complete is True
    assert len(ai_calls) == 2

    # Slot 2 got source[1] (blue middle, cropped), Slot 3 got source[2] (green center, full).
    assert ai_calls[0]['aspect_ratio'] == '3:4'
    assert ai_calls[0]['provider'] == 'magpie'
    assert ai_calls[0]['model'] == 'gptfree-pool/gpt-image-2.6'
    assert ai_calls[0]['ref_center'] == (40, 110, 210)
    assert ai_calls[0]['ref_size'][1] < 800

    assert ai_calls[1]['aspect_ratio'] == '3:4'
    assert ai_calls[1]['ref_center'] == (45, 175, 90)
    assert ai_calls[1]['ref_size'] == (800, 800)
    assert '逐字保留' in ai_calls[1]['prompt']

    c1, c2, c3 = res.candidates
    assert c1.filename == f'1_{ITEM_1}_1.jpg'
    assert c1.generation_method == 'extend'
    assert c1.model_used is None
    assert c1.risk == RISK_NONE

    assert c2.filename == f'1_{ITEM_1}_2_ai.jpg'
    assert c2.generation_method == 'ai'
    assert c2.model_used == 'gptfree-pool/gpt-image-2.6'
    assert c2.risk == RISK_TEXT_HEAVY
    n2 = json.loads(c2.generation_note)
    assert n2['ai_mode'] == 'crop_recomposite'
    assert n2['text_analysis']['is_text_heavy'] is True
    assert len(n2['text_analysis']['block_densities']) == 16
    assert 'seam_y' in n2['recomposite']

    assert c3.filename == f'1_{ITEM_1}_3_ai.jpg'
    assert c3.generation_method == 'ai'
    assert c3.risk == RISK_FULL_IMAGE_TEXT_DISTORTION

    rows = list(
        (
            await async_db_session.scalars(
                select(Main34Candidate).where(Main34Candidate.item_id == ITEM_1)
            )
        ).all()
    )
    by_name = {Path(r.image_path).name: r for r in rows}
    assert by_name[f'1_{ITEM_1}_1.jpg'].model == ''
    assert by_name[f'1_{ITEM_1}_2_ai.jpg'].model == 'gptfree-pool/gpt-image-2.6'
    assert by_name[f'1_{ITEM_1}_3_ai.jpg'].model == 'gptfree-pool/gpt-image-2.6'


async def test_item_level_ai_never_silently_downgrades_text_heavy_slot(
    async_db_session: AsyncSession, tmp_path: Path
):
    store = await mk_store(async_db_session, name='acme-all-ai')
    urls = [f'{CDN_BASE}/allai_1.png', f'{CDN_BASE}/allai_2.png']
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        urls[0]: _text_heavy_square(),
        urls[1]: _white_square(),
    })
    called = 0

    async def _stub_ai(**_kwargs):
        nonlocal called
        called += 1
        return _ai_portrait()

    res = await generate_candidates_for_item(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=tmp_path / 'all_ai',
        clock=lambda: FROZEN_NOW,
        generation_method='ai',
        ai_generate_fn=_stub_ai,
    )
    assert called == 2
    assert [c.generation_method for c in res.candidates] == ['ai', 'ai']
    assert [c.filename for c in res.candidates] == [
        f'1_{ITEM_1}_1_ai.jpg',
        f'1_{ITEM_1}_2_ai.jpg',
    ]
    assert res.candidates[0].risk == RISK_TEXT_HEAVY
    assert res.candidates[1].risk == RISK_NONE


async def test_ai_partial_and_total_failures_stay_honest_without_extend_faking(
    async_db_session: AsyncSession, tmp_path: Path
):
    store = await mk_store(async_db_session, name='acme-honest')
    urls = [f'{CDN_BASE}/h_{i}.png' for i in range(1, 4)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({url: _white_square() for url in urls})
    outcomes: list[bytes | Exception] = [
        _ai_portrait(),
        httpx.ReadTimeout('slow magpie'),
        _png_bytes(Image.new('RGB', (1024, 1024), (80, 90, 100))),
    ]
    idx = 0

    async def _stub_ai(**_kwargs):
        nonlocal idx
        val = outcomes[idx]
        idx += 1
        if isinstance(val, Exception):
            raise val
        return val

    out_dir = tmp_path / 'honest_partial'
    res = await generate_candidates_for_item(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=out_dir,
        clock=lambda: FROZEN_NOW,
        generation_method='ai',
        ai_generate_fn=_stub_ai,
    )
    assert res.produced_count == 1
    assert res.partial_success is True
    assert res.is_complete is False
    assert [c.slot_index for c in res.candidates] == [1]
    assert res.failed_slots == (2, 3)
    assert [f.reason for f in res.failures] == [
        OrchestrationFailureReason.AI_TIMEOUT,
        OrchestrationFailureReason.AI_ASPECT_RATIO_MISMATCH,
    ]
    # Failed slots must NOT produce either AI or extend files.
    assert (out_dir / f'1_{ITEM_1}_1_ai.jpg').is_file()
    for bad_slot in (2, 3):
        assert not (out_dir / f'1_{ITEM_1}_{bad_slot}_ai.jpg').exists()
        assert not (out_dir / f'1_{ITEM_1}_{bad_slot}.jpg').exists()

    # All-AI failure (unconfigured Magpie) fails item honestly with 0 candidates.
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_2,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[urls[0]],
    )
    with pytest.raises(OrchestrationError) as exc_info:
        await generate_candidates_for_item(
            async_db_session,
            store.id,
            ITEM_2,
            fetcher=fetcher,
            output_dir=tmp_path / 'no_key',
            clock=lambda: FROZEN_NOW,
            generation_method='ai',
        )
    assert exc_info.value.reason is OrchestrationFailureReason.NO_USABLE_IMAGES
    assert exc_info.value.failed_slots[0].reason is (
        OrchestrationFailureReason.MAGPIE_NOT_CONFIGURED
    )
    assert not (tmp_path / 'no_key').exists()


async def test_extend_and_ai_candidates_coexist_without_overwriting(
    async_db_session: AsyncSession, tmp_path: Path
):
    store = await mk_store(async_db_session, name='acme-coexist')
    url = f'{CDN_BASE}/coexist_1.png'
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: _white_square()})
    out_dir = tmp_path / 'coexist'

    ext_res = await generate_candidates_for_item(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=out_dir,
        clock=lambda: FROZEN_NOW,
    )
    ext_path = ext_res.candidates[0].image_path
    ext_bytes = ext_path.read_bytes()

    # Simulate human reject then retry in AI mode.
    cand_row = (
        await async_db_session.scalars(
            select(Main34Candidate).where(Main34Candidate.item_id == ITEM_1)
        )
    ).one()
    cand_row.human_review = json.dumps({'decision': 'reject'})
    item.status = WorkbenchItemStatus.HUMAN_REJECTED.value
    await async_db_session.commit()

    async def _stub_ai(**_kwargs):
        return _ai_portrait()

    later = datetime(2026, 11, 2, 10, 5, 0, tzinfo=UTC)
    ai_res = await generate_candidates_for_item(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=out_dir,
        clock=lambda: later,
        allow_retry=True,
        generation_method='ai',
        ai_generate_fn=_stub_ai,
    )
    ai_path = ai_res.candidates[0].image_path
    assert ai_path.name == f'1_{ITEM_1}_1_ai.jpg'
    assert ext_path.name == f'1_{ITEM_1}_1.jpg'
    assert ext_path.is_file() and ai_path.is_file()
    assert ext_path.read_bytes() == ext_bytes
    assert ai_path.read_bytes() != ext_bytes

    all_rows = list(
        (
            await async_db_session.scalars(
                select(Main34Candidate).where(Main34Candidate.item_id == ITEM_1)
            )
        ).all()
    )
    assert len(all_rows) == 2


async def test_api_generate_retry_and_ai_review_forward_method_and_strict_check(
    authenticated_client, async_db_session, ws_dir
):
    store = await mk_store(async_db_session, name='acme-api')
    url = f'{CDN_BASE}/api_1.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: _white_square()})
    orch_calls: list[dict[str, Any]] = []
    seen_reviews: list[VisionReviewInput] = []

    async def _stub_ai(**_kwargs):
        return _ai_portrait()

    async def _spy_orchestrate(db, store_id, item_id, **kwargs):
        orch_calls.append(dict(kwargs))
        return await orchestrator.generate_candidates_for_item(
            db, store_id, item_id, ai_generate_fn=_stub_ai, **kwargs
        )

    class _CapturingReviewer:
        supports_image_input = True
        model = 'stub-vision'

        def __init__(self, outcomes: list[VisionReviewOutcome]):
            self._outcomes = list(outcomes)

        async def inspect(self, review_input: VisionReviewInput):
            seen_reviews.append(review_input)
            return self._outcomes[
                min(len(seen_reviews) - 1, len(self._outcomes) - 1)
            ]

    reviewer = _CapturingReviewer([
        VisionReviewOutcome(verdict=AV.REJECT, reasons=('garbled text',)),
        VisionReviewOutcome(
            verdict=AV.PASS,
            checks=(VisionCheckItem(key='text_matches_original', passed=True),),
        ),
    ])

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_candidate_generator=lambda: _spy_orchestrate,
        get_vision_reviewer=lambda: reviewer,
    ):
        # 1. Generate with per-slot AI selection via HTTP body.
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate',
            json={
                'generation_methods': {'1': 'ai'},
                'ai_modes': {'1': 'crop_recomposite'},
                'top_band_ratio': 0.2,
                'bottom_band_ratio': 0.2,
            },
        )
        assert gen.status_code == 200
        assert orch_calls[0]['generation_methods'] == {'1': 'ai'}
        assert orch_calls[0]['ai_modes'] == {'1': 'crop_recomposite'}
        assert orch_calls[0]['top_band_ratio'] == 0.2
        assert gen.json()['latest_candidate']['image_path'].endswith(
            '_1_ai.jpg'
        )

        # 2. AI review passes strict_text_check=True + original reference image;
        #    on rejection with auto_retry=True, falls back to extend (not AI loop).
        rev1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert rev1.status_code == 200
        assert rev1.json()['auto_retried'] is True
        assert seen_reviews[0].generation_method == 'ai'
        assert seen_reviews[0].strict_text_check is True
        assert seen_reviews[0].reference_images == (url,)
        # Auto-retry switched to extend fallback per upstream QC policy.
        assert orch_calls[1]['generation_method'] == 'extend'
        assert rev1.json()['item']['latest_candidate']['image_path'].endswith(
            f'1_{ITEM_1}_1.jpg'
        )

        # 3. Review on the extend fallback passes strict_text_check=False.
        rev2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
        assert rev2.status_code == 200
        assert seen_reviews[1].generation_method == 'extend'
        assert seen_reviews[1].strict_text_check is False

        # 4. Human reject then explicit /retry with generation_method='ai'.
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
            json={'decision': 'reject', 'note': 'try ai'},
        )
        ret = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={'generation_method': 'ai', 'ai_mode': 'full_image'},
        )
        assert ret.status_code == 200
        assert orch_calls[2]['generation_method'] == 'ai'
        assert orch_calls[2]['ai_mode'] == 'full_image'


async def test_run_ai_review_and_schemas_surface_generation_fields(
    tmp_path: Path,
):
    img = tmp_path / 'cand.jpg'
    Image.new('RGB', (1440, 1920), (120, 140, 160)).save(img, format='JPEG')
    # Add non-uniform pixels so blank check passes.
    im = Image.new('RGB', (1440, 1920), (245, 245, 245))
    ImageDraw.Draw(im).rectangle([200, 300, 1200, 1600], fill=(40, 90, 180))
    im.save(img, format='JPEG')

    captured: list[VisionReviewInput] = []

    class _Spy:
        supports_image_input = True
        model = 'stub'

        async def inspect(self, vin: VisionReviewInput):
            captured.append(vin)
            return VisionReviewOutcome(verdict=AV.PASS)

    await run_ai_review(
        img,
        item_id=ITEM_1,
        title='Demo',
        reference_images=(f'{CDN_BASE}/orig.png',),
        reviewer=_Spy(),
        slot_index=2,
        generation_method='ai',
    )
    assert captured[0].slot_index == 2
    assert captured[0].generation_method == 'ai'
    assert captured[0].strict_text_check is True
    assert captured[0].reference_images == (f'{CDN_BASE}/orig.png',)

    assert GenerateRequest().generation_method is None
    assert RetryRequest().generation_methods is None
    out = CandidateOut(
        candidate_id='c1',
        item_id=ITEM_1,
        task_id=None,
        image_path=str(img),
        prompt_version='v1',
        model='auto/MiniMax-Image',
        generation_method='ai',
        generation_note='{"aspect_ratio":"3:4"}',
        risk=RISK_TEXT_HEAVY,
        reference_images=[f'{CDN_BASE}/orig.png'],
        ai_review=None,
        human_review=None,
        download_url='/dl',
        created_at=FROZEN_NOW.isoformat(),
    )
    assert out.generation_method == 'ai'
    assert out.model == 'auto/MiniMax-Image'
    assert out.risk == RISK_TEXT_HEAVY
    assert '3:4' in out.generation_note
