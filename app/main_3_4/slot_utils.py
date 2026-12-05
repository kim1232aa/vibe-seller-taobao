"""Pure per-slot helpers and candidate path/metadata utilities."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import inspect
import json
from pathlib import Path
import re
from typing import Any

from app.browser.wrapper import (
    store_slug as derive_store_slug,
    validate_store_slug,
)
from app.main_3_4.generator import (
    MAX_MAIN_3_4_SLOTS,
    MAX_OUTPUT_BYTES,
    MIN_TARGET_1_1_SIZE,
    MIN_TARGET_HEIGHT,
    MIN_TARGET_WIDTH,
    TARGET_1_1_SIZE,
    TARGET_HEIGHT,
    TARGET_WIDTH,
)
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)

UNPARSED_SLOT_NOTE = (
    'slot_index_unparsed: filename does not match 1_<itemId>_<1..5>.<ext>'
)
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SKIP_TASK_NAMES = frozenset({'.claude', '.mcp.json', 'CLAUDE.md'})
_GENERIC_SLOT_RE = re.compile(
    r'^1_.+_([1-5])(?:_[A-Za-z0-9_]+)?\.(?:jpg|jpeg|png|webp)$',
    re.IGNORECASE,
)


async def invoke_source_fetcher(fetcher: Any, url: str) -> bytes:
    """Call an injected sync/async fetcher object or callable."""
    fetch_attr = getattr(fetcher, 'fetch', None)
    if callable(fetch_attr):
        result = fetch_attr(url)
    elif callable(fetcher):
        result = fetcher(url)
    else:
        raise TypeError('fetcher must be callable or define fetch(url)')
    if inspect.isawaitable(result):
        result = await result
    if isinstance(result, (bytearray, memoryview)):
        return bytes(result)
    if not isinstance(result, bytes):
        raise TypeError(
            f'fetcher must return bytes, got {type(result).__name__}'
        )
    return result


def resolve_now_iso(clock: Any | None) -> str:
    """Resolve an ISO timestamp from an optional sync clock callable."""
    if clock is None:
        return datetime.now(UTC).isoformat()
    value = clock()
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise ValueError(
        f'clock() must return datetime or ISO str; got {type(value).__name__}'
    )


def ensure_dir_outside_repo(target_dir: Path) -> Path:
    """Refuse writing generated artifacts inside the source repository."""
    resolved, repo_resolved = target_dir.resolve(), _REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise PermissionError(f'Output dir must be outside repo ({resolved})')
    return target_dir


def clean_optional_task_id(task_id: str | None) -> str | None:
    """Validate optional task_id path segment; raises ValueError if unsafe."""
    if task_id is None or not task_id.strip():
        return None
    tid = task_id.strip()
    if (
        any(tok in tid for tok in ('/', '\\', '..'))
        or tid.startswith('.')
        or tid in _SKIP_TASK_NAMES
    ):
        raise ValueError(f'Invalid task_id: {task_id!r}')
    return tid


def resolve_orchestrator_output_dir(
    output_dir: str | Path | None,
    downloads_root: str | Path | None,
    store_slug: str | None,
    store: Any | None,
    store_id: str,
    task_id: str | None,
    *,
    vibe_seller_dir: Path,
) -> Path:
    """Resolve and guard the output directory for generated main-image candidates."""
    if output_dir is not None:
        return ensure_dir_outside_repo(Path(output_dir))
    if store_slug is not None:
        slug = validate_store_slug(store_slug)
    else:
        slug = (
            derive_store_slug(store.name, store.id)
            if store is not None
            else derive_store_slug(store_id, store_id)
        )
    if downloads_root is not None:
        return ensure_dir_outside_repo(Path(downloads_root) / slug)
    if task_id is not None:
        return ensure_dir_outside_repo(
            vibe_seller_dir / 'tasks' / task_id / 'main_3_4'
        )
    return ensure_dir_outside_repo(vibe_seller_dir / 'main_3_4' / slug)


def build_slot_retry_plan(
    all_candidates: Sequence[Any],
    retry_slots: Sequence[int],
    *,
    increment_retry: bool = True,
) -> tuple[dict[int, Any], dict[int, int]]:
    """Compute next per-slot retry counts."""
    retry_counts: dict[int, int] = {}
    for slot in retry_slots:
        hist = [c for c in all_candidates if effective_slot_index(c) == slot]
        prev_max = max(
            (int(getattr(c, 'retry_count', 0) or 0) for c in hist), default=0
        )
        retry_counts[slot] = prev_max + (1 if increment_retry else 0)
    return {}, retry_counts


def _cand_refs(cand: Any, parse_list_fn: Any = None) -> list[str]:
    raw = getattr(cand, 'reference_images', None)
    if parse_list_fn is not None:
        items = parse_list_fn(raw)
    elif isinstance(raw, str):
        try:
            items = json.loads(raw)
        except (ValueError, TypeError):
            return []
    else:
        items = raw
    if not isinstance(items, list):
        return []
    return [u for u in (extract_source_url(r) for r in items) if u]


def reference_images_for_candidate(
    cand: Any, sources: Sequence[Any], parse_list_fn: Any
) -> list[str]:
    """Return reference image URLs for *cand*, falling back to source[slot-1]."""
    if refs := _cand_refs(cand, parse_list_fn):
        return refs
    slot = effective_slot_index(cand)
    if slot is not None and 1 <= slot <= len(sources):
        if url := extract_source_url(sources[slot - 1]):
            return [url]
    return []


def candidate_reference_slots(cand: Any, sources: Sequence[Any]) -> list[int]:
    """Restore the ordered references that still belong to this product."""
    source_slots: dict[str, int] = {}
    for slot, entry in enumerate(sources, 1):
        if url := extract_source_url(entry):
            key = url.removeprefix('https:').removeprefix('http:')
            source_slots.setdefault(key, slot)
    refs = []
    for url in _cand_refs(cand):
        key = url.removeprefix('https:').removeprefix('http:')
        if key in source_slots:
            refs.append(source_slots[key])
    return refs


def _matching_source_idx(cand: Any, sources: Sequence[Any]) -> int | None:
    if not (refs := _cand_refs(cand)):
        return None
    urls = [extract_source_url(e) for e in sources]
    if refs[0] in urls:
        return urls.index(refs[0])
    norm = refs[0].removeprefix('https:').removeprefix('http:')
    return next(
        (
            i
            for i, u in enumerate(urls)
            if u and u.removeprefix('https:').removeprefix('http:') == norm
        ),
        None,
    )


def candidate_ref_url(cand: Any) -> str | None:
    """Return the first source URL recorded in ``cand.reference_images``."""
    refs = _cand_refs(cand)
    return refs[0] if refs else None


def resolve_candidate_source_index(
    cand: Any, sources: Sequence[Any]
) -> int | None:
    """Return 0-based ``source_images`` index used by *cand*, or None."""
    if (matched := _matching_source_idx(cand, sources)) is not None:
        return matched
    slot = effective_slot_index(cand)
    return (slot - 1) if slot is not None else None


def extract_borrowed_sources_by_slot(
    candidates: Sequence[Any],
    sources: Sequence[Any],
    *,
    only_slots: Sequence[int] | None = None,
) -> dict[int, int]:
    """Map sourceless target slots with candidates to 1-based source slots."""
    wanted = set(only_slots) if only_slots is not None else None
    out: dict[int, int] = {}
    for cand in candidates:
        slot = effective_slot_index(cand)
        if (
            slot is None
            or slot <= len(sources)
            or (wanted is not None and slot not in wanted)
        ):
            continue
        if (idx := _matching_source_idx(cand, sources)) is not None:
            out[slot] = idx + 1
    return out


def format_ai_reject_reason(
    rejected_cands: Sequence[Any],
    fresh_results: Mapping[str, Any],
    parse_dict_fn: Any,
) -> str:
    """Format single- or multi-slot AI rejection summary for ``last_error``."""
    if len(rejected_cands) == 1:
        rc = rejected_cands[0]
        rc_res = fresh_results.get(rc.candidate_id)
        rc_reasons = (
            list(rc_res.reasons)
            if rc_res is not None
            else (parse_dict_fn(rc.ai_review) or {}).get('reasons', [])
        )
        return '; '.join(str(r) for r in rc_reasons) or 'ai_rejected'

    parts: list[str] = []
    for rc in rejected_cands:
        rc_slot = effective_slot_index(rc)
        rc_res = fresh_results.get(rc.candidate_id)
        rc_reasons = (
            list(rc_res.reasons)
            if rc_res is not None
            else (parse_dict_fn(rc.ai_review) or {}).get('reasons', [])
        )
        msg = '; '.join(str(r) for r in rc_reasons) or 'ai_rejected'
        lbl = f'slot {rc_slot}' if rc_slot is not None else rc.candidate_id
        parts.append(f'{lbl}: {msg}')
    return '; '.join(parts) or 'ai_rejected'


def build_slot_review_out(
    cand: Any,
    fresh: Any | None,
    parse_dict_fn: Any,
) -> Any | None:
    """Build ``SlotAIReviewOut`` from a fresh AIReviewResult or stored JSON."""
    from app.main_3_4.review import (  # noqa: PLC0415
        DeterministicCheckResult,
        VisionCheckItem,
        VisionReviewOutcome,
    )
    from app.main_3_4.schemas import SlotAIReviewOut  # noqa: PLC0415

    slot = effective_slot_index(cand)
    if fresh is not None:
        checks = list(fresh.vision.checks) if fresh.vision else []
        return SlotAIReviewOut(
            slot_index=slot,
            candidate_id=cand.candidate_id,
            verdict=fresh.verdict.value,
            reasons=list(fresh.reasons),
            checks=checks,
            deterministic=fresh.deterministic,
            vision=fresh.vision,
        )
    raw = parse_dict_fn(cand.ai_review)
    if not raw or not raw.get('verdict'):
        return None
    det = None
    if isinstance(raw.get('deterministic'), dict):
        try:
            det = DeterministicCheckResult.model_validate(raw['deterministic'])
        except ValueError:
            det = None
    vis = None
    checks_list: list[VisionCheckItem] = []
    if isinstance(raw.get('vision'), dict):
        try:
            vis = VisionReviewOutcome.model_validate(raw['vision'])
            checks_list = list(vis.checks)
        except ValueError:
            vis = None
    return SlotAIReviewOut(
        slot_index=slot,
        candidate_id=cand.candidate_id,
        verdict=str(raw['verdict']),
        reasons=[str(r) for r in (raw.get('reasons') or []) if str(r).strip()],
        checks=checks_list,
        deterministic=det,
        vision=vis,
    )


def collect_active_ai_review_summary(
    candidates: Sequence[Any],
    fresh_results: Mapping[str, Any],
    parse_dict_fn: Any,
) -> tuple[list[Any], list[Any], list[Any], bool]:
    """Collect per-slot review entries, verdicts, rejected list, and unreviewed flag."""
    from app.main_3_4.slot_state import candidate_ai_verdict  # noqa: PLC0415
    from app.main_3_4.state import AIOutcome  # noqa: PLC0415

    entries: list[Any] = []
    verdicts: list[Any] = []
    rejected: list[Any] = []
    has_unreviewed = False
    for cand in candidates:
        fresh = fresh_results.get(cand.candidate_id)
        entry = build_slot_review_out(cand, fresh, parse_dict_fn)
        if entry is not None:
            entries.append(entry)
        verdict = (
            fresh.verdict if fresh is not None else candidate_ai_verdict(cand)
        )
        if verdict is None:
            has_unreviewed = True
        else:
            verdicts.append(verdict)
            if verdict is AIOutcome.REJECT:
                rejected.append(cand)
    return entries, verdicts, rejected, has_unreviewed


def extract_td2_source_urls(td2_raw: Any, strip_thumb_fn: Any) -> list[str]:
    """Extract normalized 1:1 image URLs from a raw td[2] cell payload."""
    if isinstance(td2_raw, dict):
        raw_items = td2_raw.get('images') or td2_raw.get('td2_images') or []
    elif isinstance(td2_raw, list):
        raw_items = td2_raw
    elif isinstance(td2_raw, str) and td2_raw.strip():
        raw_items = [td2_raw]
    else:
        raw_items = []
    out: list[str] = []
    for item in raw_items:
        src = (
            item.get('src') or item.get('url')
            if isinstance(item, dict)
            else item
            if isinstance(item, str)
            else ''
        )
        if src and str(src).strip():
            out.append(strip_thumb_fn(str(src)))
    return out


def build_human_review_record(
    decision: str,
    note: str,
    checklist: dict[str, bool] | None,
    reviewer_id: str,
    reviewed_at: str,
    *,
    override_ai_reject: bool = False,
) -> str:
    """Serialize one per-candidate ``human_review`` JSON payload."""
    payload: dict[str, Any] = {
        'decision': decision,
        'note': note,
        'checklist': checklist or {},
        'reviewer_id': reviewer_id,
        'reviewed_at': reviewed_at,
    }
    if override_ai_reject:
        payload['override_ai_reject'] = True
    return json.dumps(payload, ensure_ascii=False)


def select_primary_ai_review_candidate(
    to_review: Sequence[Any],
    rejected_cands: Sequence[Any],
    fresh_results: Mapping[str, Any],
    explicit_candidate_id: str | None,
) -> Any:
    """Choose the primary reviewed candidate for backward-compat AIReviewResponse."""
    cand = (
        to_review[0]
        if explicit_candidate_id
        else (rejected_cands[0] if rejected_cands else to_review[0])
    )
    if cand.candidate_id not in fresh_results:
        return to_review[0]
    return cand


def filter_supported_kwargs(
    fn: Any, base_kwargs: dict[str, Any], optional: Mapping[str, Any]
) -> dict[str, Any]:
    """Merge non-None optional kwargs supported by *fn*'s signature."""
    merged = dict(base_kwargs)
    try:
        sig = inspect.signature(fn)
        accepts_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        for key, val in optional.items():
            if val is None or (key == 'resume_missing_slots' and not val):
                continue
            if key in sig.parameters or accepts_kw:
                merged[key] = val
    except (TypeError, ValueError):
        pass
    return merged


def parse_slot_index_from_path(
    image_path: str | Path | None,
    item_id: str | None = None,
) -> int | None:
    """Infer 1..5 slot_index from ``1_<itemId>_<n>.<ext>`` filenames."""
    if image_path is None:
        return None
    raw = str(image_path).strip()
    if not raw:
        return None
    name = Path(raw.replace('\\', '/')).name
    if not name:
        return None

    if item_id and str(item_id).strip():
        safe_item = re.sub(r'[^A-Za-z0-9_-]', '_', str(item_id).strip())
        if safe_item:
            exact_re = re.compile(
                rf'^1_{re.escape(safe_item)}_([1-5])'
                r'(?:_[A-Za-z0-9_]+)?\.(?:jpg|jpeg|png|webp)$',
                re.IGNORECASE,
            )
            match = exact_re.match(name)
            if match:
                return int(match.group(1))

    match = _GENERIC_SLOT_RE.match(name)
    if match:
        slot = int(match.group(1))
        if 1 <= slot <= MAX_MAIN_3_4_SLOTS:
            return slot
    return None


def effective_slot_index(candidate: Any) -> int | None:
    """Return candidate's 1..5 slot_index, falling back to filename parsing."""
    raw = getattr(candidate, 'slot_index', None)
    if isinstance(raw, int) and not isinstance(raw, bool):
        if 1 <= raw <= MAX_MAIN_3_4_SLOTS:
            return raw
    return parse_slot_index_from_path(
        getattr(candidate, 'image_path', None),
        getattr(candidate, 'item_id', None),
    )


def candidate_target_aspect(candidate: Any) -> str:
    """Return ``'1:1'`` or ``'3:4'`` (default) for a candidate row/object."""
    raw_aspect = getattr(candidate, 'target_aspect', None)
    if isinstance(raw_aspect, str) and raw_aspect.strip() in ('1:1', '3:4'):
        return raw_aspect.strip()
    note = getattr(candidate, 'generation_note', None)
    if isinstance(note, str) and note.strip():
        try:
            parsed = json.loads(note)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            ar = parsed.get('aspect_ratio')
            if isinstance(ar, str) and ar.strip() in ('1:1', '3:4'):
                return ar.strip()
    name = Path(str(getattr(candidate, 'image_path', '') or '')).name
    if '_1x1' in name.lower():
        return '1:1'
    return '3:4'


def extract_source_url(entry: Any) -> str | None:
    """Extract a non-empty image URL from a string or mapping source entry."""
    if isinstance(entry, str):
        return entry.strip() or None
    if isinstance(entry, dict):
        for key in ('url', 'src', 'picture_path', 'image_url'):
            raw = entry.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    return None


def probe_existing_candidate(
    image_path: Path,
    *,
    output_root: Path | None = None,
    target_aspect: str = '3:4',
    max_bytes: int = MAX_OUTPUT_BYTES,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> tuple[int, int, int] | None:
    """Return ``(width, height, size_bytes)`` when a valid JPEG exists.

    Accepts both legacy minimum-spec candidates (e.g. ``750x1000`` for 3:4,
    ``750x750``/``800x800`` for 1:1) and recommended HD candidates
    (``1440x1920`` / ``1440x1440``), requiring valid JPEG, matching aspect
    ratio, dimensions >= minimum floor, and size <= *max_bytes* (20 MB).
    """
    if output_root is not None and not image_path.resolve().is_relative_to(
        output_root.resolve()
    ):
        return None
    if not image_path.is_file():
        return None
    size_bytes = image_path.stat().st_size
    if size_bytes <= 0 or size_bytes > max_bytes:
        return None
    is_square = target_aspect == '1:1'
    fallback_size = (
        (TARGET_1_1_SIZE, TARGET_1_1_SIZE)
        if is_square
        else (TARGET_WIDTH, TARGET_HEIGHT)
    )
    min_w = MIN_TARGET_1_1_SIZE if is_square else MIN_TARGET_WIDTH
    min_h = MIN_TARGET_1_1_SIZE if is_square else MIN_TARGET_HEIGHT
    expected_aspect = ImageAspect.SQUARE if is_square else ImageAspect.PORTRAIT
    try:
        from PIL import Image  # noqa: PLC0415 -- lazy: Pillow is optional
    except ImportError:
        return (*fallback_size, size_bytes)
    try:
        with Image.open(image_path) as im:
            im.load()
            if (im.format or '').upper() != 'JPEG':
                return None
            w, h = im.size
            if w < min_w or h < min_h:
                return None
            if image_aspect(w, h, aspect_tolerance) != expected_aspect:
                return None
            return (w, h, size_bytes)
    except Exception:
        return None
