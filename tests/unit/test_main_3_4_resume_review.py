"""Resuming items the boot recovery put back into AI_REVIEWING."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from PIL import Image
import pytest

from app.main_3_4 import repository as repo, repository_helpers
from app.main_3_4.recovery import recover_stuck_items
from app.main_3_4.resume_review import resume_parked_reviews
from app.main_3_4.state import WorkbenchItemStatus
from app.models.main_3_4 import Main34Candidate, Main34Item

pytestmark = pytest.mark.unit


def _png(path: Path, size: tuple[int, int] = (1440, 1920)) -> Path:
    Image.new('RGB', size, (240, 240, 240)).save(path, format='PNG')
    return path


async def _seed(db, store_id: str, item_id: str, image_path: Path):
    item = Main34Item(
        store_id=store_id,
        item_id=item_id,
        title='Example widget',
        status=WorkbenchItemStatus.AI_REVIEWING.value,
        source_images='[]',
        updated_at=repo.now_iso(),
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    db.add(
        Main34Candidate(
            workbench_item_id=item.id,
            store_id=store_id,
            item_id=item_id,
            slot_index=1,
            image_path=str(image_path),
            created_at=repo.now_iso(),
        )
    )
    await db.commit()
    return item


async def test_resume_passes_the_original_image_and_slot_as_reference(
    async_db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repository_helpers, '_vibe_seller_dir', lambda: tmp_path
    )
    image_dir = tmp_path / 'main_3_4' / 'store-a'
    image_dir.mkdir(parents=True)
    item = await _seed(
        async_db_session, 'store-a', '100000000005', _png(image_dir / 'c.png')
    )
    item.source_images = (
        '["https://img.alicdn.com/imgextra/i1/example/O1CN01abc_!!0-item_pic.jpg"]'
    )
    await async_db_session.commit()

    calls: list[dict] = []

    async def fake_review(path, **kwargs):
        calls.append(kwargs)
        return {'verdict': 'pass', 'reasons': []}

    resumed = await resume_parked_reviews(
        async_db_session, review=fake_review, older_than=None
    )

    assert resumed == ['100000000005']
    assert calls[0]['reference_images'] == [
        'https://img.alicdn.com/imgextra/i1/example/O1CN01abc_!!0-item_pic.jpg'
    ]
    assert calls[0]['slot_index'] == 1
    assert calls[0]['target_aspect'] == '3:4'
    await async_db_session.refresh(item)
    # PASS still lands in human review — only a person approves an image.
    assert item.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value


async def test_resume_keeps_going_when_the_review_raises(
    async_db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repository_helpers, '_vibe_seller_dir', lambda: tmp_path
    )
    image_dir = tmp_path / 'main_3_4' / 'store-a'
    image_dir.mkdir(parents=True)
    item = await _seed(
        async_db_session, 'store-a', '100000000006', _png(image_dir / 'd.png')
    )

    async def exploding_review(path, **_kwargs):
        raise RuntimeError('gateway exploded')

    resumed = await resume_parked_reviews(
        async_db_session, review=exploding_review, older_than=None
    )

    assert resumed == []
    await async_db_session.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REVIEWING.value


async def test_sweep_only_takes_items_older_than_the_threshold(
    async_db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repository_helpers, '_vibe_seller_dir', lambda: tmp_path
    )
    image_dir = tmp_path / 'main_3_4' / 'store-a'
    image_dir.mkdir(parents=True)
    stale = await _seed(
        async_db_session, 'store-a', '100000000007', _png(image_dir / 'e.png')
    )
    live = await _seed(
        async_db_session, 'store-a', '100000000008', _png(image_dir / 'f.png')
    )
    stale.updated_at = (
        datetime.now(UTC) - timedelta(minutes=30)
    ).isoformat()
    await async_db_session.commit()

    reviewed: list[str] = []

    async def fake_review(path, **_kwargs):
        reviewed.append(str(path))
        return {'verdict': 'needs_human', 'reasons': []}

    resumed = await resume_parked_reviews(
        async_db_session,
        review=fake_review,
        older_than=datetime.now(UTC) - timedelta(minutes=10),
    )

    assert resumed == ['100000000007']
    assert len(reviewed) == 1
    await async_db_session.refresh(live)
    assert live.status == WorkbenchItemStatus.AI_REVIEWING.value


async def test_boot_recovery_leaves_unreviewed_item_in_ai_reviewing(
    async_db_session, tmp_path: Path
) -> None:
    item = await _seed(async_db_session, 'store-a', '100000000001', _png(tmp_path / 'a.png'))

    moved = await recover_stuck_items(async_db_session, detail='restarted')

    assert [m[1] for m in moved] == [WorkbenchItemStatus.AI_REVIEWING]
    await async_db_session.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REVIEWING.value


async def test_resume_reviews_parked_items_and_parks_them_for_a_person(
    async_db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repository_helpers, '_vibe_seller_dir', lambda: tmp_path
    )
    image = tmp_path / 'main_3_4' / 'store-a'
    image.mkdir(parents=True)
    item = await _seed(async_db_session, 'store-a', '100000000002', _png(image / 'b.png'))
    reviewed: list[str] = []

    async def fake_review(path, **_kwargs):
        reviewed.append(str(path))
        return {'verdict': 'needs_human', 'reasons': ['model_unavailable']}

    resumed = await resume_parked_reviews(
        async_db_session,
        review=fake_review,
        older_than=None,
    )

    assert resumed == ['100000000002']
    assert len(reviewed) == 1
    await async_db_session.refresh(item)
    assert item.status == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value


async def test_resume_skips_items_with_no_attached_image(
    async_db_session, tmp_path: Path
) -> None:
    async_db_session.add(
        Main34Item(
            store_id='store-a',
            item_id='100000000003',
            title='No image yet',
            status=WorkbenchItemStatus.AI_REVIEWING.value,
            source_images='[]',
            updated_at=repo.now_iso(),
        )
    )
    await async_db_session.commit()
    reviewed: list[str] = []

    async def fake_review(path, **_kwargs):
        reviewed.append(str(path))
        return {'verdict': 'needs_human', 'reasons': []}

    resumed = await resume_parked_reviews(
        async_db_session, review=fake_review, older_than=None
    )

    assert resumed == []
    assert reviewed == []


async def test_resume_skips_a_missing_image_file(
    async_db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repository_helpers, '_vibe_seller_dir', lambda: tmp_path
    )
    item = await _seed(
        async_db_session,
        'store-a',
        '100000000004',
        tmp_path / 'main_3_4' / 'gone.png',
    )
    reviewed: list[str] = []

    async def fake_review(path, **_kwargs):
        reviewed.append(str(path))
        return {'verdict': 'needs_human', 'reasons': []}

    resumed = await resume_parked_reviews(
        async_db_session, review=fake_review, older_than=None
    )

    assert resumed == []
    assert reviewed == []
    await async_db_session.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REVIEWING.value


async def test_resume_aggregates_active_slots_without_rejudging_old_results(
    async_db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repository_helpers, '_vibe_seller_dir', lambda: tmp_path
    )
    image_dir = tmp_path / 'main_3_4' / 'store-a'
    image_dir.mkdir(parents=True)
    item = await _seed(
        async_db_session, 'store-a', '100000000009', _png(image_dir / 'a.png')
    )
    first = (await repo.list_candidates(async_db_session, item.id))[0]
    first.ai_review = json.dumps({'verdict': 'pass'})
    for slot in (2, 3):
        async_db_session.add(
            Main34Candidate(
                workbench_item_id=item.id,
                store_id=item.store_id,
                item_id=item.item_id,
                slot_index=slot,
                image_path=str(_png(image_dir / f'slot-{slot}.png')),
                generation_method='ai',
                created_at=repo.now_iso(),
            )
        )
    await async_db_session.commit()
    called = []

    async def fake_review(_path, *, slot_index, **_kwargs):
        called.append(slot_index)
        verdict = 'needs_human' if slot_index == 2 else 'reject'
        return {'verdict': verdict, 'reasons': ['subject_changed']}

    resumed = await resume_parked_reviews(async_db_session, review=fake_review)

    assert called == [2, 3]
    assert resumed == [item.item_id]
    await async_db_session.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REJECTED.value
    assert 'subject_changed' in item.last_error
    current = await repo.list_candidates(async_db_session, item.id)
    assert {
        row.slot_index: json.loads(row.ai_review)['verdict'] for row in current
    } == {1: 'pass', 2: 'needs_human', 3: 'reject'}
    assert all(row.human_review is None for row in current)


async def test_resume_does_not_enter_human_review_with_a_missing_file(
    async_db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repository_helpers, '_vibe_seller_dir', lambda: tmp_path
    )
    path = tmp_path / 'main_3_4' / 'store-a'
    path.mkdir(parents=True)
    item = await _seed(
        async_db_session, 'store-a', '100000000010', _png(path / 'ok.png')
    )
    async_db_session.add(
        Main34Candidate(
            workbench_item_id=item.id,
            store_id=item.store_id,
            item_id=item.item_id,
            slot_index=2,
            image_path=str(path / 'missing.png'),
            generation_method='ai',
            created_at=repo.now_iso(),
        )
    )
    await async_db_session.commit()

    async def fake_review(_path, **_kwargs):
        return {'verdict': 'pass'}

    resumed = await resume_parked_reviews(async_db_session, review=fake_review)

    assert resumed == []
    await async_db_session.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REVIEWING.value
    current = await repo.list_candidates(async_db_session, item.id)
    assert {row.slot_index: row.ai_review is not None for row in current} == {
        1: True,
        2: False,
    }
