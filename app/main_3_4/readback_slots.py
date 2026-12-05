"""Per-slot pre-write alignment checks and post-reload readback verification.

Reuses :func:`~app.main_3_4.sucai_readback.images_match_identity`,
:func:`~app.main_3_4.sucai_readback.verify_sucai_readback`, and 3:4 ratio
validation from ``app.main_3_4.sucai_readback`` without duplicating URL/CDN
identity matching.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from app.main_3_4.qianniu_spec import MAX_MAIN_3_4_SLOTS
from app.main_3_4.sucai_readback import (
    ReadbackMismatchReason,
    _is_portrait_3_4,
    _match_slot_identities,
    images_match_identity,
    verify_sucai_readback,
)
from app.main_3_4.writeback_slots import (
    ExpectedSlotImage,
    MeasuredSlotImage,
    QianniuItemSnapshot,
    ReadbackStatus,
    SlotOccupancyEntry,
    SlotReadbackResult,
    WritebackGateCode,
    WritebackSlotTarget,
    build_error_per_slot,
    safe_slot_filename,
)
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE

MISSING_OCCUPANCY_LIVE_NOTE = '工作台无格位记录，以写入前现场读取为准'
INFERRED_SINGLE_SLOT_NOTE = '格号未知，按第一个空位处理'


@dataclass(frozen=True)
class PrewriteSlotCheckResult:
    """Result of pre-write slot alignment and 5-slot capacity verification."""

    ok: bool
    gate_code: WritebackGateCode | None = None
    detail: str | None = None
    occupancy_note: str | None = None
    resolved_targets: tuple[WritebackSlotTarget, ...] = ()


@dataclass(frozen=True)
class MultiSlotReadbackEvaluation:
    """Structured per-slot post-reload readback verification outcome."""

    status: ReadbackStatus
    error: str | None
    per_slot: tuple[SlotReadbackResult, ...]
    dimensions_pending: bool = False


def _extract_live_occupancy_map(
    snapshot: QianniuItemSnapshot,
) -> dict[int, MeasuredSlotImage] | None:
    """Map occupied 1..5 slot indices to measured images when available."""
    if snapshot.slot_occupancy:
        img_by_slot = {
            img.slot_index: img
            for img in snapshot.images_3_4
            if img.slot_index is not None
        }
        out: dict[int, MeasuredSlotImage] = {}
        for entry in snapshot.slot_occupancy:
            if not entry.occupied:
                continue
            matched = img_by_slot.get(entry.slot_index)
            if matched is None and entry.url:
                probe = MeasuredSlotImage(url=entry.url)
                matched = next(
                    (
                        img
                        for img in snapshot.images_3_4
                        if images_match_identity(probe, img)
                    ),
                    None,
                )
            if matched is not None:
                out[entry.slot_index] = matched.model_copy(
                    update={'slot_index': entry.slot_index}
                )
            else:
                out[entry.slot_index] = MeasuredSlotImage(
                    url=entry.url or '',
                    width=entry.width,
                    height=entry.height,
                    slot_index=entry.slot_index,
                )
        return out

    if any(img.slot_index is not None for img in snapshot.images_3_4):
        return {
            img.slot_index: img
            for img in snapshot.images_3_4
            if img.slot_index is not None
        }
    return None


def check_prewrite_slots(
    before: QianniuItemSnapshot,
    targets: Sequence[WritebackSlotTarget],
    *,
    recorded_slot_occupancy: Sequence[SlotOccupancyEntry] | None = None,
    recorded_occupancy_missing: bool = False,
) -> PrewriteSlotCheckResult:
    """Verify workbench vs Qianniu occupancy alignment and 5-slot capacity.

    ``recorded_slot_occupancy`` (from ``Main34Item.slot_occupancy``) is the
    single source of truth for previously recorded slot state. When it is
    ``None`` (legacy/unscanned), we never assume all 5 slots are empty: we use
    the live pre-write snapshot and record ``MISSING_OCCUPANCY_LIVE_NOTE``; if
    live data also lacks occupancy/empty-slot counts, we fail closed.
    """
    live_by_slot = _extract_live_occupancy_map(before)
    filled_count = (
        len(live_by_slot)
        if live_by_slot is not None
        else len(before.images_3_4)
    )
    occupancy_note: str | None = None

    if recorded_slot_occupancy:
        rec_by_slot = {
            e.slot_index: MeasuredSlotImage(
                url=e.url or '',
                width=e.width,
                height=e.height,
                slot_index=e.slot_index,
            )
            for e in recorded_slot_occupancy
            if e.occupied
        }
        rec_slots = sorted(rec_by_slot)
        if live_by_slot is not None:
            live_slots = sorted(live_by_slot)
            if rec_slots != live_slots:
                added = sorted(set(live_slots) - set(rec_slots))
                missing = sorted(set(rec_slots) - set(live_slots))
                return PrewriteSlotCheckResult(
                    ok=False,
                    gate_code=WritebackGateCode.ITEM_MISMATCH,
                    detail=(
                        f'Qianniu filled 3:4 slots {live_slots} differ from '
                        f'workbench recorded slot_occupancy {rec_slots} '
                        f'(added={added}, missing={missing}); re-scan before '
                        'writeback'
                    ),
                )
            for slot_idx in rec_slots:
                rec_img = rec_by_slot[slot_idx]
                live_img = live_by_slot[slot_idx]
                if (
                    rec_img.url
                    and live_img.url
                    and not images_match_identity(rec_img, live_img)
                ):
                    return PrewriteSlotCheckResult(
                        ok=False,
                        gate_code=WritebackGateCode.ITEM_MISMATCH,
                        detail=(
                            f'Slot {slot_idx} image on Qianniu '
                            f'({live_img.url}) differs from workbench '
                            f'recorded slot_occupancy ({rec_img.url}); '
                            're-scan before writeback'
                        ),
                    )
        else:
            if len(before.images_3_4) != len(rec_slots):
                return PrewriteSlotCheckResult(
                    ok=False,
                    gate_code=WritebackGateCode.ITEM_MISMATCH,
                    detail=(
                        f'Qianniu currently has {len(before.images_3_4)} '
                        f'filled 3:4 slot(s), but workbench recorded '
                        f'{len(rec_slots)} occupied slot(s) {rec_slots}; '
                        're-scan before writeback'
                    ),
                )
            rec_imgs = [rec_by_slot[s] for s in rec_slots if rec_by_slot[s].url]
            if rec_imgs:
                unmatched, _ = _match_slot_identities(
                    rec_imgs, before.images_3_4
                )
                if unmatched:
                    return PrewriteSlotCheckResult(
                        ok=False,
                        gate_code=WritebackGateCode.ITEM_MISMATCH,
                        detail=(
                            'Qianniu existing 3:4 image(s) do not match '
                            'workbench recorded slot_occupancy '
                            f'(missing={[i.url for i in unmatched]}); '
                            're-scan before writeback'
                        ),
                    )
    elif recorded_occupancy_missing:
        if live_by_slot is not None or before.empty_slot_count is not None:
            occupancy_note = MISSING_OCCUPANCY_LIVE_NOTE
        else:
            return PrewriteSlotCheckResult(
                ok=False,
                gate_code=WritebackGateCode.ITEM_MISMATCH,
                detail=(
                    '工作台无格位记录，且千牛写入前现场快照未返回格位占用'
                    '或空位数，无法确认安全空位；请先重新盘点或人工确认'
                ),
                occupancy_note='工作台无格位记录且现场无法确认格位',
            )

    effective_targets = tuple(targets)
    inferred_targets = [t for t in effective_targets if t.slot_inferred]
    has_known_occupancy = bool(recorded_slot_occupancy) or (
        live_by_slot is not None
    )
    if len(effective_targets) > 1 and inferred_targets and has_known_occupancy:
        return PrewriteSlotCheckResult(
            ok=False,
            gate_code=WritebackGateCode.ITEM_MISMATCH,
            detail=(
                f'{len(effective_targets)} candidate images lack '
                '1_<itemId>_<n>.jpg slot indices while slot_occupancy is '
                f'known; refusing to fabricate slot positions 1..'
                f'{len(effective_targets)}'
            ),
            occupancy_note=occupancy_note,
        )

    if len(effective_targets) == 1 and effective_targets[0].slot_inferred:
        if live_by_slot is not None:
            occupied_slots = set(live_by_slot)
        elif recorded_slot_occupancy:
            occupied_slots = {
                e.slot_index for e in recorded_slot_occupancy if e.occupied
            }
        else:
            occupied_slots = set(range(1, len(before.images_3_4) + 1))
        first_empty = next(
            (
                s
                for s in range(1, MAX_MAIN_3_4_SLOTS + 1)
                if s not in occupied_slots
            ),
            None,
        )
        if first_empty is not None:
            t0 = effective_targets[0]
            effective_targets = (
                replace(
                    t0,
                    slot_index=first_empty,
                    filename=safe_slot_filename(
                        before.item_id,
                        first_empty,
                        fallback_path=t0.image_path,
                    ),
                    source_index=first_empty,
                ),
            )
            slot_note = f'{INFERRED_SINGLE_SLOT_NOTE}（第{first_empty}格）'
            occupancy_note = (
                f'{occupancy_note}；{slot_note}'
                if occupancy_note
                else slot_note
            )

    if live_by_slot is not None:
        collisions = sorted({
            target.slot_index
            for target in effective_targets
            if target.slot_index in live_by_slot
        })
        if collisions:
            return PrewriteSlotCheckResult(
                ok=False,
                gate_code=WritebackGateCode.ITEM_MISMATCH,
                detail=(
                    f'Target slot(s) {collisions} are already filled on '
                    'Qianniu; existing filled slots must not be overwritten'
                ),
                occupancy_note=occupancy_note,
            )

    requested_count = len(effective_targets)
    if requested_count <= 0:
        return PrewriteSlotCheckResult(
            ok=False,
            gate_code=WritebackGateCode.ITEM_MISMATCH,
            detail='No candidate slots provided for writeback',
            occupancy_note=occupancy_note,
        )

    if (
        filled_count >= MAX_MAIN_3_4_SLOTS
        or filled_count + requested_count > MAX_MAIN_3_4_SLOTS
    ):
        return PrewriteSlotCheckResult(
            ok=False,
            gate_code=WritebackGateCode.ALREADY_HAS_3_4,
            detail=(
                f'Item already has {filled_count} 3:4 main image(s) on '
                f'Qianniu; adding {requested_count} slot(s) exceeds the '
                f'{MAX_MAIN_3_4_SLOTS}-slot limit'
            ),
            occupancy_note=occupancy_note,
        )

    if before.empty_slot_count is not None:
        if before.empty_slot_count <= 0:
            return PrewriteSlotCheckResult(
                ok=False,
                gate_code=WritebackGateCode.ALREADY_HAS_3_4,
                detail=(
                    'Item has 0 empty 3:4 slots left on Qianniu '
                    f'(filled={filled_count})'
                ),
                occupancy_note=occupancy_note,
            )
        if before.empty_slot_count < requested_count:
            return PrewriteSlotCheckResult(
                ok=False,
                gate_code=WritebackGateCode.ITEM_MISMATCH,
                detail=(
                    f'Qianniu reports only {before.empty_slot_count} empty '
                    f'3:4 slot(s), fewer than requested {requested_count}'
                ),
                occupancy_note=occupancy_note,
            )

    return PrewriteSlotCheckResult(
        ok=True,
        occupancy_note=occupancy_note,
        resolved_targets=effective_targets,
    )


def _has_expected_identity(exp: ExpectedSlotImage) -> bool:
    return bool(
        (exp.expected_url and exp.expected_url.strip())
        or (exp.expected_image_id and exp.expected_image_id.strip())
    )


def _describe_expected(exp: ExpectedSlotImage) -> str:
    parts: list[str] = []
    if exp.expected_url and exp.expected_url.strip():
        parts.append(exp.expected_url.strip())
    if exp.expected_image_id and exp.expected_image_id.strip():
        parts.append(f'id={exp.expected_image_id.strip()}')
    return ' '.join(parts) if parts else 'new 3:4 image'


def _describe_observed(obs: MeasuredSlotImage) -> str:
    parts = [obs.url.strip() or '<empty-url>']
    if obs.image_id:
        parts.append(f'id={obs.image_id}')
    if obs.width is not None or obs.height is not None:
        parts.append(f'{obs.width}x{obs.height}')
    return ' '.join(parts)


def _normalize_expected_slots(
    *,
    before_snapshot: QianniuItemSnapshot | None,
    expected_url: str | None,
    expected_image_id: str | None,
    expected_slots: Sequence[ExpectedSlotImage | dict[str, Any]] | None,
) -> tuple[tuple[ExpectedSlotImage, ...], bool]:
    if expected_slots:
        parsed: list[ExpectedSlotImage] = []
        for entry in expected_slots:
            if isinstance(entry, ExpectedSlotImage):
                parsed.append(entry)
            elif isinstance(entry, dict):
                parsed.append(ExpectedSlotImage.model_validate(entry))
            else:
                raise TypeError(
                    'expected_slots entries must be ExpectedSlotImage or dict'
                )
        parsed.sort(key=lambda item: item.slot_index)
        return tuple(parsed), True

    before_count = len(before_snapshot.images_3_4) if before_snapshot else 0
    default_slot = min(before_count + 1, MAX_MAIN_3_4_SLOTS)
    if (expected_url and expected_url.strip()) or (
        expected_image_id and expected_image_id.strip()
    ):
        return (
            ExpectedSlotImage(
                slot_index=default_slot,
                expected_url=expected_url,
                expected_image_id=expected_image_id,
            ),
        ), False
    if before_snapshot is not None:
        return (ExpectedSlotImage(slot_index=default_slot),), False
    return (), False


def _pair_compact_observed(
    slots: Sequence[ExpectedSlotImage],
    pool: Sequence[MeasuredSlotImage],
    *,
    before_snapshot: QianniuItemSnapshot | None,
    has_explicit_slots: bool,
    tolerance: float,
) -> dict[int, MeasuredSlotImage | None]:
    """Pair expected slots to compact DOM images when ``slot_index`` is absent."""
    if not has_explicit_slots and before_snapshot is None and len(slots) == 1:
        exp = slots[0]
        exp_measured = MeasuredSlotImage(
            url=exp.expected_url or '', image_id=exp.expected_image_id
        )
        matched = next(
            (
                img
                for img in pool
                if _is_portrait_3_4(img, tolerance=tolerance)
                and images_match_identity(exp_measured, img)
            ),
            None,
        )
        if matched is not None:
            return {exp.slot_index: matched}
        return {exp.slot_index: pool[0] if pool else None}

    if before_snapshot is None and all(
        1 <= exp.slot_index <= MAX_MAIN_3_4_SLOTS for exp in slots
    ):
        max_slot = max(exp.slot_index for exp in slots)
        if len(pool) >= max_slot:
            return {exp.slot_index: pool[exp.slot_index - 1] for exp in slots}

    if len(pool) >= len(slots):
        return {exp.slot_index: pool[idx] for idx, exp in enumerate(slots)}

    # Fewer observed images than expected (e.g. partial-publish loss on reload).
    assigned: dict[int, MeasuredSlotImage | None] = {
        exp.slot_index: None for exp in slots
    }
    remaining_obs = list(pool)
    unassigned_slots: list[ExpectedSlotImage] = []

    for exp in slots:
        if not _has_expected_identity(exp):
            unassigned_slots.append(exp)
            continue
        exp_measured = MeasuredSlotImage(
            url=exp.expected_url or '', image_id=exp.expected_image_id
        )
        hit_idx = next(
            (
                idx
                for idx, obs in enumerate(remaining_obs)
                if images_match_identity(exp_measured, obs)
            ),
            None,
        )
        if hit_idx is not None:
            assigned[exp.slot_index] = remaining_obs.pop(hit_idx)
        else:
            unassigned_slots.append(exp)

    for exp, obs in zip(unassigned_slots, remaining_obs, strict=False):
        assigned[exp.slot_index] = obs
    return assigned


def _slot_result(
    exp: ExpectedSlotImage,
    obs: MeasuredSlotImage | None,
    *,
    matched: bool,
    reason: str | None,
    detail: str,
) -> SlotReadbackResult:
    return SlotReadbackResult(
        slot_index=exp.slot_index,
        matched=matched,
        reason=reason,
        expected_url=exp.expected_url,
        expected_image_id=exp.expected_image_id,
        observed_url=obs.url if obs is not None else None,
        observed_image_id=obs.image_id if obs is not None else None,
        observed_width=obs.width if obs is not None else None,
        observed_height=obs.height if obs is not None else None,
        detail=detail,
    )


def _evaluate_one_slot(
    exp: ExpectedSlotImage,
    obs: MeasuredSlotImage | None,
    *,
    tolerance: float,
) -> SlotReadbackResult:
    if not _has_expected_identity(exp):
        msg = (
            f'Slot {exp.slot_index}: missing expected_url and '
            'expected_image_id; refusing to verify newly written slot '
            'without uploaded image identity'
        )
        return _slot_result(
            exp, obs, matched=False, reason='identity_unknown', detail=msg
        )
    if obs is None:
        return _slot_result(
            exp,
            None,
            matched=False,
            reason='missing_slot',
            detail=f'Slot {exp.slot_index}: expected {_describe_expected(exp)}, '
            'got empty/missing',
        )
    exp_measured = MeasuredSlotImage(
        url=exp.expected_url or '', image_id=exp.expected_image_id
    )
    if not images_match_identity(exp_measured, obs):
        return _slot_result(
            exp,
            obs,
            matched=False,
            reason='wrong_image',
            detail=f'Slot {exp.slot_index}: expected {_describe_expected(exp)}, '
            f'got {_describe_observed(obs)}',
        )
    if obs.width is None or obs.height is None:
        return _slot_result(
            exp,
            obs,
            matched=False,
            reason='dimensions_pending',
            detail=f'Slot {exp.slot_index}: dimensions pending for '
            f'{_describe_observed(obs)}',
        )
    if not _is_portrait_3_4(obs, tolerance=tolerance):
        return _slot_result(
            exp,
            obs,
            matched=False,
            reason='non_3_4_ratio',
            detail=f'Slot {exp.slot_index}: expected 3:4 image '
            f'{_describe_expected(exp)}, got non-3:4 '
            f'{obs.width}x{obs.height} ({obs.url})',
        )
    return _slot_result(
        exp,
        obs,
        matched=True,
        reason=None,
        detail=f'Slot {exp.slot_index}: matched {_describe_observed(obs)}',
    )


def verify_readback_slots(
    snapshot: QianniuItemSnapshot | None,
    *,
    expected_item_id: str,
    expected_store_name: str | None = None,
    before_snapshot: QianniuItemSnapshot | None = None,
    expected_url: str | None = None,
    expected_image_id: str | None = None,
    expected_slots: Sequence[ExpectedSlotImage | dict[str, Any]] | None = None,
    require_reload: bool = True,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    allow_pending_dimensions: bool = True,
) -> MultiSlotReadbackEvaluation:
    """Verify post-reload ``td[3]`` snapshot slot-by-slot and return full evidence."""
    slots, has_explicit_slots = _normalize_expected_slots(
        before_snapshot=before_snapshot,
        expected_url=expected_url,
        expected_image_id=expected_image_id,
        expected_slots=expected_slots,
    )
    if not slots:
        msg = (
            'Readback requires a baseline before_snapshot or expected '
            'uploaded image identity'
        )
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error=msg,
            per_slot=(
                SlotReadbackResult(
                    slot_index=1,
                    matched=False,
                    reason='identity_unknown',
                    detail=f'Slot 1: {msg}',
                ),
            ),
        )

    if snapshot is None or snapshot.item_id == '<unresolved:item_not_found>':
        msg = f'Row for ID:{expected_item_id} missing on readback' + (
            f': {snapshot.title}' if snapshot and snapshot.title else ''
        )
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error=msg,
            per_slot=build_error_per_slot(
                slots, reason='missing_row', detail_prefix=msg
            ),
        )
    if snapshot.item_id == '<unresolved:login_wall>':
        msg = f'Login wall encountered during readback: {snapshot.title}'
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error=msg,
            per_slot=build_error_per_slot(
                slots, reason='login_wall', detail_prefix=msg
            ),
        )
    if snapshot.item_id.startswith('<unresolved:'):
        msg = f'Unexpected page shape during readback: {snapshot.title}'
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error=msg,
            per_slot=build_error_per_slot(
                slots, reason='page_shape_unexpected', detail_prefix=msg
            ),
        )
    if require_reload and not snapshot.reloaded:
        msg = 'Readback requires a full page reload after publish'
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error=msg,
            per_slot=build_error_per_slot(
                slots, reason='not_reloaded', detail_prefix=msg
            ),
        )
    if snapshot.item_id != expected_item_id:
        msg = (
            f'Readback item_id mismatch: expected {expected_item_id}, '
            f'got {snapshot.item_id}'
        )
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error=msg,
            per_slot=build_error_per_slot(
                slots, reason='item_mismatch', detail_prefix=msg
            ),
        )
    if (
        expected_store_name
        and snapshot.store_name
        and snapshot.store_name != expected_store_name
    ):
        msg = (
            f'Readback store mismatch: expected {expected_store_name}, '
            f'got {snapshot.store_name}'
        )
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error=msg,
            per_slot=build_error_per_slot(
                slots, reason='store_mismatch', detail_prefix=msg
            ),
        )

    obs_by_slot = _extract_live_occupancy_map(snapshot)
    all_observed = (
        tuple(obs_by_slot[k] for k in sorted(obs_by_slot))
        if obs_by_slot is not None and not snapshot.images_3_4
        else snapshot.images_3_4
    )
    before_images = (
        before_snapshot.images_3_4 if before_snapshot is not None else ()
    )

    extra_errors: list[str] = []
    if before_images:
        unmatched_before, post_write_observed = _match_slot_identities(
            before_images, all_observed
        )
        if unmatched_before:
            extra_errors.append(
                'Pre-existing baseline 3:4 image(s) missing or changed '
                f'after reload: {[img.url for img in unmatched_before]}'
            )
    else:
        post_write_observed = list(all_observed)

    if obs_by_slot is not None:
        paired = {
            exp.slot_index: obs_by_slot.get(exp.slot_index) for exp in slots
        }
    else:
        paired = _pair_compact_observed(
            slots,
            post_write_observed,
            before_snapshot=before_snapshot,
            has_explicit_slots=has_explicit_slots,
            tolerance=tolerance,
        )

    per_slot = tuple(
        _evaluate_one_slot(
            exp,
            paired.get(exp.slot_index),
            tolerance=tolerance,
        )
        for exp in slots
    )

    if before_snapshot is not None:
        expected_total = len(before_images) + len(slots)
        if len(all_observed) > expected_total:
            extra_errors.append(
                f'Readback td[3] image count exceeded expectation: expected '
                f'{expected_total}, got {len(all_observed)}'
            )
        if (
            before_snapshot.empty_slot_count is not None
            and snapshot.empty_slot_count is not None
        ):
            expected_empty = max(
                0, before_snapshot.empty_slot_count - len(slots)
            )
            if snapshot.empty_slot_count != expected_empty:
                extra_errors.append(
                    f'Readback td[3] .image-empty count mismatch: expected '
                    f'{expected_empty}, got {snapshot.empty_slot_count}'
                )

    # Cross-check through sucai_readback.verify_sucai_readback when baseline
    # and all expected identities are present so both verifiers never diverge.
    sucai_pending_detail: str | None = None
    if (
        before_snapshot is not None
        and all(_has_expected_identity(exp) for exp in slots)
        and all(item.matched for item in per_slot)
        and not extra_errors
    ):
        exp_empty = (
            max(0, before_snapshot.empty_slot_count - len(slots))
            if before_snapshot.empty_slot_count is not None
            else None
        )
        sucai_check = verify_sucai_readback(
            snapshot,
            expected_item_id=expected_item_id,
            expected_images=tuple(
                MeasuredSlotImage(
                    url=exp.expected_url or '',
                    image_id=exp.expected_image_id,
                    slot_index=exp.slot_index,
                )
                for exp in slots
            ),
            before_images=before_images,
            expected_empty_slot_count=exp_empty,
            require_reload=require_reload,
            tolerance=tolerance,
            allow_pending_dimensions=allow_pending_dimensions,
        )
        if not sucai_check.matched:
            if sucai_check.reason is ReadbackMismatchReason.DIMENSIONS_PENDING:
                sucai_pending_detail = sucai_check.detail
            else:
                extra_errors.append(sucai_check.detail)

    slot_errors = [item.detail for item in per_slot if not item.matched]
    only_pending = not extra_errors and (
        (
            bool(slot_errors)
            and all(
                item.reason == 'dimensions_pending'
                for item in per_slot
                if not item.matched
            )
        )
        or (bool(sucai_pending_detail) and not slot_errors)
    )
    if sucai_pending_detail:
        extra_errors.append(sucai_pending_detail)
    all_errors = [*slot_errors, *extra_errors]
    if all_errors:
        return MultiSlotReadbackEvaluation(
            status=ReadbackStatus.MISMATCH,
            error='; '.join(all_errors),
            per_slot=per_slot,
            dimensions_pending=only_pending,
        )

    return MultiSlotReadbackEvaluation(
        status=ReadbackStatus.MATCHED,
        error=None,
        per_slot=per_slot,
    )
