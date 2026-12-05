"""Regression tests for complementary briefs and rejection feedback."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4 import ai_generator, ai_orchestration
from app.main_3_4.ai_generator_prompts import (
    AUTO_BRIEF_INSTRUCTION,
    GenerationMethod,
    format_generation_note,
)
from app.main_3_4.ai_orchestration import (
    generate_candidates_with_ai,
    merge_retry_generation_kwargs,
)
from app.main_3_4.auto_brief import write_auto_brief
from app.main_3_4.review import AIReviewVerdict, VisionReviewOutcome
from app.main_3_4.schemas import RetryRequest
from app.main_3_4.state import WorkbenchItemStatus
from app.material_center import service as material_service
from app.material_center.prompts import (
    instruction_for_material,
    write_material_brief,
)
from app.models.main_3_4 import Main34Candidate
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    FakeFetcher,
    FakeReviewer,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _offline_brief_gateway(monkeypatch: pytest.MonkeyPatch):
    def _local_gateway(model: str):
        return ('http://127.0.0.1:3439', None, model)

    monkeypatch.setattr(
        'app.main_3_4.auto_brief._resolve_brief_gateway', _local_gateway
    )
    monkeypatch.setattr(
        'app.material_center.prompts._resolve_brief_gateway', _local_gateway
    )


def _image_bytes(size: tuple[int, int] = (800, 800)) -> bytes:
    image = Image.new('RGB', size, (120, 160, 200))
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def _new_composition_bytes() -> bytes:
    """A 1:1 render that differs from the references, as the guard requires."""
    image = Image.new('RGB', (1024, 1024), (240, 235, 230))
    ImageDraw.Draw(image).rectangle([90, 520, 600, 930], fill=(40, 90, 180))
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


class _BriefResponse:
    status_code = 200

    def __init__(self, body: dict):
        self.body = body

    def json(self) -> dict:
        return {
            'choices': [
                {'message': {'content': 'Create an accurate product image.'}}
            ]
        }


class _BriefClient:
    def __init__(self):
        self.calls: list[dict] = []

    async def post(self, _url: str, *, headers: dict, json: dict):
        self.calls.append(json)
        return _BriefResponse(json)


def _candidate(slot: int, *, aspect: str = '3:4', **reviews) -> SimpleNamespace:
    return SimpleNamespace(
        slot_index=slot,
        target_aspect=aspect,
        image_path=f'1_widget-006_{slot}_ai.jpg',
        **reviews,
    )


async def test_complementary_square_multiref_brief_avoids_portrait_clone_rules(
    tmp_path: Path,
):
    for index in range(4):
        (tmp_path / f'ref_{index}.jpg').write_bytes(_image_bytes())
    client = _BriefClient()

    result = await write_auto_brief(
        tmp_path / 'ref_0.jpg',
        extra_reference_paths=[tmp_path / f'ref_{i}.jpg' for i in range(1, 4)],
        target_aspect='1:1',
        feedback='Remove the copied collage and use a new angle.',
        client=client,
    )

    instruction = client.calls[0]['messages'][0]['content'][0]['text']
    assert result == 'Create an accurate product image.'
    assert AUTO_BRIEF_INSTRUCTION not in instruction
    assert instruction.startswith('You are writing a brief for a new')
    assert '1:1' in instruction
    assert 'become a 3:4' not in instruction
    assert 'same position' not in instruction
    assert 'BRAND-NEW' in instruction
    assert 'Remove the copied collage and use a new angle.' in instruction


async def test_single_reference_portrait_brief_preserves_original_instruction(
    tmp_path: Path,
):
    ref = tmp_path / 'ref.jpg'
    ref.write_bytes(_image_bytes())
    client = _BriefClient()

    await write_auto_brief(ref, target_aspect='3:4', client=client)

    instruction = client.calls[0]['messages'][0]['content'][0]['text']
    assert instruction.startswith(
        'You are writing an image-editing brief for a product photo that must '
        'become a 3:4 Taobao main image.'
    )
    assert 'same wording, same position, same colour' in instruction


def test_feedback_extraction_uses_latest_matching_candidate_and_deduplicates():
    older = _candidate(5, human_review=json.dumps({
        'decision': 'reject', 'note': 'stale note'
    }))
    latest = _candidate(
        5,
        aspect='1:1',
        human_review=json.dumps({
            'decision': 'reject', 'note': 'Avoid the original collage.'
        }),
        ai_review=json.dumps({
            'verdict': 'reject',
            'reasons': ['Wrong product shade', 'Wrong product shade'],
            'vision': {
                'reasons': ['Copied pose'],
                'added_elements': ['Unexpected badge'],
                'corrupted_original_text': ['ACME became ACM'],
                'compliance_issues': ['Unsupported claim'],
            },
        }),
    )
    other_aspect = _candidate(
        5,
        human_review=json.dumps({'decision': 'reject', 'note': 'wrong aspect'}),
    )

    result = ai_orchestration.extract_slot_feedback_from_candidates(
        [older, latest, other_aspect],
        explicit_feedback='Seller requested a cleaner studio shot.',
        target_aspect='1:1',
    )

    assert result[5].startswith('Seller requested a cleaner studio shot.')
    for expected in (
        'Avoid the original collage.',
        'Wrong product shade',
        'Copied pose',
        'Unexpected badge',
        'ACME became ACM',
        'Unsupported claim',
    ):
        assert expected in result[5]
    assert result[5].count('Wrong product shade') == 1
    assert 'stale note' not in result[5]
    assert 'wrong aspect' not in result[5]


def test_generation_note_only_adds_nonempty_revision_feedback():
    common = {
        'generation_method': GenerationMethod.AI,
        'requested_method': GenerationMethod.AI,
        'model': 'test/model',
    }
    baseline = format_generation_note(**common)

    assert format_generation_note(**common, feedback='  ') == baseline
    assert 'revision_feedback' not in json.loads(baseline)
    note = json.loads(format_generation_note(**common, feedback=' New angle '))
    assert note['revision_feedback'] == 'New angle'


def test_retry_merge_respects_inferred_aspect_over_newer_other_aspect():
    square_rejected = _candidate(
        5,
        aspect='1:1',
        human_review=json.dumps({
            'decision': 'reject', 'note': '1:1 square copied ref #1'
        }),
    )
    portrait_newer = _candidate(
        5,
        aspect='3:4',
        human_review=json.dumps({
            'decision': 'reject', 'note': '3:4 portrait mismatch'
        }),
    )

    merged = merge_retry_generation_kwargs(
        RetryRequest(candidate_ids=['c-sq']),
        [square_rejected, portrait_newer],
        target_aspect='1:1',
    )

    assert merged['slot_feedback'] == {5: '1:1 square copied ref #1'}


def test_retry_merge_includes_explicit_feedback_and_history():
    previous = _candidate(
        2,
        human_review=json.dumps({'decision': 'reject', 'note': 'Too crowded'}),
        ai_review=json.dumps({
            'verdict': 'reject', 'reasons': ['Product was altered']
        }),
    )

    merged = merge_retry_generation_kwargs(
        RetryRequest(feedback='Keep the packaging exact.'), [previous]
    )

    assert merged['feedback'] == 'Keep the packaging exact.'
    assert 'Too crowded' in merged['slot_feedback'][2]
    assert 'Product was altered' in merged['slot_feedback'][2]
    assert 'Keep the packaging exact.' in merged['slot_feedback'][2]


async def test_generate_ai_forwards_feedback_and_complementary_mode_to_brief(
    tmp_path: Path,
):
    calls: list[dict] = []

    async def limited_brief(ref_path, **kwargs):
        calls.append(kwargs)
        return 'Create a distinct accurate studio shot.'

    async def fake_image(**_kwargs):
        return _new_composition_bytes()

    result = await ai_generator.generate_ai_3_4_image(
        _image_bytes(),
        'widget-006',
        5,
        output_dir=tmp_path / 'out',
        target_aspect='1:1',
        extra_reference_bytes=[_image_bytes(), _image_bytes()],
        complementary_shot=True,
        feedback='Do not copy the collage.',
        brief_fn=limited_brief,
        generate_image_fn=fake_image,
    )

    assert calls[0]['complementary_shot'] is True
    assert calls[0]['feedback'] == 'Do not copy the collage.'
    assert json.loads(result.generation_note)['revision_feedback'] == (
        'Do not copy the collage.'
    )


async def test_generate_ai_filters_optional_brief_kwargs_by_signature(
    tmp_path: Path,
):
    calls: list[dict] = []

    async def limited_brief(ref_path, *, target_aspect='3:4'):
        calls.append({'ref_path': ref_path, 'target_aspect': target_aspect})
        return 'Create a distinct accurate studio shot.'

    async def fake_image(**_kwargs):
        return _new_composition_bytes()

    await ai_generator.generate_ai_3_4_image(
        _image_bytes(),
        'widget-006',
        5,
        output_dir=tmp_path / 'out',
        target_aspect='1:1',
        extra_reference_bytes=[_image_bytes()],
        complementary_shot=True,
        feedback='Use a new arrangement.',
        brief_fn=limited_brief,
        generate_image_fn=fake_image,
    )

    assert calls[0]['target_aspect'] == '1:1'


async def test_generate_square_redo_reaches_brief_through_real_orchestrator(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
):
    store = await mk_store(async_db_session, name='acme-generate-feedback')
    urls = [f'{CDN_BASE}/generate_{index}.jpg' for index in range(1, 5)]
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        source_images=urls,
    )
    occupancy = [
        {
            'slot_index': i,
            'occupied': i <= 4,
            'url': urls[i - 1] if i <= 4 else None,
        }
        for i in range(1, 6)
    ]
    item.slot_occupancy = json.dumps(occupancy)
    await async_db_session.commit()
    from app.main_3_4 import repository as repo  # noqa: PLC0415

    async def initial_brief(ref_path, **kwargs):
        return 'Create an initial accurate studio composition.'

    monkeypatch.setattr(
        'app.main_3_4.ai_generator.write_auto_brief', initial_brief
    )

    async def fake_image(**_kwargs):
        return _new_composition_bytes()

    monkeypatch.setattr(ai_generator.vision, 'generate_image', fake_image)
    with dep_overrides(
        get_source_fetcher=lambda: FakeFetcher(
            {url: _image_bytes() for url in urls}
        )
    ):
        initial = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate',
            json={
                'slot_indices': [5],
                'reference_slots': [1, 2, 3, 4],
                'target_aspect': '1:1',
                'generation_method': 'ai',
            },
        )
        assert initial.status_code == 200, initial.text
        square = initial.json()['slot_states'][4]['square_candidate']
        candidate = await repo.target_candidate(
            async_db_session, item, square['candidate_id']
        )
        candidate.human_review = json.dumps({
            'decision': 'reject', 'note': 'Human: copied the reference.'
        })
        candidate.ai_review = json.dumps({
            'verdict': 'reject', 'reasons': ['AI: wrong arrangement']
        })
        item.status = WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        await async_db_session.commit()
        brief_calls: list[dict] = []

        async def record_brief(ref_path, **kwargs):
            brief_calls.append(kwargs)
            return 'Use a new clean composition and accurate product details.'

        monkeypatch.setattr(
            'app.main_3_4.ai_generator.write_auto_brief', record_brief
        )
        response = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate',
            json={
                'slot_indices': [5],
                'reference_slots': [1, 2, 3, 4],
                'target_aspect': '1:1',
                'generation_method': 'ai',
                'feedback': 'Seller asked for a simpler layout.',
            },
        )

    assert response.status_code == 200, response.text
    assert len(brief_calls) == 1
    feedback = brief_calls[0]['feedback']
    assert 'Seller asked for a simpler layout.' in feedback
    assert 'Human: copied the reference.' in feedback
    assert 'AI: wrong arrangement' in feedback
    assert brief_calls[0]['complementary_shot'] is True


async def test_retry_after_rejection_reaches_brief_through_real_orchestrator(
    authenticated_client,
    async_db_session,
    ws_dir,
    monkeypatch,
):
    async def initial_brief(ref_path, **kwargs):
        return 'Create an initial accurate studio composition.'

    store = await mk_store(async_db_session, name='acme-retry-feedback')
    urls = [f'{CDN_BASE}/retry_{index}.jpg' for index in range(1, 5)]
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value,
        source_images=urls,
    )
    occupancy = [
        {'slot_index': i, 'occupied': i <= 4, 'url': urls[i - 1] if i <= 4 else None}
        for i in range(1, 6)
    ]
    item.slot_occupancy = json.dumps(occupancy)
    await async_db_session.commit()
    from app.main_3_4 import repository as repo  # noqa: PLC0415

    monkeypatch.setattr(
        'app.main_3_4.ai_generator.write_auto_brief', initial_brief
    )

    async def fake_image(**_kwargs):
        return _new_composition_bytes()

    monkeypatch.setattr(ai_generator.vision, 'generate_image', fake_image)
    with dep_overrides(
        get_source_fetcher=lambda: FakeFetcher({url: _image_bytes() for url in urls})
    ):
        initial = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate',
            json={
                'slot_indices': [5],
                'reference_slots': [1, 2, 3, 4],
                'target_aspect': '1:1',
                'generation_method': 'ai',
            },
        )
        assert initial.status_code == 200, initial.text
        square = initial.json()['slot_states'][4]['square_candidate']
        candidate = await repo.target_candidate(
            async_db_session, item, square['candidate_id']
        )
        candidate.human_review = json.dumps({
            'decision': 'reject', 'note': 'Human: copied the reference.'
        })
        candidate.ai_review = json.dumps({
            'verdict': 'reject', 'reasons': ['AI: wrong arrangement']
        })
        item.status = WorkbenchItemStatus.HUMAN_REJECTED.value
        await async_db_session.commit()
        brief_calls: list[dict] = []

        async def record_brief(ref_path, **kwargs):
            brief_calls.append(kwargs)
            return 'Create a new camera angle with accurate product details.'

        async def fake_image(**_kwargs):
            return _new_composition_bytes()

        monkeypatch.setattr(
            'app.main_3_4.ai_generator.write_auto_brief', record_brief
        )
        monkeypatch.setattr(ai_generator.vision, 'generate_image', fake_image)
        response = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={
                'candidate_ids': [square['candidate_id']],
                'target_aspect': '1:1',
                'feedback': 'Seller asked for a simpler layout.',
            },
        )

    assert response.status_code == 200, response.text
    assert len(brief_calls) == 1
    feedback = brief_calls[0]['feedback']
    assert 'Seller asked for a simpler layout.' in feedback
    assert 'Human: copied the reference.' in feedback
    assert 'AI: wrong arrangement' in feedback
    assert brief_calls[0]['complementary_shot'] is True


async def test_wrapped_generate_candidates_with_ai_preserves_feedback(
    authenticated_client,
    async_db_session,
    ws_dir,
):
    store = await mk_store(async_db_session, name='acme-wrapped-feedback')
    url = f'{CDN_BASE}/wrapped.jpg'
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.HUMAN_REJECTED.value,
        source_images=[url],
    )
    brief_calls: list[dict] = []

    async def record_brief(ref_path, **kwargs):
        brief_calls.append(kwargs)
        return 'Create a fresh accurate portrait shot.'

    async def fake_image(**_kwargs):
        return _image_bytes((1086, 1448))

    async def wrapped_orchestrate(db, store_id, item_id, **kwargs):
        wrapped = await generate_candidates_with_ai(
            db,
            store_id,
            item_id,
            ai_generate_fn=fake_image,
            brief_fn=record_brief,
            **kwargs,
        )
        return wrapped.result

    cand = Main34Candidate(
        workbench_item_id=item.id,
        store_id=store.id,
        item_id=ITEM_1,
        slot_index=1,
        target_aspect='3:4',
        image_path=str(ws_dir / 'main_3_4' / f'1_{ITEM_1}_1_ai.jpg'),
        prompt_version='v1',
        model='gptfree-pool/gpt-image-2.6',
        reference_images=json.dumps([url]),
        human_review=json.dumps({
            'decision': 'reject', 'note': 'Preserve exact bottle cap.'
        }),
        created_at='2026-01-01T00:00:00+00:00',
    )
    async_db_session.add(cand)
    await async_db_session.commit()

    with dep_overrides(
        get_source_fetcher=lambda: FakeFetcher({url: _image_bytes()}),
        get_candidate_generator=lambda: wrapped_orchestrate,
    ):
        response = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={'feedback': 'Brighten studio lighting.'},
        )

    assert response.status_code == 200, response.text
    assert 'Brighten studio lighting.' in brief_calls[0]['feedback']
    assert 'Preserve exact bottle cap.' in brief_calls[0]['feedback']


def test_material_instruction_addresses_previous_rejection():
    instruction = instruction_for_material(
        'white_bg', revision_feedback='Remove the added badge.'
    )

    assert 'Previous generation was rejected' in instruction
    assert 'Remove the added badge.' in instruction


async def test_material_brief_passes_revision_feedback(tmp_path: Path):
    ref = tmp_path / 'ref.jpg'
    ref.write_bytes(_image_bytes())
    client = _BriefClient()

    await write_material_brief(
        [ref],
        material_type='white_bg',
        revision_feedback='Do not add promotional text.',
        client=client,
    )

    instruction = client.calls[0]['messages'][0]['content'][0]['text']
    assert 'Previous generation was rejected' in instruction
    assert 'Do not add promotional text.' in instruction


async def test_material_generation_reuses_latest_same_type_rejection(
    async_db_session,
    tmp_path: Path,
    monkeypatch,
):
    store = await mk_store(async_db_session, name='acme-material-feedback')
    item = MaterialCenterItem(
        store_id=store.id,
        item_id=ITEM_1,
        title='Sample widget',
        reference_images=[
            {'slot': 1, 'url': f'{CDN_BASE}/material.jpg', 'kind': 'main'}
        ],
        status='ai_rejected',
    )
    async_db_session.add(item)
    await async_db_session.flush()
    candidates = [
        MaterialCenterCandidate(
            center_item_id=item.id,
            store_id=store.id,
            item_id=ITEM_1,
            material_type='white_bg',
            image_path=str(tmp_path / 'old.jpg'),
            ai_review={'verdict': 'reject', 'reasons': ['Old rejection']},
            created_at='2026-01-01T00:00:00+00:00',
        ),
        MaterialCenterCandidate(
            center_item_id=item.id,
            store_id=store.id,
            item_id=ITEM_1,
            material_type='white_bg',
            image_path=str(tmp_path / 'new.jpg'),
            human_review={'decision': 'reject', 'note': 'Latest: wrong shade'},
            ai_review={'verdict': 'reject', 'reasons': ['Latest: added badge']},
            created_at='2026-01-02T00:00:00+00:00',
        ),
        MaterialCenterCandidate(
            center_item_id=item.id,
            store_id=store.id,
            item_id=ITEM_1,
            material_type='scene',
            image_path=str(tmp_path / 'scene.jpg'),
            human_review={'decision': 'reject', 'note': 'Other material type'},
            created_at='2026-01-03T00:00:00+00:00',
        ),
    ]
    async_db_session.add_all(candidates)
    await async_db_session.commit()
    brief_calls: list[dict] = []

    async def record_brief(_paths, **kwargs):
        brief_calls.append(kwargs)
        return 'Show the accurate product on a white background.'

    async def fake_image(**_kwargs):
        return _image_bytes()

    async def fake_fetch(_self, _url):
        return _image_bytes()

    monkeypatch.setattr(
        material_service, 'write_material_brief', record_brief
    )
    monkeypatch.setattr(material_service.vision, 'generate_image', fake_image)
    monkeypatch.setattr(
        material_service.HttpSourceImageFetcher, 'fetch', fake_fetch
    )
    monkeypatch.setattr(material_service, 'DOWNLOADS_DIR', tmp_path / 'assets')

    await material_service.generate_material_candidate(
        async_db_session,
        store,
        ITEM_1,
        material_type='white_bg',
        reference_slots=[1],
        auto_review=False,
    )

    feedback = brief_calls[0]['revision_feedback']
    assert 'Latest: wrong shade' in feedback
    assert 'Latest: added badge' in feedback
    assert 'Old rejection' not in feedback
    assert 'Other material type' not in feedback


async def test_retry_saves_prompt_and_passes_previous_prompt_with_feedback(
    authenticated_client,
    async_db_session: AsyncSession,
    ws_dir,
    monkeypatch,
):
    del ws_dir
    store = await mk_store(async_db_session, name='acme-prev-prompt')
    urls = [f'{CDN_BASE}/prev_{i}.png' for i in range(1, 3)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({u: _image_bytes() for u in urls})
    seen_brief_calls: list[dict[str, Any]] = []

    async def recording_brief(ref_path: Path, **kwargs) -> str:
        seen_brief_calls.append({'name': ref_path.name, **kwargs})
        if kwargs.get('feedback'):
            return 'Revised clean studio prompt fixing lighting.'
        return 'Initial auto brief for slot.'

    async def fake_gen(**_kwargs) -> bytes:
        im = Image.new('RGB', (1086, 1448), (240, 235, 230))
        ImageDraw.Draw(im).rectangle([200, 300, 880, 1100], fill=(40, 90, 180))
        buf = io.BytesIO()
        im.save(buf, format='JPEG', quality=92)
        return buf.getvalue()

    monkeypatch.setattr(
        'app.main_3_4.ai_generator.write_auto_brief', recording_brief
    )
    monkeypatch.setattr(
        'app.main_3_4.ai_generator.vision.generate_image', fake_gen
    )

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: FakeReviewer(
            VisionReviewOutcome(verdict=AIReviewVerdict.PASS)
        ),
    ):
        g = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        assert g.status_code == 200, g.text
        first_cands = g.json()['candidates']
        assert len(first_cands) == 2
        note_s1 = json.loads(first_cands[0]['generation_note'])
        assert note_s1['prompt'] == 'Initial auto brief for slot.'

        ar = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
        assert ar.status_code == 200, ar.text

        cand1_id = first_cands[0]['candidate_id']
        hr = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
            json={
                'decision': 'reject',
                'candidate_id': cand1_id,
                'note': '背景过暗，主体放大',
            },
        )
        assert hr.status_code == 200, hr.text

        seen_brief_calls.clear()
        rt = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={'slot_indices': [1], 'feedback': '改浅灰干净背景'},
        )
        assert rt.status_code == 200, rt.text

    assert len(seen_brief_calls) == 1
    assert (
        seen_brief_calls[0]['previous_prompt']
        == 'Initial auto brief for slot.'
    )
    assert '改浅灰干净背景' in seen_brief_calls[0]['feedback']
    assert '背景过暗，主体放大' in seen_brief_calls[0]['feedback']
    retried_s1 = next(
        c for c in rt.json()['candidates'] if c['slot_index'] == 1
    )
    retried_note = json.loads(retried_s1['generation_note'])
    assert (
        retried_note['prompt'] == 'Revised clean studio prompt fixing lighting.'
    )
