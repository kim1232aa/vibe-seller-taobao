"""Offline unit tests for the 3:4 main-image generation orchestrator."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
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
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.main_3_4 import orchestrator, repository as repo
from app.main_3_4.ai_generator import DEFAULT_WORKBENCH_AI_MODEL
from app.main_3_4.ai_orchestration import generate_candidates_with_ai
from app.main_3_4.orchestrator import (
    OrchestrationConflictError,
    OrchestrationError,
    OrchestrationFailureReason,
    generate_candidates_for_item,
)
from app.main_3_4.state import (
    RetryLimitExceededError,
    StateTransitionError,
    WorkbenchItemStatus,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store

pytestmark = pytest.mark.unit
IMG_BASE = 'https://img.example.test'
FROZEN_NOW = datetime(2026, 11, 1, 8, 30, 0, tzinfo=UTC)
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_square_png_bytes(
    *,
    size: int = 600,
    center_color: tuple[int, int, int] = (30, 110, 200),
    label: str = 'ITEM-1',
) -> bytes:
    img = Image.new('RGB', (size, size), (248, 248, 248))
    draw = ImageDraw.Draw(img)
    margin = max(20, size // 6)
    draw.rectangle(
        [margin, margin, size - margin, size - margin],
        fill=center_color,
    )
    draw.text((margin + 12, margin + 12), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


async def _fake_brief(*_args, **_kwargs) -> str:
    return (
        'Recompose the product photo into a full-bleed 3:4 main image '
        'while keeping the product and all existing details intact.'
    )


async def _fake_ai_generate(**kwargs) -> bytes:
    center_color = (30, 110, 200)
    ref_images = kwargs.get('reference_images') or []
    task_dir = kwargs.get('task_dir')
    if ref_images and task_dir:
        ref_path = Path(task_dir) / ref_images[0]
        with Image.open(ref_path) as ref_im:
            center_color = ref_im.convert('RGB').getpixel((
                ref_im.width // 2,
                ref_im.height // 2,
            ))
    aspect = kwargs.get('aspect_ratio', '3:4')
    width, height = (1024, 1024) if aspect == '1:1' else (1086, 1448)
    img = Image.new('RGB', (width, height), (248, 248, 248))
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [width // 5, height // 5, 4 * width // 5, 4 * height // 5],
        fill=center_color,
    )
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


class _FakeFetcher:
    def __init__(self, responses: dict[str, bytes | Exception]) -> None:
        self._responses = dict(responses)
        self.called_urls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.called_urls.append(url)
        payload = self._responses[url]
        if isinstance(payload, Exception):
            raise payload
        return payload


@pytest.fixture(autouse=True)
def _block_real_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _deny(*_args, **_kwargs):
        raise AssertionError(
            'Real network / HTTP call attempted in offline test'
        )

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
    monkeypatch.delenv('MAGPIE_REVIEW_MODEL', raising=False)


async def _mk_store(
    db: AsyncSession,
    *,
    name: str = 'acme-shop',
    platforms: list[str] | None = None,
) -> Store:
    store = Store(
        name=name,
        browser_backend='chrome',
        browser_config='{}',
        platforms=json.dumps(platforms or ['taobao']),
        countries=json.dumps(['CN']),
        platform_countries='{}',
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return store


async def _mk_item(
    db: AsyncSession,
    store_id: str,
    *,
    item_id: str = '100000000001',
    status: str = WorkbenchItemStatus.MISSING_3_4.value,
    source_images: list | str = (),
) -> Main34Item:
    raw_src = (
        source_images
        if isinstance(source_images, str)
        else json.dumps(list(source_images), ensure_ascii=False)
    )
    item = Main34Item(
        store_id=store_id,
        item_id=item_id,
        title=f'Product {item_id}',
        source_images=raw_src,
        current_3_4_images='[]',
        status=status,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


async def _list_candidates(
    db: AsyncSession, workbench_item_id: str
) -> list[Main34Candidate]:
    return list(
        (
            await db.execute(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id == workbench_item_id)
                .order_by(Main34Candidate.created_at.asc())
            )
        ).scalars()
    )


async def _run(
    db: AsyncSession,
    store_id: str,
    item_id: str,
    fetcher: object,
    out_dir: Path | None = None,
    **kwargs,
):
    kwargs.setdefault('clock', lambda: FROZEN_NOW)
    kwargs.setdefault('ai_generate_fn', _fake_ai_generate)
    kwargs.setdefault('brief_fn', _fake_brief)
    wrapped = await generate_candidates_with_ai(
        db,
        store_id,
        item_id,
        fetcher=fetcher,
        output_dir=out_dir,
        **kwargs,
    )
    return wrapped.result


def test_orchestrator_module_has_zero_network_imports() -> None:
    source_path = Path(orchestrator.__file__)
    tree = ast.parse(source_path.read_text(encoding='utf-8'))
    forbidden = {'httpx', 'aiohttp', 'requests', 'urllib', 'http', 'socket'}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split('.')[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split('.')[0])
    assert not (imported & forbidden)


async def test_happy_path_produces_5_ordered_candidates_in_ai_reviewing(
    async_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')
    colors = [
        (220, 40, 40),
        (40, 190, 40),
        (40, 70, 220),
        (220, 180, 30),
        (170, 50, 200),
    ]
    urls = [f'{IMG_BASE}/100000000001_{i}.png' for i in range(1, 6)]
    fetcher = _FakeFetcher({
        url: _make_square_png_bytes(center_color=color, label=f'S{i}')
        for i, (url, color) in enumerate(zip(urls, colors, strict=True), 1)
    })
    item = await _mk_item(
        db,
        store.id,
        item_id='100000000001',
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    out_dir = tmp_path / 'out'

    res = (
        await generate_candidates_with_ai(
            db,
            store.id,
            '100000000001',
            fetcher=fetcher,
            output_dir=out_dir,
            clock=lambda: FROZEN_NOW,
            ai_generate_fn=_fake_ai_generate,
            brief_fn=_fake_brief,
        )
    ).result

    assert res.status is WorkbenchItemStatus.AI_REVIEWING
    assert res.source_count == 5
    assert res.attempted_count == 5
    assert res.produced_count == 5
    assert res.partial_success is False
    assert res.is_complete is True
    assert res.last_error is None
    assert res.failures == ()
    assert fetcher.called_urls == urls

    db_cands = await _list_candidates(db, item.id)
    assert len(db_cands) == 5
    assert [c.candidate_id for c in res.candidates] == [
        c.candidate_id for c in db_cands
    ]

    for idx, (prod, cand, color, url) in enumerate(
        zip(res.candidates, db_cands, colors, urls, strict=True), start=1
    ):
        expected_name = f'1_100000000001_{idx}_ai.jpg'
        assert prod.slot_index == idx
        assert prod.source_index == idx - 1
        assert prod.source_url == url
        assert prod.filename == expected_name
        assert prod.image_path == out_dir / expected_name
        assert prod.image_path.is_file()
        assert prod.width == 1086
        assert prod.height == 1448
        assert prod.model_used == DEFAULT_WORKBENCH_AI_MODEL
        assert cand.image_path == str(out_dir / expected_name)
        assert json.loads(cand.reference_images) == [url]
        assert cand.model == DEFAULT_WORKBENCH_AI_MODEL
        assert cand.generation_method == 'ai'
        note = json.loads(cand.generation_note or '{}')
        assert note['generation_method'] == 'ai'
        assert note['ai_mode'] == 'full_image'
        assert note['prompt_style'] == 'auto'
        assert cand.created_at == FROZEN_NOW.isoformat()
        with Image.open(prod.image_path) as decoded:
            assert decoded.size == (1086, 1448)
            rgb = decoded.convert('RGB').getpixel((543, 724))
            assert all(abs(rgb[c] - color[c]) <= 6 for c in range(3))

    await db.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REVIEWING.value
    assert item.last_error is None
    assert item.updated_at == FROZEN_NOW.isoformat()


async def test_caps_at_5_and_3_image_source_produces_3_without_padding(
    async_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')

    seven_urls = [f'{IMG_BASE}/seven_{i}.png' for i in range(1, 8)]
    fetcher_seven = _FakeFetcher({
        url: _make_square_png_bytes(label=f'7-{i}')
        for i, url in enumerate(seven_urls, 1)
    })
    item_seven = await _mk_item(
        db, store.id, item_id='100000000001', source_images=seven_urls
    )
    res_seven = await _run(
        db, store.id, item_seven.item_id, fetcher_seven, tmp_path / 'seven'
    )
    assert res_seven.source_count == 7
    assert res_seven.attempted_count == 5
    assert res_seven.produced_count == 5
    assert fetcher_seven.called_urls == seven_urls[:5]
    assert not (tmp_path / 'seven' / '1_100000000001_6_ai.jpg').exists()

    three_entries = [
        {'url': f'{IMG_BASE}/w6_1.png'},
        {'src': f'{IMG_BASE}/w6_2.png'},
        {'picture_path': f'{IMG_BASE}/w6_3.png'},
    ]
    fetcher_three = _FakeFetcher({
        f'{IMG_BASE}/w6_{i}.png': _make_square_png_bytes(label=f'3-{i}')
        for i in range(1, 4)
    })
    item_three = await _mk_item(
        db, store.id, item_id='widget-006', source_images=three_entries
    )
    res_three = await _run(
        db, store.id, 'widget-006', fetcher_three, tmp_path / 'three'
    )
    assert res_three.status is WorkbenchItemStatus.AI_REVIEWING
    assert res_three.source_count == 3
    assert res_three.attempted_count == 3
    assert res_three.produced_count == 3
    assert res_three.is_complete is True
    assert [c.filename for c in res_three.candidates] == [
        '1_widget-006_1_ai.jpg',
        '1_widget-006_2_ai.jpg',
        '1_widget-006_3_ai.jpg',
    ]
    assert len(await _list_candidates(db, item_three.id)) == 3


async def test_zero_source_and_all_unusable_sources_fail_with_typed_code(
    async_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')

    empty_item = await _mk_item(
        db,
        store.id,
        item_id='100000000001',
        status=WorkbenchItemStatus.UNSCANNED.value,
        source_images=[],
    )
    empty_fetcher = _FakeFetcher({})
    with pytest.raises(OrchestrationError) as empty_exc:
        await _run(
            db, store.id, '100000000001', empty_fetcher, tmp_path / 'empty'
        )
    assert empty_exc.value.reason is OrchestrationFailureReason.NO_SOURCE_IMAGES
    assert empty_fetcher.called_urls == []
    await db.refresh(empty_item)
    assert empty_item.status == WorkbenchItemStatus.MISSING_3_4.value
    assert empty_item.last_error is not None
    assert await _list_candidates(db, empty_item.id) == []

    bad_urls = [f'{IMG_BASE}/bad_dl.png', f'{IMG_BASE}/tiny.png']
    bad_fetcher = _FakeFetcher({
        bad_urls[0]: RuntimeError('502 upstream timeout'),
        bad_urls[1]: _make_square_png_bytes(size=120),
    })
    unusable_item = await _mk_item(
        db, store.id, item_id='widget-007', source_images=bad_urls
    )
    with pytest.raises(OrchestrationError) as bad_exc:
        await _run(
            db, store.id, 'widget-007', bad_fetcher, tmp_path / 'unusable'
        )
    assert bad_exc.value.reason is OrchestrationFailureReason.NO_USABLE_IMAGES
    assert len(bad_exc.value.failed_slots) == 2
    assert bad_exc.value.failed_slots[0].reason is (
        OrchestrationFailureReason.FETCH_FAILED
    )
    assert bad_exc.value.failed_slots[1].reason is (
        OrchestrationFailureReason.SOURCE_TOO_SMALL
    )
    await db.refresh(unusable_item)
    assert unusable_item.status == WorkbenchItemStatus.MISSING_3_4.value
    assert 'slot 1' in (unusable_item.last_error or '')
    assert 'slot 2' in (unusable_item.last_error or '')
    assert await _list_candidates(db, unusable_item.id) == []
    assert not (tmp_path / 'unusable').exists()


async def test_partial_success_records_failing_indices_and_never_claims_5(
    async_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')
    urls = [f'{IMG_BASE}/p_{i}.png' for i in range(1, 6)]

    fetcher = _FakeFetcher({
        urls[0]: _make_square_png_bytes(center_color=(210, 30, 30), label='1'),
        urls[1]: ConnectionError('download reset'),
        urls[2]: _make_square_png_bytes(center_color=(30, 180, 40), label='3'),
        urls[3]: _make_square_png_bytes(size=120, label='TINY'),
        urls[4]: _make_square_png_bytes(center_color=(40, 80, 220), label='5'),
    })
    item = await _mk_item(
        db, store.id, item_id='100000000001', source_images=urls
    )

    res = await _run(
        db, store.id, '100000000001', fetcher, tmp_path / 'partial'
    )

    assert res.status is WorkbenchItemStatus.AI_REVIEWING
    assert res.attempted_count == 5
    assert res.produced_count == 3
    assert res.partial_success is True
    assert res.is_complete is False
    assert [c.slot_index for c in res.candidates] == [1, 3, 5]
    assert [c.source_index for c in res.candidates] == [0, 2, 4]
    assert [c.filename for c in res.candidates] == [
        '1_100000000001_1_ai.jpg',
        '1_100000000001_3_ai.jpg',
        '1_100000000001_5_ai.jpg',
    ]
    assert res.failed_slots == (2, 4)
    assert res.failed_indices == (1, 3)
    assert res.failures[0].reason is OrchestrationFailureReason.FETCH_FAILED
    assert (
        res.failures[1].reason is OrchestrationFailureReason.SOURCE_TOO_SMALL
    )

    await db.refresh(item)
    assert item.status == WorkbenchItemStatus.AI_REVIEWING.value
    assert item.last_error is not None
    assert '3/5 produced' in item.last_error
    assert 'slot 2' in item.last_error
    assert 'source[1]' in item.last_error
    assert 'fetch_failed' in item.last_error
    assert 'slot 4' in item.last_error
    assert 'source[3]' in item.last_error
    assert 'source_too_small' in item.last_error
    assert len(await _list_candidates(db, item.id)) == 3


async def test_idempotent_second_call_refused_and_reentrant_generating_safe(
    async_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')
    urls = [f'{IMG_BASE}/idem_{i}.png' for i in range(1, 6)]
    fetcher = _FakeFetcher({
        url: _make_square_png_bytes(label=f'I{i}')
        for i, url in enumerate(urls, 1)
    })
    item = await _mk_item(
        db, store.id, item_id='100000000001', source_images=urls
    )
    out_dir = tmp_path / 'idem'

    first = await _run(db, store.id, '100000000001', fetcher, out_dir)
    assert first.produced_count == 5
    assert len(fetcher.called_urls) == 5

    with pytest.raises(OrchestrationConflictError) as second_exc:
        await _run(db, store.id, '100000000001', fetcher, out_dir)
    assert isinstance(second_exc.value, StateTransitionError)
    assert second_exc.value.reason is OrchestrationFailureReason.CONFLICT_STATE
    assert len(fetcher.called_urls) == 5
    assert len(await _list_candidates(db, item.id)) == 5

    # Re-entrant crash recovery while still in GENERATING with 2 of 5 persisted.
    reentrant_urls = [f'{IMG_BASE}/re_{i}.png' for i in range(1, 6)]
    re_out = tmp_path / 'reentrant'
    re_item = await _mk_item(
        db,
        store.id,
        item_id='widget-006',
        status=WorkbenchItemStatus.GENERATING.value,
        source_images=reentrant_urls,
    )
    pre_fetcher = _FakeFetcher({
        url: _make_square_png_bytes(label=f'R{i}')
        for i, url in enumerate(reentrant_urls, 1)
    })
    # Seed slots 1 and 2 via the real AI path before interrupted re-entry.
    seeded = await _run(
        db,
        store.id,
        'widget-006',
        pre_fetcher,
        re_out,
        target_slots=[1, 2],
    )
    assert [c.filename for c in seeded.candidates] == [
        '1_widget-006_1_ai.jpg',
        '1_widget-006_2_ai.jpg',
    ]
    re_item.status = WorkbenchItemStatus.GENERATING.value
    await db.commit()

    pre_fetcher.called_urls.clear()
    recovered = await _run(db, store.id, 'widget-006', pre_fetcher, re_out)
    assert recovered.status is WorkbenchItemStatus.AI_REVIEWING
    assert recovered.produced_count == 5
    assert pre_fetcher.called_urls == reentrant_urls[2:]
    assert [c.reused_existing for c in recovered.candidates] == [
        True,
        True,
        False,
        False,
        False,
    ]
    assert len(await _list_candidates(db, re_item.id)) == 5

    # Re-entrant call while still in GENERATING with all 5 already on disk.
    re_item.status = WorkbenchItemStatus.GENERATING.value
    await db.commit()
    pre_fetcher.called_urls.clear()
    re_all = await _run(db, store.id, re_item.id, pre_fetcher, re_out)
    assert re_all.status is WorkbenchItemStatus.AI_REVIEWING
    assert re_all.produced_count == 5
    assert pre_fetcher.called_urls == []
    assert all(c.reused_existing for c in re_all.candidates)
    assert len(await _list_candidates(db, re_item.id)) == 5


async def test_empty_bytes_undecodable_and_malformed_sources_handled(
    async_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')

    bad_json_item = await _mk_item(
        db,
        store.id,
        item_id='100000000001',
        source_images='{not-valid-json',
    )
    with pytest.raises(OrchestrationError) as json_exc:
        await _run(
            db,
            store.id,
            bad_json_item.item_id,
            _FakeFetcher({}),
            tmp_path / 'bad_json',
        )
    assert json_exc.value.reason is OrchestrationFailureReason.NO_SOURCE_IMAGES

    entries = [
        '',
        f'{IMG_BASE}/empty.png',
        f'{IMG_BASE}/corrupt.png',
        f'{IMG_BASE}/valid.png',
    ]
    fetcher = _FakeFetcher({
        entries[1]: b'',
        entries[2]: b'not-an-image',
        entries[3]: _make_square_png_bytes(label='OK'),
    })
    mixed_item = await _mk_item(
        db, store.id, item_id='widget-006', source_images=entries
    )
    res = await _run(
        db, store.id, mixed_item.item_id, fetcher, tmp_path / 'mixed'
    )
    assert res.produced_count == 1
    assert res.attempted_count == 4
    assert res.partial_success is True
    assert [f.reason for f in res.failures] == [
        OrchestrationFailureReason.INVALID_SOURCE_ENTRY,
        OrchestrationFailureReason.EMPTY_SOURCE_BYTES,
        OrchestrationFailureReason.SOURCE_UNDECODABLE,
    ]
    assert res.candidates[0].slot_index == 4
    assert res.candidates[0].filename == '1_widget-006_4_ai.jpg'
    await db.refresh(mixed_item)
    assert '1/4 produced' in (mixed_item.last_error or '')


@pytest.mark.parametrize(
    'blocked_status',
    [
        WorkbenchItemStatus.AI_REVIEWING,
        WorkbenchItemStatus.AI_REJECTED,
        WorkbenchItemStatus.PENDING_HUMAN_REVIEW,
        WorkbenchItemStatus.HUMAN_REJECTED,
        WorkbenchItemStatus.PENDING_WRITEBACK,
        WorkbenchItemStatus.WRITING,
        WorkbenchItemStatus.PENDING_PUBLISH,
        WorkbenchItemStatus.READBACK_CHECKING,
        WorkbenchItemStatus.READBACK_FAILED,
        WorkbenchItemStatus.DONE,
        WorkbenchItemStatus.SKIPPED,
    ],
)
async def test_later_or_rejected_states_refused_with_typed_conflict(
    async_db_session: AsyncSession,
    tmp_path: Path,
    blocked_status: WorkbenchItemStatus,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')
    urls = [f'{IMG_BASE}/blocked_1.png']
    fetcher = _FakeFetcher({urls[0]: _make_square_png_bytes()})
    item = await _mk_item(
        db,
        store.id,
        item_id='100000000001',
        status=blocked_status.value,
        source_images=urls,
    )

    with pytest.raises(OrchestrationConflictError) as exc_info:
        await _run(db, store.id, '100000000001', fetcher, tmp_path / 'blocked')
    assert exc_info.value.reason is OrchestrationFailureReason.CONFLICT_STATE
    assert exc_info.value.status is blocked_status
    assert fetcher.called_urls == []
    assert await _list_candidates(db, item.id) == []


async def test_guards_sync_callable_fetcher_and_default_workspace_containment(
    async_db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = async_db_session
    tb_store = await _mk_store(db, name='acme-tb', platforms=['taobao'])
    amz_store = await _mk_store(db, name='acme-amz', platforms=['amazon'])
    url = f'{IMG_BASE}/sync_1.png'
    png_bytes = _make_square_png_bytes(label='SYNC')

    with pytest.raises(OrchestrationError) as no_fetch_exc:
        await generate_candidates_for_item(
            db, tb_store.id, '100000000001', fetcher=None
        )
    assert no_fetch_exc.value.reason is (
        OrchestrationFailureReason.FETCHER_NOT_CONFIGURED
    )

    with pytest.raises(OrchestrationError) as amz_exc:
        await generate_candidates_for_item(
            db, amz_store.id, '100000000001', fetcher=lambda _u: png_bytes
        )
    assert amz_exc.value.reason is OrchestrationFailureReason.UNSUPPORTED_STORE

    with pytest.raises(OrchestrationError) as cap_exc:
        await generate_candidates_for_item(
            db,
            tb_store.id,
            '100000000001',
            fetcher=lambda _u: png_bytes,
            max_candidates=6,
        )
    assert cap_exc.value.reason is (
        OrchestrationFailureReason.REQUESTED_COUNT_EXCEEDS_MAX
    )

    with pytest.raises(OrchestrationError) as miss_exc:
        await generate_candidates_for_item(
            db,
            tb_store.id,
            'missing-item',
            fetcher=lambda _u: png_bytes,
        )
    assert miss_exc.value.reason is OrchestrationFailureReason.ITEM_NOT_FOUND

    await _mk_item(db, tb_store.id, item_id='100000000001', source_images=[url])
    repo_target = _REPO_ROOT / 'app' / 'main_3_4'
    with pytest.raises(OrchestrationError) as repo_exc:
        await generate_candidates_for_item(
            db,
            tb_store.id,
            '100000000001',
            fetcher=lambda _u: png_bytes,
            output_dir=repo_target,
        )
    assert repo_exc.value.reason is (
        OrchestrationFailureReason.OUTPUT_DIR_INSIDE_REPO
    )

    ws_root = tmp_path / 'vibe_ws'
    (ws_root / 'main_3_4').mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(orchestrator, 'VIBE_SELLER_DIR', ws_root)
    monkeypatch.setattr(repo, 'VIBE_SELLER_DIR', ws_root)

    res = (
        await generate_candidates_with_ai(
            db,
            tb_store.id,
            '100000000001',
            fetcher=lambda _u: png_bytes,
            clock=lambda: FROZEN_NOW.isoformat(),
            ai_generate_fn=_fake_ai_generate,
            brief_fn=_fake_brief,
        )
    ).result
    assert res.produced_count == 1
    assert res.candidates[0].filename == '1_100000000001_1_ai.jpg'
    assert res.output_dir == ws_root / 'main_3_4' / 'acme-tb'
    cand = (await _list_candidates(db, res.workbench_item_id))[0]
    resolved = repo.resolve_candidate_path(cand, require_exists=True)
    assert resolved == res.candidates[0].image_path


async def test_allow_retry_respects_cap_and_refuses_later_states(
    async_db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    db = async_db_session
    store = await _mk_store(db, name='acme-shop')
    url = f'{IMG_BASE}/retry_1.png'
    fetcher = _FakeFetcher({url: _make_square_png_bytes(label='RETRY')})
    item = await _mk_item(
        db,
        store.id,
        item_id='100000000001',
        status=WorkbenchItemStatus.AI_REJECTED.value,
        source_images=[url],
    )
    res = await _run(
        db,
        store.id,
        item.item_id,
        fetcher,
        tmp_path / 'retry_ok',
        allow_retry=True,
        automatic=True,
    )
    assert res.status is WorkbenchItemStatus.AI_REVIEWING
    await db.refresh(item)
    assert item.auto_retry_count == 1

    # allow_retry=True must never reopen AI_REVIEWING or later states.
    with pytest.raises(OrchestrationConflictError):
        await _run(
            db,
            store.id,
            item.item_id,
            fetcher,
            tmp_path / 'retry_ok',
            allow_retry=True,
        )

    capped = await _mk_item(
        db,
        store.id,
        item_id='widget-007',
        status=WorkbenchItemStatus.AI_REJECTED.value,
        source_images=[url],
    )
    capped.auto_retry_count = 2
    await db.commit()
    with pytest.raises(RetryLimitExceededError):
        await _run(
            db,
            store.id,
            capped.item_id,
            fetcher,
            tmp_path / 'retry_cap',
            allow_retry=True,
            automatic=True,
        )


def test_cross_platform_and_offline_hygiene() -> None:
    orch_text = Path(orchestrator.__file__).read_text(encoding='utf-8')
    test_text = Path(__file__).read_text(encoding='utf-8')
    os_path_token = 'os.' + 'path'
    drive_pattern = re.compile(r'(?:^|[\s\'"])[A-Za-z]:(?:\\|/(?!/))')
    exe_pattern = re.compile(r'[A-Za-z0-9_-]+\.exe\b', re.IGNORECASE)
    for content in (orch_text, test_text):
        assert os_path_token not in content
        assert not drive_pattern.search(content)
        assert not exe_pattern.search(content)
