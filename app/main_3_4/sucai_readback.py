"""Post-publish reload and identity-aware ``td[3]`` readback verification.

Reuses M17's ``app.main_3_4.scanner`` (``ALL_SUCAI_SCAN_JS`` and
``parse_all_sucai_payload``) and M14's ``QianniuItemSnapshot`` /
``MeasuredSlotImage`` / ``WritebackGate`` types. Never launches a browser
and never imports Playwright.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import re
from typing import Any
import urllib.parse

from app.main_3_4.qianniu_spec import (
    ALL_SUCAI_ROUTE_SPEC,
    DEFAULT_MANUAL_UPLOAD_URL,
    AllSucaiRouteSpec,
)
from app.main_3_4.scanner import (
    ScanErrorCode,
    ScannedWorkbenchItem,
    strip_image_thumbnail_suffix,
)
from app.main_3_4.sucai_steps import SucaiPageDriver, scan_page_with_scanner
from app.main_3_4.writeback_slots import (
    MeasuredSlotImage,
    QianniuItemSnapshot,
    SlotOccupancyEntry,
    SlotReadbackResult,
    WritebackGate,
    WritebackGateCode,
)
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)
from app.taobao_publish.submit_contract import GateResolution

_CDN_PREFIXES = ('/bao/uploaded/', '/imgextra/', '/tps/')
_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.heic')
_OSS_QUERY_KEYS = frozenset({'x-oss-process'})


class ReadbackMismatchReason(StrEnum):
    """Typed read-only readback verification mismatch reasons."""

    MISSING_ROW = 'missing_row'
    COUNT_MISMATCH = 'count_mismatch'
    WRONG_IMAGE = 'wrong_image'
    NON_3_4_RATIO = 'non_3_4_ratio'
    DIMENSIONS_PENDING = 'dimensions_pending'
    ITEM_MISMATCH = 'item_mismatch'
    IDENTITY_UNKNOWN = 'identity_unknown'
    NOT_RELOADED = 'not_reloaded'
    LOGIN_WALL = 'login_wall'
    PAGE_SHAPE_UNEXPECTED = 'page_shape_unexpected'


@dataclass(frozen=True)
class ReadbackCheckResult:
    """Typed read-only outcome of post-publish identity readback."""

    matched: bool
    reason: ReadbackMismatchReason | None = None
    detail: str = ''
    snapshot: QianniuItemSnapshot | None = None
    expected_images: tuple[MeasuredSlotImage, ...] = ()
    observed_images: tuple[MeasuredSlotImage, ...] = ()
    evidence: dict[str, Any] = field(default_factory=dict)
    per_slot: tuple[SlotReadbackResult, ...] = ()

    def to_writeback_gate(
        self,
        *,
        download_path: str | None = None,
        manual_upload_url: str | None = DEFAULT_MANUAL_UPLOAD_URL,
    ) -> WritebackGate | None:
        """Convert a failed readback check into M14's locked readback gate."""
        if self.matched:
            return None
        reason_text = self.reason.value if self.reason else 'unknown'
        return WritebackGate(
            code=WritebackGateCode.READBACK_MISMATCH_LOCKED,
            resolution=GateResolution.HUMAN_REQUIRED,
            detail=(
                f'[step=readback selector=td[3] img.image-item '
                f'reason={reason_text}] {self.detail}'
            ),
            download_path=download_path,
            manual_upload_url=manual_upload_url,
        )


def sentinel_snapshot(
    reason_tag: str,
    evidence: str,
    *,
    reloaded: bool = False,
) -> QianniuItemSnapshot:
    """Build an unmatchable ``QianniuItemSnapshot`` for M14 fail-closed checks.

    M14's ``execute_writeback`` inspects ``before.item_id != request.item_id``
    without wrapping ``read_item_snapshot`` in ``try/except``. Returning an
    impossible sentinel ``item_id`` with ``store_name=''`` and human-readable
    evidence in ``title`` ensures failures surface cleanly as
    ``WritebackGateCode.ITEM_MISMATCH`` without modifying ``writeback.py``.
    """
    return QianniuItemSnapshot(
        store_name='',
        item_id=f'<unresolved:{reason_tag}>',
        title=evidence,
        images_3_4=(),
        empty_slot_count=None,
        reloaded=reloaded,
    )


def _extract_slot_occupancy(
    item: ScannedWorkbenchItem,
) -> tuple[SlotOccupancyEntry, ...]:
    raw_occ = getattr(item, 'slot_occupancy', None)
    if not raw_occ:
        return ()
    entries: list[SlotOccupancyEntry] = []
    for entry in raw_occ:
        if isinstance(entry, SlotOccupancyEntry):
            entries.append(entry)
        elif isinstance(entry, dict):
            slot_idx = entry.get('slot_index')
            if isinstance(slot_idx, int):
                entries.append(
                    SlotOccupancyEntry(
                        slot_index=slot_idx,
                        occupied=bool(entry.get('occupied')),
                        url=entry.get('url') or None,
                        width=entry.get('width'),
                        height=entry.get('height'),
                    )
                )
        else:
            slot_idx = getattr(entry, 'slot_index', None)
            if isinstance(slot_idx, int):
                entries.append(
                    SlotOccupancyEntry(
                        slot_index=slot_idx,
                        occupied=bool(getattr(entry, 'occupied', False)),
                        url=getattr(entry, 'url', None) or None,
                        width=getattr(entry, 'width', None),
                        height=getattr(entry, 'height', None),
                    )
                )
    entries.sort(key=lambda e: e.slot_index)
    return tuple(entries)


def snapshot_from_scanned_item(
    item: ScannedWorkbenchItem,
    *,
    store_name: str = '',
    image_ids: Sequence[str | None] = (),
    reloaded: bool = False,
) -> QianniuItemSnapshot:
    """Convert M17 ``ScannedWorkbenchItem`` into M14 ``QianniuItemSnapshot``."""
    slots: list[MeasuredSlotImage] = []
    for idx, img in enumerate(item.current_3_4_images):
        img_id = image_ids[idx] if idx < len(image_ids) else None
        raw_slot = getattr(img, 'slot_index', None)
        slot_index = raw_slot if isinstance(raw_slot, int) else None
        slots.append(
            MeasuredSlotImage(
                url=img.url,
                width=img.width,
                height=img.height,
                image_id=img_id,
                slot_index=slot_index,
            )
        )
    return QianniuItemSnapshot(
        store_name=store_name,
        item_id=item.item_id,
        title=item.title,
        images_3_4=tuple(slots),
        empty_slot_count=item.empty_slot_count,
        reloaded=reloaded,
        slot_occupancy=_extract_slot_occupancy(item),
    )


def normalize_image_url(url: str) -> str:
    """Strip AliCDN thumbnail suffixes and normalize scheme/CDN processing."""
    if not url or not url.strip():
        return ''
    stripped = strip_image_thumbnail_suffix(url)
    parsed = urllib.parse.urlsplit(stripped)
    scheme = (
        'https' if parsed.scheme in ('http', 'https', '') else parsed.scheme
    )
    query = parsed.query
    if query:
        kept = [
            (k, v)
            for k, v in urllib.parse.parse_qsl(query, keep_blank_values=True)
            if k not in _OSS_QUERY_KEYS
        ]
        query = urllib.parse.urlencode(kept)
    if parsed.netloc:
        return urllib.parse.urlunsplit((
            scheme,
            parsed.netloc.lower(),
            parsed.path,
            query,
            '',
        ))
    return urllib.parse.urlunsplit(('', '', parsed.path, query, ''))


def stable_cdn_path(url: str) -> str:
    """Return host-independent AliCDN path for cross-shard identity checks."""
    normalized = normalize_image_url(url)
    if not normalized:
        return ''
    parsed = urllib.parse.urlsplit(normalized)
    path = parsed.path or ''
    if any(prefix in path for prefix in _CDN_PREFIXES):
        return path
    host = parsed.netloc.lower()
    if (
        ('alicdn' in host or 'taobaocdn' in host or 'tbcdn' in host)
        and path.count('/') >= 2
        and path.lower().endswith(_IMAGE_EXTENSIONS)
    ):
        return path
    return ''


def _token_in_url_path(image_id: str, url: str) -> bool:
    if len(image_id) < 4 or not url:
        return False
    parsed = urllib.parse.urlsplit(normalize_image_url(url))
    segments = [seg for seg in parsed.path.split('/') if seg]
    for seg in segments:
        stem = seg.rsplit('.', 1)[0]
        parts = re.split(r'_!!|[._-]', stem)
        if image_id in (seg, stem) or image_id in parts:
            return True
    return False


def images_match_identity(
    expected: MeasuredSlotImage,
    observed: MeasuredSlotImage,
) -> bool:
    """Match two 3:4 slot images by image id, normalized URL, or CDN path."""
    exp_id = (expected.image_id or '').strip()
    obs_id = (observed.image_id or '').strip()
    if exp_id and obs_id:
        return exp_id == obs_id

    exp_url = normalize_image_url(expected.url)
    obs_url = normalize_image_url(observed.url)
    if exp_url and obs_url:
        if exp_url == obs_url:
            return True
        exp_cdn = stable_cdn_path(exp_url)
        obs_cdn = stable_cdn_path(obs_url)
        return bool(exp_cdn and obs_cdn and exp_cdn == obs_cdn)

    if exp_id and not obs_id and obs_url:
        return _token_in_url_path(exp_id, obs_url)
    return False


def _is_portrait_3_4(
    image: MeasuredSlotImage,
    *,
    tolerance: float,
) -> bool:
    if not image.url or not image.url.strip():
        return False
    if image.width is None or image.height is None:
        return False
    if image.width <= 0 or image.height <= 0:
        return False
    return (
        image_aspect(image.width, image.height, tolerance)
        == ImageAspect.PORTRAIT
    )


def _match_slot_identities(
    expected: Sequence[MeasuredSlotImage],
    observed: Sequence[MeasuredSlotImage],
) -> tuple[list[MeasuredSlotImage], list[MeasuredSlotImage]]:
    """Greedily match *expected* to *observed* 1-to-1; return unmatched."""
    remaining = list(observed)
    unmatched_expected: list[MeasuredSlotImage] = []
    for exp in expected:
        hit_idx = next(
            (
                idx
                for idx, obs in enumerate(remaining)
                if images_match_identity(exp, obs)
            ),
            None,
        )
        if hit_idx is None:
            unmatched_expected.append(exp)
        else:
            remaining.pop(hit_idx)
    return unmatched_expected, remaining


def verify_sucai_readback(
    snapshot: QianniuItemSnapshot | None,
    *,
    expected_item_id: str,
    expected_images: Sequence[MeasuredSlotImage],
    before_images: Sequence[MeasuredSlotImage] = (),
    expected_empty_slot_count: int | None = None,
    require_reload: bool = True,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    allow_pending_dimensions: bool = False,
) -> ReadbackCheckResult:
    """Verify post-publish ``td[3]`` snapshot by count, 3:4 ratio, and identity."""
    expected_tuple = tuple(expected_images)
    if snapshot is None or snapshot.item_id == '<unresolved:item_not_found>':
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.MISSING_ROW,
            detail=(
                f'Row for ID:{expected_item_id} missing on readback'
                + (f': {snapshot.title}' if snapshot and snapshot.title else '')
            ),
            snapshot=snapshot,
            expected_images=expected_tuple,
            evidence={'expected_item_id': expected_item_id},
        )
    if snapshot.item_id == '<unresolved:login_wall>':
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.LOGIN_WALL,
            detail=f'Login wall encountered during readback: {snapshot.title}',
            snapshot=snapshot,
            expected_images=expected_tuple,
            evidence={'page_said': snapshot.title},
        )
    if snapshot.item_id.startswith('<unresolved:'):
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.PAGE_SHAPE_UNEXPECTED,
            detail=f'Unexpected page shape during readback: {snapshot.title}',
            snapshot=snapshot,
            expected_images=expected_tuple,
            evidence={'page_said': snapshot.title},
        )
    if snapshot.item_id != expected_item_id:
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.ITEM_MISMATCH,
            detail=(
                f'Readback item_id mismatch: expected {expected_item_id}, '
                f'got {snapshot.item_id}'
            ),
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=snapshot.images_3_4,
            evidence={
                'expected_item_id': expected_item_id,
                'observed_item_id': snapshot.item_id,
            },
        )
    if require_reload and not snapshot.reloaded:
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.NOT_RELOADED,
            detail='Readback requires a full page reload after publish',
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=snapshot.images_3_4,
            evidence={'reloaded': False},
        )
    if not expected_tuple or any(
        not (img.url.strip() or (img.image_id or '').strip())
        for img in expected_tuple
    ):
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.IDENTITY_UNKNOWN,
            detail='Cannot verify readback without uploaded image identity',
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=snapshot.images_3_4,
            evidence={'expected_count': len(expected_tuple)},
        )

    observed = snapshot.images_3_4
    pending_dims: list[MeasuredSlotImage] = []
    for obs in observed:
        if (
            allow_pending_dimensions
            and obs.url
            and obs.url.strip()
            and (obs.width is None or obs.height is None)
        ):
            pending_dims.append(obs)
            continue
        if not _is_portrait_3_4(obs, tolerance=tolerance):
            return ReadbackCheckResult(
                matched=False,
                reason=ReadbackMismatchReason.NON_3_4_RATIO,
                detail=(
                    f'Observed td[3] image is not valid 3:4: '
                    f'url={obs.url!r} size={obs.width}x{obs.height}'
                ),
                snapshot=snapshot,
                expected_images=expected_tuple,
                observed_images=observed,
                evidence={
                    'url': obs.url,
                    'width': obs.width,
                    'height': obs.height,
                },
            )

    expected_total = len(before_images) + len(expected_tuple)
    if len(observed) != expected_total:
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.COUNT_MISMATCH,
            detail=(
                f'td[3] image count mismatch after reload: expected '
                f'{expected_total}, got {len(observed)}'
            ),
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=observed,
            evidence={
                'expected_count': expected_total,
                'observed_count': len(observed),
                'observed_urls': [img.url for img in observed],
            },
        )

    unmatched_before, post_write_observed = _match_slot_identities(
        before_images, observed
    )
    if unmatched_before:
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.WRONG_IMAGE,
            detail=(
                'Pre-existing baseline 3:4 image(s) missing or replaced '
                f'unexpectedly: {[img.url for img in unmatched_before]}'
            ),
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=observed,
            evidence={
                'missing_baseline': [img.url for img in unmatched_before],
                'observed_urls': [img.url for img in observed],
            },
        )

    unmatched_expected, unexpected_new = _match_slot_identities(
        expected_tuple, post_write_observed
    )
    if unmatched_expected or unexpected_new:
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.WRONG_IMAGE,
            detail=(
                'Observed td[3] images do not match uploaded identities: '
                f'missing={[i.url or i.image_id for i in unmatched_expected]}, '
                f'unexpected={[i.url or i.image_id for i in unexpected_new]}'
            ),
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=observed,
            evidence={
                'expected': [i.url or i.image_id or '' for i in expected_tuple],
                'observed': [
                    i.url or i.image_id or '' for i in post_write_observed
                ],
            },
        )

    if (
        expected_empty_slot_count is not None
        and snapshot.empty_slot_count is not None
        and snapshot.empty_slot_count != expected_empty_slot_count
    ):
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.COUNT_MISMATCH,
            detail=(
                f'td[3] .image-empty count mismatch: expected '
                f'{expected_empty_slot_count}, got {snapshot.empty_slot_count}'
            ),
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=observed,
            evidence={
                'expected_empty_slot_count': expected_empty_slot_count,
                'observed_empty_slot_count': snapshot.empty_slot_count,
            },
        )

    if pending_dims:
        first = pending_dims[0]
        return ReadbackCheckResult(
            matched=False,
            reason=ReadbackMismatchReason.DIMENSIONS_PENDING,
            detail=(
                f'Observed td[3] image dimensions are pending: '
                f'url={first.url!r} size={first.width}x{first.height}'
            ),
            snapshot=snapshot,
            expected_images=expected_tuple,
            observed_images=observed,
            evidence={'pending_urls': [img.url for img in pending_dims]},
        )

    return ReadbackCheckResult(
        matched=True,
        reason=None,
        detail='Post-publish reload readback verified all uploaded identities',
        snapshot=snapshot,
        expected_images=expected_tuple,
        observed_images=observed,
        evidence={
            'observed_count': len(observed),
            'observed_urls': [img.url for img in observed],
        },
    )


async def reload_and_read_item_snapshot(
    driver: SucaiPageDriver,
    *,
    store_name: str,
    item_id: str,
    spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
) -> QianniuItemSnapshot:
    """Reload page and read ``td[3]`` via M17 scanner; never raises."""
    try:
        await driver.reload()
    except Exception as exc:
        return sentinel_snapshot(
            'reload_failed',
            f'PAGE_SHAPE_UNEXPECTED: reload failed: {type(exc).__name__}: {exc}',
            reloaded=False,
        )

    scan_result, id_map, gate = await scan_page_with_scanner(
        driver, page_url=spec.page_url
    )
    if gate is not None or scan_result is None or not scan_result.ok:
        err = scan_result.error if scan_result else None
        if err is not None and err.code == ScanErrorCode.LOGIN_REQUIRED:
            return sentinel_snapshot(
                'login_wall',
                f'LOGIN_WALL: {err.message} ({err.evidence})',
                reloaded=True,
            )
        detail = gate.detail if gate is not None else 'scan failed'
        return sentinel_snapshot(
            'page_shape_unexpected',
            f'PAGE_SHAPE_UNEXPECTED: {detail}',
            reloaded=True,
        )

    matched_item = next(
        (entry for entry in scan_result.items if entry.item_id == item_id),
        None,
    )
    if matched_item is None:
        return sentinel_snapshot(
            'item_not_found',
            f'ITEM_NOT_FOUND: ID:{item_id} missing after reload',
            reloaded=True,
        )
    return snapshot_from_scanned_item(
        matched_item,
        store_name=store_name,
        image_ids=id_map.get(item_id, ()),
        reloaded=True,
    )


async def reload_and_verify_readback(
    driver: SucaiPageDriver,
    *,
    store_name: str,
    item_id: str,
    expected_images: Sequence[MeasuredSlotImage],
    before_images: Sequence[MeasuredSlotImage] = (),
    expected_empty_slot_count: int | None = None,
    spec: AllSucaiRouteSpec = ALL_SUCAI_ROUTE_SPEC,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> ReadbackCheckResult:
    """Reload ``all_sucai``, parse via M17 scanner, and verify identity."""
    snapshot = await reload_and_read_item_snapshot(
        driver,
        store_name=store_name,
        item_id=item_id,
        spec=spec,
    )
    return verify_sucai_readback(
        snapshot,
        expected_item_id=item_id,
        expected_images=expected_images,
        before_images=before_images,
        expected_empty_slot_count=expected_empty_slot_count,
        require_reload=True,
        tolerance=tolerance,
    )
