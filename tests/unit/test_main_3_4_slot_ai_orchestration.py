"""Offline unit tests for per-slot AI orchestration, retry memory, and review."""

from __future__ import annotations

from datetime import UTC, datetime
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import orchestrator
from app.main_3_4.ai_generator import (
    RISK_FULL_IMAGE_TEXT_DISTORTION,
    RISK_TEXT_HEAVY,
    AIGenerationFailureReason,
    AIMode,
)
from app.main_3_4.ai_orchestration import (
    build_ai_review_kwargs,
    generate_candidates_with_ai,
    merge_retry_generation_kwargs,
)
from app.main_3_4.orchestrator import (
    OrchestrationError,
    OrchestrationFailureReason,
)
from app.main_3_4.review import (
    AIReviewResult,
    AIReviewVerdict as AV,
    DeterministicCheckResult,
    VisionCheckItem,
    VisionReviewOutcome,
)
from app.main_3_4.schemas import CandidateOut, GenerateRequest, RetryRequest
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate
from app.routers import main_3_4_actions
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
    size: int = 800,
    edge_bg: tuple[int, int, int] = (242, 238, 232),
    mid_color: tuple[int, int, int] = (50, 120, 210),
) -> bytes:
    img = Image.new('RGB', (size, size), edge_bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([160, 180, size - 160, size - 200], fill=mid_color)
    for y in range(20, 140, 16):
        draw.text(
            (16, y),
            'PROMO 4 PACK COTTON AAA QUALITY SALE NEW HOT DEAL LIMITED OFFER 100% PURE COTTON SOFT FIT',
            fill=(25, 25, 25),
        )
    for y in range(size - 160, size - 24, 16):
        draw.text(
            (16, y),
            'BUY 3 GET 1 FREE LIMITED OFFER HOT DEAL QUALITY ASSURANCE FACTORY DIRECT FAST SHIPPING NOW',
            fill=(25, 25, 25),
        )
    return _png_bytes(img)


def _ai_portrait(
    w: int = 1086, h: int = 1448, fill: tuple[int, int, int] = (242, 238, 232)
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
    wrapped = await generate_candidates_with_ai(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=out_dir,
        clock=lambda: FROZEN_NOW,
        generation_methods={'1': 'extend', '2': 'ai', '3': 'ai'},
        ai_modes={'2': 'outpaint', '3': 'full_image'},
        ai_model='gptfree-pool/gpt-image-2.6',
        ai_generate_fn=_stub_ai,
    )
    res = wrapped.result

    assert res.status is WorkbenchItemStatus.AI_REVIEWING
    assert res.produced_count == 3
    assert res.is_complete is True
    assert len(ai_calls) == 2

    # Slot 2: outpaint sends 1440x1920 reference with blue center from source[1].
    assert ai_calls[0]['aspect_ratio'] == '3:4'
    assert ai_calls[0]['provider'] == 'magpie'
    assert ai_calls[0]['model'] == 'gptfree-pool/gpt-image-2.6'
    assert ai_calls[0]['ref_size'] == (1440, 1920)
    assert all(
        abs(ai_calls[0]['ref_center'][c] - (40, 110, 210)[c]) <= 6
        for c in range(3)
    )

    # Slot 3: full_image sends full 800x800 source[2] with green center.
    assert ai_calls[1]['aspect_ratio'] == '3:4'
    assert ai_calls[1]['ref_size'] == (800, 800)
    assert all(
        abs(ai_calls[1]['ref_center'][c] - (45, 175, 90)[c]) <= 6
        for c in range(3)
    )
    # Existing copy must be named as kept: "no text" as a blanket rule would
    # delete the product's own selling points (the 2026-11 bug).
    assert 'all existing text, labels, badges and selling points' in (
        ai_calls[1]['prompt']
    )
    assert 'Do not add any new text' in ai_calls[1]['prompt']

    assert [c.filename for c in res.candidates] == [
        f'1_{ITEM_1}_1.jpg',
        f'1_{ITEM_1}_2_ai.jpg',
        f'1_{ITEM_1}_3_ai.jpg',
    ]
    assert set(wrapped.ai_candidates) == {2, 3}
    assert wrapped.ai_candidates[2].ai_mode is AIMode.OUTPAINT
    assert wrapped.ai_candidates[2].risk == RISK_TEXT_HEAVY
    n2 = json.loads(wrapped.ai_candidates[2].generation_note)
    assert n2['ai_mode'] == 'outpaint'
    assert n2['seam_y'] == [240, 1680]
    assert len(n2['text_analysis']['block_densities']) == 16
    assert wrapped.ai_candidates[3].risk == RISK_FULL_IMAGE_TEXT_DISTORTION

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
        return _ai_portrait(
            fill=(255, 255, 255) if called == 2 else (242, 238, 232)
        )

    wrapped = await generate_candidates_with_ai(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=tmp_path / 'all_ai',
        clock=lambda: FROZEN_NOW,
        generation_method='ai',
        ai_mode='full_image',
        ai_generate_fn=_stub_ai,
    )
    assert called == 2
    assert [c.filename for c in wrapped.result.candidates] == [
        f'1_{ITEM_1}_1_ai.jpg',
        f'1_{ITEM_1}_2_ai.jpg',
    ]
    # Never silently downgraded: a text-heavy slot keeps its risk tag. Under
    # FULL_IMAGE both tags apply (text-heavy source + whole-frame rewrite),
    # and every FULL_IMAGE slot carries the rewrite tag by design.
    assert wrapped.ai_candidates[1].risk == (
        f'{RISK_TEXT_HEAVY},{RISK_FULL_IMAGE_TEXT_DISTORTION}'
    )
    assert wrapped.ai_candidates[2].risk == RISK_FULL_IMAGE_TEXT_DISTORTION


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
        _ai_portrait(fill=(255, 255, 255)),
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
    wrapped = await generate_candidates_with_ai(
        async_db_session,
        store.id,
        ITEM_1,
        fetcher=fetcher,
        output_dir=out_dir,
        clock=lambda: FROZEN_NOW,
        generation_method='ai',
        ai_generate_fn=_stub_ai,
    )
    res = wrapped.result
    assert res.produced_count == 1
    assert res.partial_success is True
    assert res.is_complete is False
    assert [c.slot_index for c in res.candidates] == [1]
    assert res.failed_slots == (2, 3)
    assert wrapped.ai_failures[2].reason is AIGenerationFailureReason.AI_TIMEOUT
    assert wrapped.ai_failures[3].reason is (
        AIGenerationFailureReason.AI_ASPECT_RATIO_MISMATCH
    )
    assert 'ai_timeout' in res.failures[0].detail
    assert 'ai_aspect_ratio_mismatch' in res.failures[1].detail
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
        await generate_candidates_with_ai(
            async_db_session,
            store.id,
            ITEM_2,
            fetcher=fetcher,
            output_dir=tmp_path / 'no_key',
            clock=lambda: FROZEN_NOW,
            generation_method='ai',
        )
    assert exc_info.value.reason is OrchestrationFailureReason.NO_USABLE_IMAGES
    assert 'magpie_not_configured' in exc_info.value.failed_slots[0].detail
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

    ext_res = (
        await generate_candidates_with_ai(
            async_db_session,
            store.id,
            ITEM_1,
            fetcher=fetcher,
            output_dir=out_dir,
            clock=lambda: FROZEN_NOW,
        )
    ).result
    ext_path = ext_res.candidates[0].image_path
    ext_bytes = ext_path.read_bytes()

    cand_row = (
        await async_db_session.scalars(
            select(Main34Candidate).where(Main34Candidate.item_id == ITEM_1)
        )
    ).one()
    cand_row.human_review = json.dumps({'decision': 'reject'})
    item.status = WorkbenchItemStatus.HUMAN_REJECTED.value
    await async_db_session.commit()

    async def _stub_ai(**_kwargs):
        return _ai_portrait(fill=(246, 242, 236))

    later = datetime(2026, 11, 2, 10, 5, 0, tzinfo=UTC)
    ai_res = (
        await generate_candidates_with_ai(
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
    ).result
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


async def test_p1b_auto_retry_and_parameterless_retry_never_silently_switch_to_extend(
    authenticated_client, async_db_session, ws_dir, monkeypatch
):
    store = await mk_store(async_db_session, name='acme-p1b')
    url = f'{CDN_BASE}/p1b_1.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    fetcher = FakeFetcher({url: _white_square()})
    orch_calls: list[dict[str, Any]] = []
    ai_gen_calls = 0

    async def _stub_vision_gen(**_kwargs):
        nonlocal ai_gen_calls
        ai_gen_calls += 1
        return _ai_portrait(fill=(255, 255, 255))

    monkeypatch.setattr('app.vision.generate_image', _stub_vision_gen)

    async def _spy_orchestrate(db, store_id, item_id, **kwargs):
        orch_calls.append(dict(kwargs))
        return await orchestrator.generate_candidates_for_item(
            db,
            store_id,
            item_id,
            fetcher=kwargs['fetcher'],
            allow_retry=kwargs['allow_retry'],
            automatic=kwargs['automatic'],
            clock=kwargs.get('clock'),
        )

    class _RejectThenPassReviewer:
        supports_image_input = True
        model = 'stub-vision'

        def __init__(self):
            self.calls = 0

        async def inspect(self, _vin):
            self.calls += 1
            if self.calls <= 3:
                return VisionReviewOutcome(
                    verdict=AV.REJECT, reasons=(f'reject #{self.calls}',)
                )
            return VisionReviewOutcome(
                verdict=AV.PASS,
                checks=(
                    VisionCheckItem(key='text_matches_original', passed=True),
                ),
            )

    reviewer = _RejectThenPassReviewer()
    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_candidate_generator=lambda: _spy_orchestrate,
        get_vision_reviewer=lambda: reviewer,
    ):
        # 1. Generate with AI via HTTP body.
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate',
            json={
                'generation_methods': {'1': 'ai'},
                'ai_modes': {'1': 'outpaint'},
                'ai_model': 'gptfree-pool/gpt-image-2.6',
            },
        )
        assert gen.status_code == 200
        assert gen.json()['latest_candidate']['image_path'].endswith(
            '_1_ai.jpg'
        )
        assert ai_gen_calls == 1

        # 2. P1-B(a): AI rejection + auto_retry=True MUST retry with 'ai' (NOT extend),
        #    up to 2x cap, then park at ai_rejected on rejection #3.
        rev1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert rev1.status_code == 200
        assert rev1.json()['auto_retried'] is True
        assert orch_calls[1]['generation_methods'] == {'1': 'ai'}
        assert rev1.json()['item']['latest_candidate']['image_path'].endswith(
            '_1_ai.jpg'
        )
        assert ai_gen_calls == 2

        rev2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert rev2.status_code == 200
        assert rev2.json()['auto_retried'] is True
        assert orch_calls[2]['generation_methods'] == {'1': 'ai'}
        assert ai_gen_calls == 3

        rev3 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert rev3.status_code == 200
        assert rev3.json()['auto_retried'] is False
        assert rev3.json()['parked'] is True
        assert (
            rev3.json()['item']['status']
            == WorkbenchItemStatus.AI_REJECTED.value
        )

        # 3. P1-B(b): POST /retry WITHOUT generation params MUST preserve 'ai'
        #    (not silently fall back to 'extend').
        ret_bare = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={},
        )
        assert ret_bare.status_code == 200
        assert orch_calls[3]['generation_methods'] == {'1': 'ai'}
        assert ret_bare.json()['latest_candidate']['image_path'].endswith(
            '_1_ai.jpg'
        )
        assert ai_gen_calls == 4

        # 4. Pass review -> human reject -> explicit /retry with 'extend' honors switch.
        rev4 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
        assert rev4.status_code == 200
        assert (
            rev4.json()['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
            json={'decision': 'reject', 'note': 'switch to extend'},
        )
        ret_ext = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={'generation_method': 'extend'},
        )
        assert ret_ext.status_code == 200
        assert orch_calls[4]['generation_method'] == 'extend'
        assert ret_ext.json()['latest_candidate']['image_path'].endswith(
            f'1_{ITEM_1}_1.jpg'
        )
        assert ai_gen_calls == 4


def test_retry_history_merge_and_m34_schema_and_review_kwargs():
    prev_ai = SimpleNamespace(
        slot_index=1,
        image_path='/tmp/1_100000000001_1_ai.jpg',
        generation_method='ai',
        generation_note=json.dumps({'ai_mode': 'full_image'}),
        model='gptfree-pool/gpt-image-2.6',
    )
    prev_ext = SimpleNamespace(
        slot_index=2,
        image_path='/tmp/1_100000000001_2.jpg',
        generation_method='extend',
        generation_note='extend:flat_gradient',
        model='',
    )
    merged = merge_retry_generation_kwargs(RetryRequest(), [prev_ai, prev_ext])
    assert merged['generation_methods'] == {'1': 'ai', '2': 'extend'}
    assert merged['ai_modes'] == {'1': 'full_image'}
    assert merged['ai_models'] == {'1': 'gptfree-pool/gpt-image-2.6'}

    # Explicit per-slot override changes only the overridden slot.
    merged_override = merge_retry_generation_kwargs(
        RetryRequest(generation_methods={'2': 'ai'}), [prev_ai, prev_ext]
    )
    assert merged_override['generation_methods'] == {'1': 'ai', '2': 'ai'}

    # M34-aligned CandidateOut defaults to None for optional metadata fields.
    assert GenerateRequest().generation_method is None
    out_default = CandidateOut(
        candidate_id='c0',
        item_id=ITEM_1,
        task_id=None,
        image_path='/tmp/1_100000000001_1.jpg',
        prompt_version='v1',
        model='',
        reference_images=[],
        ai_review=None,
        human_review=None,
        download_url='/dl',
        created_at=FROZEN_NOW.isoformat(),
    )
    assert out_default.generation_method is None
    assert out_default.generation_note is None
    assert out_default.risk is None

    # M34 review kwargs forwarding on a signature matching wt-34 run_ai_review.
    async def _m34_run_ai_review(
        image_path,
        *,
        item_id,
        title,
        reference_images=(),
        reviewer=None,
        slot_index=None,
        generation_method=None,
        strict_text_check=False,
    ):
        return AIReviewResult(
            verdict=AV.PASS,
            deterministic=DeterministicCheckResult(ok=True),
        )

    assert build_ai_review_kwargs(_m34_run_ai_review, prev_ai) == {
        'slot_index': 1,
        'generation_method': 'ai',
        'strict_text_check': True,
    }
    assert build_ai_review_kwargs(_m34_run_ai_review, prev_ext) == {
        'slot_index': 2,
        'generation_method': 'extend',
        'strict_text_check': False,
    }


async def test_trigger_ai_review_forwards_m34_strict_text_check_for_ai_candidate(
    authenticated_client, async_db_session, ws_dir, monkeypatch
):
    store = await mk_store(async_db_session, name='acme-rev-ai')
    url = f'{CDN_BASE}/rev_ai.png'
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=[url],
    )
    ai_img = ws_dir / 'main_3_4' / f'1_{ITEM_1}_1_ai.jpg'
    im = Image.new('RGB', (1440, 1920), (245, 245, 245))
    ImageDraw.Draw(im).rectangle([200, 300, 1200, 1600], fill=(40, 90, 180))
    im.save(ai_img, format='JPEG')

    await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/candidates',
        json={
            'image_path': str(ai_img),
            'model': 'gptfree-pool/gpt-image-2.6',
            'reference_images': [url],
        },
    )

    seen: list[dict[str, Any]] = []

    async def _m34_spy_review(
        image_path,
        *,
        item_id,
        title,
        reference_images=(),
        reviewer=None,
        slot_index=None,
        generation_method=None,
        strict_text_check=False,
    ):
        seen.append({
            'slot_index': slot_index,
            'generation_method': generation_method,
            'strict_text_check': strict_text_check,
            'reference_images': list(reference_images),
        })
        return AIReviewResult(
            verdict=AV.PASS,
            deterministic=DeterministicCheckResult(ok=True),
            vision=VisionReviewOutcome(verdict=AV.PASS),
        )

    monkeypatch.setattr(main_3_4_actions, 'run_ai_review', _m34_spy_review)
    resp = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
        json={},
    )
    assert resp.status_code == 200
    assert seen == [
        {
            'slot_index': 1,
            'generation_method': 'ai',
            'strict_text_check': True,
            'reference_images': [url],
        }
    ]
