"""Helper routines split from ``orchestrator`` to keep modules focused."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.main_3_4.generator import ExtensionMethod
from app.main_3_4.slot_state import format_slot_failures_error
from app.main_3_4.slot_utils import (
    extract_source_url,
    format_extend_generation_note,
    invoke_source_fetcher,
)
from app.main_3_4.state import (
    ItemStateSnapshot,
    WorkbenchItemStatus,
    start_generation,
    transition,
)
from app.models.main_3_4 import Main34Candidate, Main34Item


async def fetch_extra_references(
    entries: Sequence[Any],
    fetcher: Any,
    *,
    primary_url: str,
    fail_fn: Callable[[str, Any, str], Any],
    reasons: Any,
) -> tuple[list[str], list[bytes]] | Any:
    """Fetch additional reference URLs in order; return SlotFailure on error."""
    urls: list[str] = []
    raw_list: list[bytes] = []
    for entry in entries:
        extra_url = extract_source_url(entry)
        if extra_url is None:
            return fail_fn(
                primary_url,
                reasons.INVALID_SOURCE_ENTRY,
                'Reference entry missing URL',
            )
        try:
            got = await invoke_source_fetcher(fetcher, extra_url)
        except Exception as exc:
            detail = str(exc).strip() or type(exc).__name__
            return fail_fn(extra_url, reasons.FETCH_FAILED, detail)
        if not got:
            return fail_fn(
                extra_url,
                reasons.EMPTY_SOURCE_BYTES,
                'Reference fetcher returned 0 bytes',
            )
        urls.append(extra_url)
        raw_list.append(got)
    return urls, raw_list


async def persist_zero_usable_failure(
    db: AsyncSession,
    item: Main34Item,
    snap: ItemStateSnapshot,
    attempted_count: int,
    failures: Sequence[Any],
    reason: Any,
    prefix: str,
    now_iso: str,
    *,
    retryable_statuses: frozenset[WorkbenchItemStatus],
    resume_missing_statuses: frozenset[WorkbenchItemStatus],
    error_cls: type[Exception],
) -> None:
    """Persist honest failure status when zero slots produced candidates."""
    detail = (
        format_slot_failures_error(
            prefix, produced=0, attempted=attempted_count, failures=failures
        )
        if failures
        else f'{prefix}: item {item.item_id!r} has 0 eligible slots to generate'
    )
    if snap.status in (
        WorkbenchItemStatus.MISSING_3_4,
        *retryable_statuses,
        *resume_missing_statuses,
    ):
        target_status = snap.status
    else:
        base = (
            snap
            if snap.status == WorkbenchItemStatus.GENERATING
            else start_generation(snap, automatic=False)
        )
        target_status = transition(base, WorkbenchItemStatus.MISSING_3_4).status
    item.status = target_status.value
    item.last_error = detail
    item.updated_at = now_iso
    await db.commit()
    await db.refresh(item)
    raise error_cls(
        reason,
        detail,
        item_id=item.item_id,
        status=target_status,
        failed_slots=failures,
    )


async def persist_one_slot_candidate(
    db: AsyncSession,
    item: Main34Item,
    prod: Any,
    reusable_by_slot: Any,
    cfg: Any,
) -> Any:
    existing = reusable_by_slot.get(prod.slot_index)
    if existing is not None and prod.reused_existing:
        if existing.slot_index is None:
            existing.slot_index = prod.slot_index
            await db.commit()
            await db.refresh(existing)
        return prod.model_copy(update={'candidate_id': existing.candidate_id})

    method = prod.method or ExtensionMethod.FLAT_GRADIENT
    note = format_extend_generation_note(
        method, switched_from=prod.switched_from, retry_count=prod.retry_count
    )
    refs = (
        list(prod.reference_urls) if prod.reference_urls else [prod.source_url]
    )
    cand = Main34Candidate(
        workbench_item_id=item.id,
        store_id=item.store_id,
        item_id=item.item_id,
        slot_index=prod.slot_index,
        task_id=cfg.task_id,
        image_path=str(prod.image_path),
        prompt_version=cfg.prompt_version,
        model=cfg.model,
        generation_method='extend',
        generation_note=note,
        risk='none',
        retry_count=prod.retry_count,
        target_aspect=prod.target_aspect,
        reference_images=json.dumps(refs, ensure_ascii=False),
        created_at=cfg.now_iso,
    )
    db.add(cand)
    await db.commit()
    await db.refresh(cand)
    return prod.model_copy(update={'candidate_id': cand.candidate_id})
