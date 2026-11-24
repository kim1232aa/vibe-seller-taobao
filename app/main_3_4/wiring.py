"""Dependency providers and wiring helpers for the 3:4 workbench router."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
import io
import json
import logging
from pathlib import Path
from typing import Any
import zipfile

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.database import get_db
from app.main_3_4 import repository as repo
from app.main_3_4.orchestrator import (
    FetcherLike,
    OrchestrationResult,
    generate_candidates_for_item,
)
from app.main_3_4.qianniu_spec import (
    DEFAULT_MANUAL_UPLOAD_URL,
    MAX_MAIN_3_4_SLOTS,
    VERIFIED_ALL_SUCAI_ROUTE,
)
from app.main_3_4.repository import is_supported_store, store_platforms
from app.main_3_4.review import VisionReviewer
from app.main_3_4.scan_transport import CdpScanDriver
from app.main_3_4.scanner import QianniuScanTransport
from app.main_3_4.schemas import (
    GateOut,
    ManualFallbackSlotOut,
    SlotReadbackOut,
    WorkbenchItemOut,
    WritebackActionResponse,
)
from app.main_3_4.session_provider import (
    CdpConnector,
    make_session_provider,
    resolve_session_for_store,
)
from app.main_3_4.source_fetcher import HttpSourceImageFetcher
from app.main_3_4.state import HumanDecision, ItemStateSnapshot
from app.main_3_4.sucai_readback import normalize_image_url
from app.main_3_4.sucai_transport import SucaiWritebackTransport
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.main_3_4.writeback import (
    ExpectedSlotImage,
    QianniuItemSnapshot,
    SlotOccupancyEntry,
    WritebackContract,
    WritebackOutcome,
    WritebackSlotTarget,
)
from app.main_3_4.writeback_slots import (
    READBACK_UNLOCK_GATE_CODE,
    ReadbackLockState,
    combine_readback_locks,
    evaluate_readback_lock,
    parse_slot_index_from_filename,
    safe_slot_filename,
)
from app.models.main_3_4 import (
    Main34Candidate,
    Main34Item,
    Main34Writeback,
)
from app.models.store import Store
from app.vision_magpie import validate_magpie_base_url

logger = logging.getLogger(__name__)

CandidateGeneratorFn = Callable[..., Awaitable[OrchestrationResult]]
ApprovedCandidatesResolverFn = Callable[
    [AsyncSession, Main34Item], Awaitable[list[Main34Candidate]]
]


class ApprovedCandidatesResolutionError(RuntimeError):
    """Raised when multi-candidate slot ordering cannot be resolved honestly."""


def get_browser_manager() -> Any:
    """Return the runtime ``BrowserManager`` singleton (overrideable)."""
    from app.browser.manager import browser_manager  # noqa: PLC0415

    return browser_manager


def get_session_connector() -> CdpConnector | None:
    """Return an optional CDP connector override for tests (None = real)."""
    return None


async def _request_resources() -> AsyncIterator[
    list[Callable[[], Awaitable[None]]]
]:
    closers: list[Callable[[], Awaitable[None]]] = []
    try:
        yield closers
    finally:
        for close in reversed(closers):
            try:
                await close()
            except Exception:
                logger.debug('CDP session cleanup failed', exc_info=True)


def _unwrap_dep(value: Any, fallback: Callable[[], Any]) -> Any:
    return fallback() if hasattr(value, 'dependency') else value


async def _load_taobao_store(
    store_id: str | None, db: Any
) -> tuple[Store, str] | None:
    if not store_id or db is None or hasattr(db, 'dependency'):
        return None
    get_fn = getattr(db, 'get', None)
    if not callable(get_fn):
        return None
    store = await get_fn(Store, store_id)
    if store is None or not is_supported_store(store):
        return None
    platform_id = next(
        (p for p in store_platforms(store) if p in ('taobao', 'tmall')),
        'taobao',
    )
    return store, platform_id


def get_vision_reviewer() -> VisionReviewer | None:
    """Build ``MagpieVisionReviewer`` when Magpie key + https base exist."""
    key = vision.get_magpie_api_key()
    base = vision.get_magpie_base_url()
    if not key or not base:
        return None
    try:
        validate_magpie_base_url(base)
    except vision.VisionConfigError:
        return None
    return MagpieVisionReviewer()


class _ExternalGuardedSucaiTransport(SucaiWritebackTransport):
    """Writeback transport enforcing ``assert_external_action_allowed`` gates."""

    def __init__(self, driver: Any, *, session: Any, store_name: str = ''):
        super().__init__(driver, store_name=store_name)
        self._external_session = session

    def _guard(self, action: str) -> None:
        from app.browser.external_cdp import (  # noqa: PLC0415
            assert_external_action_allowed,
        )

        assert_external_action_allowed(self._external_session, action)

    async def read_item_snapshot(self, store_id: str, item_id: str):
        self._guard('navigate_own_tab')
        return await super().read_item_snapshot(store_id, item_id)

    async def write_main_3_4(
        self, store_id: str, item_id: str, image_path: str, session: Any
    ):
        self._guard('upload_file')
        return await super().write_main_3_4(
            store_id, item_id, image_path, session
        )

    async def write_main_3_4_many(
        self, store_id: str, item_id: str, image_paths: Any, session: Any
    ):
        self._guard('upload_file')
        return await super().write_main_3_4_many(
            store_id, item_id, image_paths, session
        )

    async def reload_and_read_snapshot(self, store_id: str, item_id: str):
        self._guard('reload_own_tab')
        return await super().reload_and_read_snapshot(store_id, item_id)


async def get_writeback_contract(
    store_id: str | None = None,
    db: AsyncSession | None = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
    connector: CdpConnector | None = Depends(get_session_connector),
    _closers: list[Callable[[], Awaitable[None]]] | None = Depends(
        _request_resources
    ),
) -> WritebackContract:
    """Dependency hook for verified writeback route + session; fail-closed."""
    resolved = await _load_taobao_store(store_id, db)
    if resolved is None:
        return WritebackContract()
    store, platform_id = resolved
    resolved_manager = _unwrap_dep(manager, get_browser_manager)
    resolved_connector = _unwrap_dep(connector, get_session_connector)

    opened, cleanup = await resolve_session_for_store(
        store,
        manager=resolved_manager,
        connector=resolved_connector,
    )
    if opened is None:
        return WritebackContract()
    if isinstance(_closers, list) and cleanup is not None:
        _closers.append(cleanup)

    if opened.session.external:
        from app.browser.external_cdp import (  # noqa: PLC0415
            assert_external_action_allowed,
        )

        assert_external_action_allowed(opened.session, 'open_tab')
        transport: SucaiWritebackTransport = _ExternalGuardedSucaiTransport(
            opened.driver, session=opened.session, store_name=store.name
        )
    else:
        transport = SucaiWritebackTransport(
            opened.driver, store_name=store.name
        )

    return WritebackContract(
        transport=transport,
        verified_route=VERIFIED_ALL_SUCAI_ROUTE,
        session_provider=make_session_provider(
            opened, manager=resolved_manager, platform_id=platform_id
        ),
        manual_upload_url=DEFAULT_MANUAL_UPLOAD_URL,
    )


async def get_scan_driver(
    store_id: str | None = None,
    db: AsyncSession | None = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
    connector: CdpConnector | None = Depends(get_session_connector),
    _closers: list[Callable[[], Awaitable[None]]] | None = Depends(
        _request_resources
    ),
) -> CdpScanDriver | QianniuScanTransport | None:
    """Dependency hook for an authenticated CDP scan driver; fail-closed."""
    resolved = await _load_taobao_store(store_id, db)
    if resolved is None:
        return None
    store, _platform_id = resolved
    resolved_manager = _unwrap_dep(manager, get_browser_manager)
    resolved_connector = _unwrap_dep(connector, get_session_connector)

    opened, cleanup = await resolve_session_for_store(
        store,
        manager=resolved_manager,
        connector=resolved_connector,
    )
    if opened is None:
        return None
    if isinstance(_closers, list) and cleanup is not None:
        _closers.append(cleanup)
    if opened.session.external:
        from app.browser.external_cdp import (  # noqa: PLC0415
            assert_external_action_allowed,
        )

        assert_external_action_allowed(opened.session, 'open_tab')
    return opened.driver


def get_source_fetcher() -> FetcherLike:
    """Dependency hook for source-image downloads; defaults to SSRF-safe httpx."""
    return HttpSourceImageFetcher()


def get_candidate_generator() -> CandidateGeneratorFn:
    """Dependency hook returning the candidate generation orchestrator."""
    return generate_candidates_for_item


async def default_approved_candidates_for_item(
    db: AsyncSession,
    item: Main34Item,
) -> list[Main34Candidate]:
    """Resolve all human-approved candidates sorted by ``slot_index``.

    Seam for M34's ``repo.approved_candidates_for_item(db, item)``: delegates
    directly once M34 is merged. Before M34 merges, reads approved rows from DB
    ordered by ``slot_index`` (column or ``1_<itemId>_<n>.<ext>`` filename),
    and raises :class:`ApprovedCandidatesResolutionError` instead of silently
    collapsing multiple approved candidates to a single image.
    """
    m34_resolver = getattr(repo, 'approved_candidates_for_item', None)
    if callable(m34_resolver):
        return list(await m34_resolver(db, item))

    rows = list(
        (
            await db.execute(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id == item.id)
                .order_by(Main34Candidate.created_at.desc())
            )
        ).scalars()
    )
    approved = [
        row
        for row in rows
        if (repo.parse_json_dict(row.human_review) or {}).get('decision')
        == 'approve'
    ]
    if len(approved) <= 1:
        return approved

    by_slot: dict[int, Main34Candidate] = {}
    unresolved: list[str] = []
    for row in approved:
        raw_slot = getattr(row, 'slot_index', None)
        slot_idx = (
            raw_slot
            if isinstance(raw_slot, int) and 1 <= raw_slot <= MAX_MAIN_3_4_SLOTS
            else parse_slot_index_from_filename(row.image_path)
        )
        if slot_idx is None:
            unresolved.append(row.candidate_id)
            continue
        by_slot.setdefault(slot_idx, row)

    if unresolved:
        raise ApprovedCandidatesResolutionError(
            'M34 approved_candidates_for_item / slot_index is unavailable and '
            f'{len(unresolved)} approved candidate(s) lack determinable '
            '1_<itemId>_<n>.jpg slot indices; refusing to collapse to a '
            'single image'
        )
    return [by_slot[idx] for idx in sorted(by_slot)]


def get_approved_candidates_resolver() -> ApprovedCandidatesResolverFn:
    """Dependency hook for resolving ordered human-approved item candidates."""
    return default_approved_candidates_for_item


def monotonic_iso_clock(after_iso: str | None) -> Callable[[], str]:
    """Return a clock strictly later than *after_iso* for ordered retries."""

    def _clock() -> str:
        now_dt = datetime.now(UTC)
        if after_iso:
            try:
                prev_dt = datetime.fromisoformat(after_iso)
                if prev_dt.tzinfo is None:
                    prev_dt = prev_dt.replace(tzinfo=UTC)
                if now_dt <= prev_dt:
                    now_dt = prev_dt + timedelta(microseconds=1)
            except ValueError:
                pass
        return now_dt.isoformat()

    return _clock


def format_scan_error_detail(exc: Any) -> str:
    """Format ``<CODE>: <evidence>`` for ScanResponse.detail."""
    evidence = (getattr(exc, 'evidence', '') or '').strip()
    message = (getattr(exc, 'message', '') or '').strip()
    code = getattr(getattr(exc, 'code', None), 'value', 'SCAN_ERROR')
    reason = evidence or message or 'scan failed'
    return f'{code}: {reason}'


def archive_url(store_id: str, item_id: str) -> str:
    """Return canonical ZIP archive endpoint URL for approved candidates."""
    return f'/api/stores/{store_id}/main-3-4/items/{item_id}/candidates/archive'


def _extract_source_urls(item: Main34Item) -> list[str]:
    urls: list[str] = []
    for entry in repo.parse_json_list(item.source_images):
        if isinstance(entry, str) and entry.strip():
            urls.append(entry.strip())
        elif isinstance(entry, dict):
            for key in ('url', 'src', 'picture_path', 'image_url'):
                raw = entry.get(key)
                if isinstance(raw, str) and raw.strip():
                    urls.append(raw.strip())
                    break
    return urls


def candidate_slot_index(
    candidate: Main34Candidate,
    *,
    fallback: int,
) -> int:
    """Return 1..5 slot index from M34 column, filename, or fallback."""
    raw = getattr(candidate, 'slot_index', None)
    if isinstance(raw, int) and 1 <= raw <= MAX_MAIN_3_4_SLOTS:
        return raw
    parsed = parse_slot_index_from_filename(candidate.image_path)
    return parsed if parsed is not None else fallback


def _resolve_source_index(
    candidate: Main34Candidate,
    source_urls: Sequence[str],
    slot_index: int,
) -> tuple[int, str | None]:
    refs = [
        str(entry).strip()
        for entry in repo.parse_json_list(candidate.reference_images)
        if isinstance(entry, str) and entry.strip()
    ]
    if refs:
        ref_norm = normalize_image_url(refs[0])
        for idx, src in enumerate(source_urls, start=1):
            if src == refs[0] or (
                ref_norm and normalize_image_url(src) == ref_norm
            ):
                return idx, src
        return slot_index, refs[0]
    if 1 <= slot_index <= len(source_urls):
        return slot_index, source_urls[slot_index - 1]
    return slot_index, None


def build_slot_targets(
    store_id: str,
    item: Main34Item,
    candidates: Sequence[Main34Candidate],
) -> tuple[tuple[WritebackSlotTarget, ...], list[ManualFallbackSlotOut]]:
    """Build slot-sorted writeback targets and manual fallback metadata."""
    source_urls = _extract_source_urls(item)
    paired = [
        (candidate_slot_index(cand, fallback=idx), cand)
        for idx, cand in enumerate(candidates, start=1)
    ]
    paired.sort(key=lambda pair: pair[0])

    targets: list[WritebackSlotTarget] = []
    manual_slots: list[ManualFallbackSlotOut] = []
    for slot_idx, cand in paired:
        fname = safe_slot_filename(
            item.item_id, slot_idx, fallback_path=cand.image_path
        )
        src_idx, src_url = _resolve_source_index(cand, source_urls, slot_idx)
        dl_url = (
            f'/api/stores/{store_id}/main-3-4/candidates/'
            f'{cand.candidate_id}/download'
        )
        targets.append(
            WritebackSlotTarget(
                slot_index=slot_idx,
                candidate_id=cand.candidate_id,
                image_path=cand.image_path,
                filename=fname,
                source_index=src_idx,
                source_image_url=src_url,
            )
        )
        manual_slots.append(
            ManualFallbackSlotOut(
                slot_index=slot_idx,
                candidate_id=cand.candidate_id,
                filename=fname,
                source_index=src_idx,
                source_image_url=src_url,
                download_url=dl_url,
            )
        )
    return tuple(targets), manual_slots


def parse_item_slot_occupancy(
    item: Main34Item,
) -> tuple[tuple[SlotOccupancyEntry, ...] | None, bool]:
    """Read authoritative ``item.slot_occupancy`` (None => unknown, not empty)."""
    raw = getattr(item, 'slot_occupancy', None)
    if raw is None:
        return None, True
    parsed = repo.parse_json_list(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, list) or not parsed:
        return None, True
    entries: list[SlotOccupancyEntry] = []
    for item_entry in parsed:
        if isinstance(item_entry, SlotOccupancyEntry):
            entries.append(item_entry)
        elif isinstance(item_entry, dict):
            slot_idx = item_entry.get('slot_index')
            if isinstance(slot_idx, int):
                entries.append(
                    SlotOccupancyEntry(
                        slot_index=slot_idx,
                        occupied=bool(item_entry.get('occupied')),
                        url=item_entry.get('url') or None,
                        width=item_entry.get('width'),
                        height=item_entry.get('height'),
                    )
                )
    if not entries:
        return None, True
    entries.sort(key=lambda e: e.slot_index)
    return tuple(entries), False


def snapshot_to_slot_occupancy_json(snapshot: QianniuItemSnapshot) -> str:
    """Serialize post-readback 5-slot occupancy for ``Main34Item.slot_occupancy``."""
    if snapshot.slot_occupancy:
        rows = [
            entry.model_dump(mode='json')
            for entry in sorted(
                snapshot.slot_occupancy, key=lambda e: e.slot_index
            )
        ]
        return json.dumps(rows, ensure_ascii=False)
    by_slot: dict[int, dict[str, Any]] = {}
    for idx, img in enumerate(snapshot.images_3_4, start=1):
        slot_idx = (
            img.slot_index
            if img.slot_index is not None
            and 1 <= img.slot_index <= MAX_MAIN_3_4_SLOTS
            else idx
        )
        if 1 <= slot_idx <= MAX_MAIN_3_4_SLOTS:
            by_slot[slot_idx] = {
                'slot_index': slot_idx,
                'occupied': True,
                'url': img.url,
                'width': img.width,
                'height': img.height,
            }
    rows = [
        by_slot.get(
            slot_idx,
            {
                'slot_index': slot_idx,
                'occupied': False,
                'url': None,
                'width': None,
                'height': None,
            },
        )
        for slot_idx in range(1, MAX_MAIN_3_4_SLOTS + 1)
    ]
    return json.dumps(rows, ensure_ascii=False)


def multi_candidate_snapshot(
    item: Main34Item,
    candidates: Sequence[Main34Candidate],
) -> ItemStateSnapshot:
    """Build ItemStateSnapshot requiring every target candidate to be approved."""
    base = repo.snapshot_from_records(item, candidates[0])
    all_approved = all(
        (repo.parse_json_dict(c.human_review) or {}).get('decision')
        == HumanDecision.APPROVE.value
        for c in candidates
    )
    return ItemStateSnapshot(
        status=base.status,
        auto_retry_count=base.auto_retry_count,
        max_auto_retries=base.max_auto_retries,
        ai_outcome=base.ai_outcome,
        human_decision=HumanDecision.APPROVE if all_approved else None,
        readback_outcome=base.readback_outcome,
    )


async def resolve_target_candidates(
    db: AsyncSession,
    item: Main34Item,
    *,
    candidate_id: str | None,
    candidate_ids: Sequence[str] | None,
    resolve_approved: ApprovedCandidatesResolverFn,
) -> list[Main34Candidate]:
    """Resolve single, explicit multi, or all approved candidates for writeback."""
    if candidate_id:
        return [await repo.target_candidate(db, item, candidate_id)]
    if candidate_ids:
        seen: set[str] = set()
        selected: list[Main34Candidate] = []
        for cid in candidate_ids:
            clean = cid.strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            selected.append(await repo.target_candidate(db, item, clean))
        if not selected:
            raise HTTPException(
                status_code=400, detail='candidate_ids cannot be empty'
            )
        selected.sort(
            key=lambda c: candidate_slot_index(c, fallback=MAX_MAIN_3_4_SLOTS)
        )
        return selected
    approved = await resolve_approved(db, item)
    if approved:
        return list(approved)
    return [await repo.target_candidate(db, item, None)]


def serialize_after_snapshot(
    outcome: WritebackOutcome,
    *,
    manual_slots: Sequence[ManualFallbackSlotOut],
    archive_link: str,
    candidate_ids: Sequence[str],
) -> str:
    """Serialize ``after_snapshot`` JSON keeping base fields + per-slot evidence."""
    payload: dict[str, Any] = (
        outcome.after_snapshot.model_dump(mode='json')
        if outcome.after_snapshot is not None
        else {}
    )
    if outcome.per_slot:
        payload['per_slot'] = [
            slot.model_dump(mode='json') for slot in outcome.per_slot
        ]
    if outcome.expected_slots:
        payload['expected_slots'] = [
            exp.model_dump(mode='json') for exp in outcome.expected_slots
        ]
    if outcome.write_mode:
        payload['write_mode'] = outcome.write_mode
    if outcome.write_mode_detail:
        payload['write_mode_detail'] = outcome.write_mode_detail
    if outcome.occupancy_note:
        payload['occupancy_note'] = outcome.occupancy_note
    if archive_link:
        payload['archive_url'] = archive_link
    if manual_slots:
        payload['manual_slots'] = [
            slot.model_dump(mode='json') for slot in manual_slots
        ]
    if candidate_ids:
        payload['candidate_ids'] = list(candidate_ids)
    return json.dumps(payload, ensure_ascii=False)


def extract_expected_slots_from_wb(
    wb: Main34Writeback | None,
    *,
    candidate_id: str | None,
    targets: Sequence[WritebackSlotTarget],
) -> tuple[ExpectedSlotImage, ...]:
    """Restore persisted per-slot expectations from ``wb.after_snapshot``.

    When ``wb`` recorded a multi-slot writeback batch containing ``candidate_id``,
    keep the full batch's ``expected_slots`` so a legacy single-``candidate_id``
    readback request never skips verifying sibling slots or marks an item done
    while another slot in the batch is missing.
    """
    if wb is not None and wb.after_snapshot:
        raw_after = repo.parse_json_dict(wb.after_snapshot) or {}
        raw_expected = raw_after.get('expected_slots')
        if isinstance(raw_expected, list) and raw_expected:
            parsed: list[ExpectedSlotImage] = []
            for entry in raw_expected:
                if isinstance(entry, dict):
                    try:
                        parsed.append(ExpectedSlotImage.model_validate(entry))
                    except ValueError:
                        continue
            if parsed:
                batch_ids = {
                    exp.candidate_id for exp in parsed if exp.candidate_id
                }
                if (
                    candidate_id is None
                    or candidate_id in batch_ids
                    or wb.candidate_id == candidate_id
                ):
                    return tuple(parsed)
    if len(targets) > 1:
        return tuple(
            ExpectedSlotImage(
                slot_index=t.slot_index,
                candidate_id=t.candidate_id,
                local_path=t.image_path,
            )
            for t in targets
        )
    return ()


def build_action_response(
    outcome: WritebackOutcome,
    *,
    store_id: str,
    item_id: str,
    primary_candidate: Main34Candidate,
    writeback: Main34Writeback | None,
    item_out: WorkbenchItemOut,
    manual_upload_url: str,
    manual_slots: list[ManualFallbackSlotOut],
) -> WritebackActionResponse:
    """Build enriched ``WritebackActionResponse`` with per-slot & fallback fields."""
    archive_link = archive_url(store_id, item_id)
    download_url = (
        f'/api/stores/{store_id}/main-3-4/candidates/'
        f'{primary_candidate.candidate_id}/download'
    )
    gate_out = (
        GateOut(
            code=outcome.gate.code.value,
            resolution=outcome.gate.resolution.value,
            detail=outcome.gate.detail,
            download_path=outcome.gate.download_path,
            download_url=download_url,
            archive_url=archive_link,
            manual_upload_url=outcome.gate.manual_upload_url,
            manual_slots=manual_slots,
        )
        if outcome.gate is not None
        else None
    )
    per_slot_out = [
        SlotReadbackOut.model_validate(slot.model_dump(mode='json'))
        for slot in outcome.per_slot
    ]
    return WritebackActionResponse(
        gate_resolution=outcome.resolution.value,
        readback_status=outcome.readback_status.value,
        auto_reupload_allowed=outcome.auto_reupload_allowed,
        gate=gate_out,
        download_path=primary_candidate.image_path,
        download_url=download_url,
        archive_url=archive_link,
        manual_upload_url=manual_upload_url,
        manual_slots=manual_slots,
        per_slot=per_slot_out,
        write_mode=outcome.write_mode,
        write_mode_detail=outcome.write_mode_detail,
        occupancy_note=outcome.occupancy_note,
        writeback=(
            repo.writeback_to_out(writeback) if writeback is not None else None
        ),
        item=item_out,
    )


def resolve_and_pack_archive(
    entries: Sequence[tuple[Main34Candidate, int]],
    item_id: str,
) -> bytes:
    """Resolve contained paths and build a ZIP archive (run via ``to_thread``)."""
    resolved: list[tuple[Path, str]] = []
    for candidate, slot_idx in entries:
        path = repo.resolve_candidate_path(candidate, require_exists=True)
        arcname = safe_slot_filename(
            item_id, slot_idx, fallback_path=candidate.image_path
        )
        resolved.append((path, arcname))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path, arcname in resolved:
            zf.writestr(arcname, file_path.read_bytes())
    return buf.getvalue()


def _row_touches_candidate(row: Main34Writeback, candidate_id: str) -> bool:
    if row.gate_code == READBACK_UNLOCK_GATE_CODE:
        return True
    if row.candidate_id == candidate_id:
        return True
    after = repo.parse_json_dict(row.after_snapshot) or {}
    batch_ids = after.get('candidate_ids')
    return isinstance(batch_ids, list) and candidate_id in batch_ids


async def resolve_item_readback_lock(
    db: AsyncSession,
    workbench_item_id: str,
    candidate_ids: Sequence[str] = (),
) -> tuple[ReadbackLockState, list[Main34Writeback]]:
    """Compute fact-based readback lock across item and candidate histories.

    Queries all ``Main34Writeback`` rows ordered deterministically by
    ``(created_at, writeback_id)`` and evaluates item-level and each candidate's
    history without ``or`` short-circuiting: if any scope is locked, the item
    is locked.
    """
    rows = list(
        (
            await db.execute(
                select(Main34Writeback)
                .where(Main34Writeback.workbench_item_id == workbench_item_id)
                .order_by(
                    Main34Writeback.created_at.asc(),
                    Main34Writeback.writeback_id.asc(),
                )
            )
        ).scalars()
    )
    states = [evaluate_readback_lock(rows)]
    for cid in candidate_ids:
        cand_rows = [r for r in rows if _row_touches_candidate(r, cid)]
        if cand_rows:
            states.append(evaluate_readback_lock(cand_rows))
    return combine_readback_locks(*states), rows


def _is_meaningful_readback_row(row: Main34Writeback) -> bool:
    if row.gate_code == READBACK_UNLOCK_GATE_CODE:
        return False
    if row.status in ('readback_failed', 'pending_publish', 'done'):
        return True
    if row.expected_url or row.expected_image_id:
        return True
    after = repo.parse_json_dict(row.after_snapshot) or {}
    return bool(after.get('expected_slots'))


def select_readback_writeback(
    all_rows: Sequence[Main34Writeback],
    *,
    candidate_ids: Sequence[str],
    explicit_candidate_id: str | None,
) -> Main34Writeback | None:
    """Pick the active writeback context for ``POST /readback`` without ``or`` gaps."""
    desc = list(reversed(all_rows))
    if not desc:
        return None
    if explicit_candidate_id:
        cand_rows = [
            r for r in desc if _row_touches_candidate(r, explicit_candidate_id)
        ]
        for row in cand_rows:
            if _is_meaningful_readback_row(row):
                return row
    for row in desc:
        if _is_meaningful_readback_row(row):
            return row
    for row in desc:
        if row.gate_code != READBACK_UNLOCK_GATE_CODE:
            return row
    return desc[0]
