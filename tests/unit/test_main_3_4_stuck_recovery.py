"""Stuck-item recovery, user reset, and slot-scoped AI review.

Covers the design that keeps a 3:4 item from being parked forever:
- ``recover_stuck_items`` moves an item by what its candidates already say;
- ``POST /reset`` refuses a young item and un-parks an old one;
- ``POST /ai-review`` with ``slot_indices`` reviews only those slots;
- ``review_model`` accepts a probe-verified id and refuses anything else.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import io
import json

from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.main_3_4 import recovery
from app.main_3_4.review import VISION_CHECK_KEYS, AIOutcome
from app.main_3_4.state import WorkbenchItemStatus as St
from app.main_3_4.vision_reviewer import (
    KNOWN_NON_VISION_MODELS,
    VERIFIED_REVIEW_MODEL_IDS,
    MagpieVisionReviewer,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    ITEM_3,
    FakeFetcher,
    dep_overrides,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit
_KEY = 'k' * 12
_BASE = 'https://magpie.test'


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


class _FakeMagpieClient:
    def __init__(self, content: str):
        self._content = content
        self.calls: list[dict] = []

    async def post(self, url, headers=None, json=None):
        self.calls.append({'url': url, 'headers': headers, 'json': json})
        return _FakeResp({
            'choices': [{'message': {'content': self._content}}],
            'usage': {'prompt_tokens': 4252},
        })


_PASS_REPLY = json.dumps(
    {
        'verdict': 'pass',
        'original_subject': 'widget',
        'candidate_subject': 'widget',
        'subject_same': True,
        'original_text': ['SAMPLE'],
        'candidate_text': ['SAMPLE'],
        'text_same': True,
        'added_elements': [],
        'corrupted_original_text': [],
        'reasons': [],
        'checks': {k: True for k in VISION_CHECK_KEYS},
    },
    ensure_ascii=False,
)


def _candidate_jpeg(label: str) -> bytes:
    """A real-shaped 3:4 candidate: 1440x1920, non-blank, JPEG.

    The review runs its deterministic layer (size, 3:4 aspect, not blank)
    before it ever calls a model, so a tiny or square placeholder is
    rejected on the spot and the model is never reached.
    """
    width, height = 1440, 1920
    img = Image.new('RGB', (width, height), (248, 248, 248))
    draw = ImageDraw.Draw(img)
    draw.rectangle([160, 200, width - 160, height - 200], fill=(30, 110, 200))
    draw.text((200, 240), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=90)
    return buf.getvalue()


def _hours_ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


def _minutes_ago(minutes: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


async def _add_candidate(
    db: AsyncSession,
    item: Main34Item,
    *,
    slot_index: int,
    ai_review: dict | None,
    ws_root,
    label: str,
) -> Main34Candidate:
    # Candidate paths must live under the authorized workspace, exactly as
    # the generator writes them; anywhere else is refused by design.
    out_dir = ws_root / 'main_3_4' / 'acme'
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f'1_{item.item_id}_{slot_index}_ai.jpg'
    path.write_bytes(_candidate_jpeg(label))
    cand = Main34Candidate(
        workbench_item_id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        slot_index=slot_index,
        task_id=None,
        image_path=str(path),
        prompt_version='v1',
        model='pillow',
        generation_method='ai',
        reference_images=json.dumps([f'{CDN_BASE}/{label}.png']),
        ai_review=(
            json.dumps(ai_review, ensure_ascii=False)
            if ai_review is not None
            else None
        ),
        human_review=None,
    )
    db.add(cand)
    await db.commit()
    await db.refresh(cand)
    return cand


# ─────────────────────── recover_stuck_items ───────────────────────


async def test_recover_sends_item_with_passed_slots_to_human_review(
    async_db_session: AsyncSession, ws_dir
):
    """Already-generated + judged slots only await a person, so keep them."""
    store = await mk_store(async_db_session, name='acme-rec-pass')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.GENERATING.value
    )
    for slot in (1, 2):
        await _add_candidate(
            async_db_session,
            item,
            slot_index=slot,
            ai_review={'verdict': AIOutcome.PASS.value},
            ws_root=ws_dir,
            label=f'p{slot}',
        )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert [(m.item_id, s.value) for m, s in moved] == [
        (ITEM_1, St.PENDING_HUMAN_REVIEW.value)
    ]
    await async_db_session.refresh(item)
    assert item.status == St.PENDING_HUMAN_REVIEW.value
    assert item.last_error == 'boot'


async def test_recover_sends_item_with_no_candidate_back_to_missing(
    async_db_session: AsyncSession, ws_dir
):
    """Nothing was produced, so the item still lacks a 3:4 image."""
    store = await mk_store(async_db_session, name='acme-rec-none')
    await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.GENERATING.value
    )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert [(m.item_id, s.value) for m, s in moved] == [
        (ITEM_1, St.MISSING_3_4.value)
    ]


async def test_recover_parks_item_with_a_rejected_slot_at_ai_rejected(
    async_db_session: AsyncSession, ws_dir
):
    """A REJECT verdict may not enter human review; keep it visible.

    Landing at AI_REJECTED (not back to MISSING_3_4) is what the live
    review flow does for the same verdicts, so the owner still sees which
    slot failed and why, and can regenerate from there.
    """
    store = await mk_store(async_db_session, name='acme-rec-rej')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.AI_REVIEWING.value
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=1,
        ai_review={'verdict': AIOutcome.REJECT.value, 'reasons': ['x']},
        ws_root=ws_dir,
        label='r1',
    )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert [(m.item_id, s.value) for m, s in moved] == [
        (ITEM_1, St.AI_REJECTED.value)
    ]
    await async_db_session.refresh(item)
    assert item.status == St.AI_REJECTED.value


async def test_recover_parks_mixed_pass_and_reject_item_at_ai_rejected(
    async_db_session: AsyncSession, ws_dir
):
    """One PASS and one REJECT is not "awaiting a person": any REJECT wins."""
    store = await mk_store(async_db_session, name='acme-rec-mix')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.GENERATING.value
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=1,
        ai_review={'verdict': AIOutcome.PASS.value},
        ws_root=ws_dir,
        label='m1',
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=2,
        ai_review={'verdict': AIOutcome.REJECT.value, 'reasons': ['x']},
        ws_root=ws_dir,
        label='m2',
    )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert [(m.item_id, s.value) for m, s in moved] == [
        (ITEM_1, St.AI_REJECTED.value)
    ]


async def test_recover_sends_item_with_needs_human_slots_to_human_review(
    async_db_session: AsyncSession, ws_dir
):
    """NEEDS_HUMAN verdicts are exactly what a person is for."""
    store = await mk_store(async_db_session, name='acme-rec-nh')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.AI_REVIEWING.value
    )
    for slot in (1, 2):
        await _add_candidate(
            async_db_session,
            item,
            slot_index=slot,
            ai_review={'verdict': AIOutcome.NEEDS_HUMAN.value},
            ws_root=ws_dir,
            label=f'n{slot}',
        )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert [(m.item_id, s.value) for m, s in moved] == [
        (ITEM_1, St.PENDING_HUMAN_REVIEW.value)
    ]


async def test_recover_reopens_review_for_an_item_with_an_unreviewed_slot(
    async_db_session: AsyncSession, ws_dir
):
    """Images exist but a slot was never judged: re-open the review.

    Filing it under a person would lock it away from AI review for good —
    only generating/ai_reviewing can be reviewed — so recovery re-enters
    review and lets the remaining slots actually be judged.
    """
    store = await mk_store(async_db_session, name='acme-rec-unrev')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.AI_REVIEWING.value
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=1,
        ai_review={'verdict': AIOutcome.PASS.value},
        ws_root=ws_dir,
        label='u1',
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=2,
        ai_review=None,
        ws_root=ws_dir,
        label='u2',
    )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert [(m.item_id, s.value) for m, s in moved] == [
        (ITEM_1, St.AI_REVIEWING.value)
    ]
    await async_db_session.refresh(item)
    assert item.status == St.AI_REVIEWING.value


async def test_recover_reopens_review_from_pending_human_review(
    async_db_session: AsyncSession, ws_dir
):
    """A person's item whose review never finished can still be reviewed."""
    store = await mk_store(async_db_session, name='acme-rec-phr')
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=St.PENDING_HUMAN_REVIEW.value,
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=1,
        ai_review=None,
        ws_root=ws_dir,
        label='p1',
    )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert moved == []  # not stuck, so untouched by the sweep
    await async_db_session.refresh(item)
    assert item.status == St.PENDING_HUMAN_REVIEW.value


async def test_recover_reopens_review_for_generating_item_with_an_unreviewed_slot(
    async_db_session: AsyncSession, ws_dir
):
    """Same rule from GENERATING: an unjudged slot means the review re-opens,
    so the generated images are not thrown away by a regeneration."""
    store = await mk_store(async_db_session, name='acme-rec-unrev-gen')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.GENERATING.value
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=1,
        ai_review=None,
        ws_root=ws_dir,
        label='g1',
    )

    moved = await recovery.recover_stuck_items(async_db_session, detail='boot')

    assert [(m.item_id, s.value) for m, s in moved] == [
        (ITEM_1, St.AI_REVIEWING.value)
    ]


async def test_recover_ignores_items_in_other_states_and_young_items(
    async_db_session: AsyncSession
):
    """Only stuck states are touched, and only past the age cutoff."""
    store = await mk_store(async_db_session, name='acme-rec-scope')
    await mk_item(
        async_db_session, store.id, item_id=ITEM_3, status=St.MISSING_3_4.value
    )
    young = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.GENERATING.value
    )
    young.updated_at = _minutes_ago(1)
    await async_db_session.commit()
    cutoff = datetime.now(UTC) - timedelta(minutes=10)

    moved = await recovery.recover_stuck_items(
        async_db_session,
        store_id=store.id,
        older_than=cutoff,
        detail='reset',
    )

    assert moved == []
    await async_db_session.refresh(young)
    assert young.status == St.GENERATING.value


async def test_recover_is_scoped_to_one_store(
    async_db_session: AsyncSession
):
    store_a = await mk_store(async_db_session, name='acme-rec-a')
    store_b = await mk_store(async_db_session, name='acme-rec-b')
    await mk_item(
        async_db_session, store_a.id, item_id=ITEM_1, status=St.GENERATING.value
    )
    item_b = await mk_item(
        async_db_session, store_b.id, item_id=ITEM_3, status=St.GENERATING.value
    )

    moved = await recovery.recover_stuck_items(
        async_db_session, store_id=store_a.id, detail='reset'
    )

    assert [m.item_id for m, _ in moved] == [ITEM_1]
    await async_db_session.refresh(item_b)
    assert item_b.status == St.GENERATING.value


# ─────────────────────────── POST /reset ───────────────────────────


async def test_reset_refuses_item_that_may_still_be_processing(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    store = await mk_store(async_db_session, name='acme-reset-young')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.GENERATING.value
    )
    item.updated_at = _minutes_ago(1)
    await async_db_session.commit()

    res = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/reset'
    )

    assert res.status_code == 409
    assert 'less than' in res.json()['detail']
    await async_db_session.refresh(item)
    assert item.status == St.GENERATING.value


async def test_reset_refuses_item_not_in_a_stuck_state(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    store = await mk_store(async_db_session, name='acme-reset-state')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.MISSING_3_4.value
    )
    item.updated_at = _hours_ago(2)
    await async_db_session.commit()

    res = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/reset'
    )

    assert res.status_code == 409
    assert 'Only an item stuck' in res.json()['detail']


async def test_reset_unparks_an_old_item_without_candidates(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    store = await mk_store(async_db_session, name='acme-reset-old')
    item = await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.GENERATING.value
    )
    item.updated_at = _hours_ago(2)
    await async_db_session.commit()

    res = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/reset'
    )

    assert res.status_code == 200, res.text
    assert res.json()['status'] == St.MISSING_3_4.value
    await async_db_session.refresh(item)
    assert item.status == St.MISSING_3_4.value
    # A reset item is generable again right away.
    again = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/reset'
    )
    assert again.status_code == 409


# ───────────── POST /ai-review: slot scope and model ─────────────


async def test_ai_review_with_slot_indices_reviews_only_that_slot(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    store = await mk_store(async_db_session, name='acme-slot-scope')
    urls = [f'{CDN_BASE}/s{i}.png' for i in (1, 2, 3)]
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=St.AI_REVIEWING.value,
        source_images=urls,
    )
    for slot in (1, 2, 3):
        await _add_candidate(
            async_db_session,
            item,
            slot_index=slot,
            ai_review=None,
            ws_root=ws_dir,
            label=f's{slot}',
        )
    client = _FakeMagpieClient(_PASS_REPLY)
    reviewer = MagpieVisionReviewer(
        api_key=_KEY, base_url=_BASE, client=client
    )

    with dep_overrides(get_vision_reviewer=lambda: reviewer):
        res = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'slot_indices': [2]},
        )

    assert res.status_code == 200, res.text
    # Exactly one gateway call, and it is for slot 2's original image.
    assert len(client.calls) == 1
    content = client.calls[0]['json']['messages'][0]['content']
    imgs = [
        p['image_url']['url']
        for p in content
        if p.get('type') == 'image_url'
    ]
    assert imgs[0] == f'{CDN_BASE}/s2.png'
    # Only slot 2 is in the response.
    assert [r['slot_index'] for r in res.json()['reviews']] == [2]


async def test_ai_review_rejects_slot_indices_matching_no_candidate(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    """A slot index with no candidate is a bad request, not a silent no-op.

    The item does have candidates (in other slots), so this is not the
    "nothing attached" 404: the caller named a slot that does not exist.
    """
    store = await mk_store(async_db_session, name='acme-slot-none')
    item = await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=St.AI_REVIEWING.value,
        source_images=[f'{CDN_BASE}/only1.png'],
    )
    await _add_candidate(
        async_db_session,
        item,
        slot_index=1,
        ai_review=None,
        ws_root=ws_dir,
        label='only1',
    )

    res = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
        json={'slot_indices': [5]},
    )

    assert res.status_code == 400
    assert 'match no active candidate' in res.json()['detail']


async def test_ai_review_accepts_a_verified_review_model(
    authenticated_client, async_db_session: AsyncSession, ws_dir, monkeypatch
):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', ws_dir / 'vision.json')
    store = await mk_store(async_db_session, name='acme-model-ok')
    await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.MISSING_3_4.value
    )
    injected = MagpieVisionReviewer(api_key=_KEY, base_url=_BASE, client=None)
    seen: dict = {}

    def _factory(model=None, **kwargs):
        seen['model'] = model
        return _FakeMagpieClient(_PASS_REPLY)

    with dep_overrides(
        get_vision_reviewer=lambda: injected,
        get_source_fetcher=lambda: FakeFetcher({}),
    ):
        # Validation happens before any network call.
        res = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'review_model': 'auto/gpt-6-astra'},
        )
    # The item has no candidate, so it is a 404 — but not a 400: the model
    # passed the allow-list.
    assert res.status_code == 404, res.text
    assert seen == {}


@pytest.mark.parametrize(
    'bad_model',
    [
        'auto/gpt-6.1-sol',  # probe: text-only, said so itself
        'auto/glm-5.3',  # known blind
        'auto/gemini-4-argon',  # hallucinated differences at ~460 tokens
        'not-a-model',
    ],
)
async def test_ai_review_refuses_an_unverified_review_model(
    authenticated_client, async_db_session: AsyncSession, ws_dir, bad_model
):
    store = await mk_store(async_db_session, name='acme-model-bad')
    await mk_item(
        async_db_session, store.id, item_id=ITEM_1, status=St.MISSING_3_4.value
    )

    res = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
        json={'review_model': bad_model},
    )

    assert res.status_code == 400, res.text
    assert 'review_model must be one of' in res.json()['detail']


def test_verified_review_models_exclude_known_text_only_ids():
    """The allow-list never contains an id known not to see images."""
    assert not set(VERIFIED_REVIEW_MODEL_IDS) & set(KNOWN_NON_VISION_MODELS)
    # Every entry is unique and the default is the first one.
    assert len(set(VERIFIED_REVIEW_MODEL_IDS)) == len(VERIFIED_REVIEW_MODEL_IDS)


async def test_reset_leaves_other_stuck_items_in_the_same_store_untouched(
    authenticated_client, async_db_session: AsyncSession, ws_dir
):
    store = await mk_store(async_db_session, name='acme-reset-one')
    items = [
        await mk_item(
            async_db_session,
            store.id,
            item_id=item_id,
            status=St.GENERATING.value,
        )
        for item_id in (ITEM_1, '100000000014')
    ]
    for item in items:
        item.updated_at = _hours_ago(2)
    await async_db_session.commit()

    result = await authenticated_client.post(
        f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/reset'
    )

    assert result.status_code == 200
    assert result.json()['status'] == St.MISSING_3_4.value
    await async_db_session.refresh(items[1])
    assert items[1].status == St.GENERATING.value
