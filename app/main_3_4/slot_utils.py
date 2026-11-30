"""Pure per-slot helpers and explicit-method zero-edit 3:4 rendering."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import inspect
import json
from pathlib import Path
import re
import tempfile
from typing import Any

from app.browser.wrapper import (
    store_slug as derive_store_slug,
    validate_store_slug,
)
from app.main_3_4.generator import (
    DEFAULT_BLUR_RADIUS,
    DEFAULT_EDGE_STRIP_PX,
    DEFAULT_EDGE_VARIANCE_THRESHOLD,
    DEFAULT_JPEG_QUALITY,
    FALLBACK_JPEG_QUALITY,
    MAX_MAIN_3_4_SLOTS,
    MAX_OUTPUT_BYTES,
    TARGET_ASPECT_RATIO,
    TARGET_HEIGHT,
    TARGET_WIDTH,
    EdgeAnalysis,
    ExtensionMethod,
    GeneratedImageResult,
    GenerationError,
    GenerationFailureReason,
    _build_flat_gradient_background,
    _encode_with_single_downshift,
    _load_and_validate_source,
    _load_pillow,
    _RenderOptions,
    _resolve_target_dir,
    _to_opaque_rgb,
    _verify_encoded_jpeg,
    _write_bytes_atomic,
    analyze_edge_strips,
    candidate_filename,
    generate_main_3_4_image,
)
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE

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
    """Resolve and guard the output directory for generated 3:4 candidates."""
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


def generate_slot_from_bytes(
    raw_bytes: bytes,
    item_id: str,
    slot_index: int,
    output_dir: Path,
    staging_dir: Path | None,
    forced_method: ExtensionMethod | None = None,
) -> GeneratedImageResult:
    """Stage source bytes in a temp dir and render one 3:4 slot JPEG."""
    if staging_dir is not None:
        staging_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix='main34_src_', dir=staging_dir
    ) as tmp_dir:
        src_path = Path(tmp_dir) / f'slot_{slot_index}.img'
        src_path.write_bytes(raw_bytes)
        return generate_main_3_4_image_with_method(
            src_path,
            item_id,
            slot_index,
            forced_method=forced_method,
            output_dir=output_dir,
        )


def build_slot_retry_plan(
    all_candidates: Sequence[Any],
    retry_slots: Sequence[int],
    *,
    increment_retry: bool = True,
) -> tuple[dict[int, ExtensionMethod], dict[int, int]]:
    """Compute per-slot switched extension method and next retry count."""
    overrides: dict[int, ExtensionMethod] = {}
    retry_counts: dict[int, int] = {}
    for slot in retry_slots:
        hist = [c for c in all_candidates if effective_slot_index(c) == slot]
        tried, last_method = tried_extension_methods(hist)
        switched = choose_retry_extension_method(tried, last_method)
        if switched is not None:
            overrides[slot] = switched
        prev_max = max(
            (int(getattr(c, 'retry_count', 0) or 0) for c in hist), default=0
        )
        retry_counts[slot] = prev_max + (1 if increment_retry else 0)
    return overrides, retry_counts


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
) -> str:
    """Serialize one per-candidate ``human_review`` JSON payload."""
    import json as _json  # noqa: PLC0415

    return _json.dumps(
        {
            'decision': decision,
            'note': note,
            'checklist': checklist or {},
            'reviewer_id': reviewer_id,
            'reviewed_at': reviewed_at,
        },
        ensure_ascii=False,
    )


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
    import inspect as _inspect  # noqa: PLC0415

    merged = dict(base_kwargs)
    try:
        sig = _inspect.signature(fn)
        accepts_kw = any(
            p.kind == _inspect.Parameter.VAR_KEYWORD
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


def extract_extension_method_from_note(
    note: str | None,
) -> ExtensionMethod | None:
    """Read the border-extension method recorded in ``generation_note``."""
    if not note or not isinstance(note, str):
        return None
    lowered = note.lower()
    for method in (
        ExtensionMethod.FLAT_GRADIENT,
        ExtensionMethod.BLURRED_COVER,
    ):
        token = f'extend:{method.value}'
        if token in lowered:
            return method
    idx_flat = lowered.find(ExtensionMethod.FLAT_GRADIENT.value)
    idx_blur = lowered.find(ExtensionMethod.BLURRED_COVER.value)
    if idx_flat >= 0 and (idx_blur < 0 or idx_flat < idx_blur):
        return ExtensionMethod.FLAT_GRADIENT
    if idx_blur >= 0:
        return ExtensionMethod.BLURRED_COVER
    return None


def alternate_extension_method(
    previous: ExtensionMethod,
) -> ExtensionMethod:
    """Switch ``flat_gradient <-> blurred_cover`` for meaningful retries."""
    if previous is ExtensionMethod.FLAT_GRADIENT:
        return ExtensionMethod.BLURRED_COVER
    return ExtensionMethod.FLAT_GRADIENT


def tried_extension_methods(
    candidates: Sequence[Any],
) -> tuple[set[ExtensionMethod], ExtensionMethod | None]:
    """Return all extension methods tried so far and the most recent one."""
    tried: set[ExtensionMethod] = set()
    last_method: ExtensionMethod | None = None
    for cand in candidates:
        method = extract_extension_method_from_note(
            getattr(cand, 'generation_note', None)
        )
        if method is not None:
            tried.add(method)
            last_method = method
    return tried, last_method


def choose_retry_extension_method(
    tried: set[ExtensionMethod],
    last_method: ExtensionMethod | None,
) -> ExtensionMethod | None:
    """Pick the alternate extension method on retry when a prior one exists."""
    if last_method is None:
        return None
    alt = alternate_extension_method(last_method)
    if alt not in tried:
        return alt
    return alt


def format_extend_generation_note(
    method: ExtensionMethod,
    *,
    switched_from: ExtensionMethod | None = None,
    retry_count: int = 0,
) -> str:
    """Build a non-empty, parseable ``generation_note`` for extend candidates."""
    if switched_from is not None:
        return (
            f'extend:{method.value} '
            f'(retry #{retry_count}, switched from {switched_from.value})'
        )
    if retry_count > 0:
        return f'extend:{method.value} (retry #{retry_count})'
    return f'extend:{method.value} (auto)'


def probe_existing_candidate(
    image_path: Path, *, output_root: Path | None = None
) -> tuple[int, int, int] | None:
    """Return ``(width, height, size_bytes)`` when a valid 3:4 JPEG exists."""
    if output_root is not None and not image_path.resolve().is_relative_to(
        output_root.resolve()
    ):
        return None
    if not image_path.is_file() or image_path.stat().st_size <= 0:
        return None
    size_bytes = image_path.stat().st_size
    try:
        from PIL import Image  # noqa: PLC0415 -- lazy: Pillow is optional
    except ImportError:
        return (TARGET_WIDTH, TARGET_HEIGHT, size_bytes)
    try:
        with Image.open(image_path) as im:
            im.load()
            if (im.format or '').upper() != 'JPEG' or im.size != (
                TARGET_WIDTH,
                TARGET_HEIGHT,
            ):
                return None
            return (TARGET_WIDTH, TARGET_HEIGHT, size_bytes)
    except Exception:
        return None


def generate_main_3_4_image_with_method(
    source_path: str | Path,
    item_id: str,
    slot_index: int = 1,
    *,
    forced_method: ExtensionMethod | None = None,
    store_slug: str | None = None,
    output_dir: str | Path | None = None,
    downloads_root: str | Path | None = None,
    max_bytes: int = MAX_OUTPUT_BYTES,
    initial_quality: int = DEFAULT_JPEG_QUALITY,
    fallback_quality: int = FALLBACK_JPEG_QUALITY,
    variance_threshold: float = DEFAULT_EDGE_VARIANCE_THRESHOLD,
    blur_radius: float = DEFAULT_BLUR_RADIUS,
    strip_height: int = DEFAULT_EDGE_STRIP_PX,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> GeneratedImageResult:
    """Generate a 1440x1920 3:4 JPEG, optionally forcing the extension method.

    Source pixels inside the placed central rectangle are never altered:
    switching ``flat_gradient <-> blurred_cover`` only changes the top/bottom
    padding bands.
    """
    if forced_method is None:
        return generate_main_3_4_image(
            source_path,
            item_id,
            slot_index,
            store_slug=store_slug,
            output_dir=output_dir,
            downloads_root=downloads_root,
            max_bytes=max_bytes,
            initial_quality=initial_quality,
            fallback_quality=fallback_quality,
            variance_threshold=variance_threshold,
            blur_radius=blur_radius,
            strip_height=strip_height,
            aspect_tolerance=aspect_tolerance,
        )

    Image, ImageFilter, ImageOps, _stat = _load_pillow()
    if blur_radius < 0:
        raise GenerationError(
            GenerationFailureReason.INVALID_REQUEST,
            f'blur_radius must be >= 0; got {blur_radius}',
        )
    target_dir = _resolve_target_dir(
        store_slug=store_slug,
        output_dir=output_dir,
        downloads_root=downloads_root,
    )
    opts = _RenderOptions(
        max_bytes=max_bytes,
        initial_quality=initial_quality,
        fallback_quality=fallback_quality,
        variance_threshold=variance_threshold,
        blur_radius=blur_radius,
        strip_height=strip_height,
        aspect_tolerance=aspect_tolerance,
    )
    src = Path(source_path)
    filename = candidate_filename(item_id, slot_index)
    rgb, src_w, src_h = _load_and_validate_source(
        src, slot_index=slot_index, aspect_tolerance=opts.aspect_tolerance
    )
    source_rgb = _to_opaque_rgb(rgb, Image)
    scaled_h = round(src_h * TARGET_WIDTH / src_w)
    if scaled_h > TARGET_HEIGHT:
        raise GenerationError(
            GenerationFailureReason.SOURCE_NOT_SQUARE,
            f'Scaled height {scaled_h} > {TARGET_HEIGHT}',
            source_path=src,
            slot_index=slot_index,
            width=src_w,
            height=src_h,
        )
    scaled = (
        source_rgb
        if (src_w, src_h) == (TARGET_WIDTH, scaled_h)
        else source_rgb.resize(
            (TARGET_WIDTH, scaled_h), Image.Resampling.LANCZOS
        )
    )
    raw_analysis = analyze_edge_strips(
        scaled,
        strip_height=opts.strip_height,
        variance_threshold=opts.variance_threshold,
        blur_radius=opts.blur_radius,
    )
    analysis = EdgeAnalysis(
        method=forced_method,
        reason=(
            f'forced {forced_method.value} '
            f'(edge variance {raw_analysis.edge_variance:.2f})'
        ),
        edge_variance=raw_analysis.edge_variance,
        top_variance=raw_analysis.top_variance,
        bottom_variance=raw_analysis.bottom_variance,
        variance_threshold=raw_analysis.variance_threshold,
        strip_height_px=raw_analysis.strip_height_px,
        top_mean_rgb=raw_analysis.top_mean_rgb,
        bottom_mean_rgb=raw_analysis.bottom_mean_rgb,
    )
    top_pad = (TARGET_HEIGHT - scaled_h) // 2
    placed_box = (0, top_pad, TARGET_WIDTH, top_pad + scaled_h)
    if forced_method is ExtensionMethod.FLAT_GRADIENT:
        canvas = _build_flat_gradient_background(
            analysis, scaled_height=scaled_h, top_pad=top_pad
        )
    else:
        cover = ImageOps.fit(
            scaled,
            (TARGET_WIDTH, TARGET_HEIGHT),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        canvas = cover.filter(ImageFilter.GaussianBlur(radius=opts.blur_radius))
    canvas.paste(scaled, (0, top_pad))
    if canvas.size != (TARGET_WIDTH, TARGET_HEIGHT):
        raise GenerationError(
            GenerationFailureReason.OUTPUT_DIMENSIONS_INVALID,
            f'Canvas size {canvas.size} != {(TARGET_WIDTH, TARGET_HEIGHT)}',
            source_path=src,
            slot_index=slot_index,
            width=canvas.width,
            height=canvas.height,
        )
    if canvas.crop(placed_box).tobytes() != scaled.tobytes():
        raise AssertionError('Placed rectangle drifted from scaled source')

    jpeg_bytes, quality_used, downshifted, attempts = (
        _encode_with_single_downshift(
            canvas, opts=opts, source_path=src, slot_index=slot_index
        )
    )
    _verify_encoded_jpeg(jpeg_bytes, source_path=src, slot_index=slot_index)
    out_path = _write_bytes_atomic(target_dir / filename, jpeg_bytes)
    return GeneratedImageResult(
        item_id=item_id.strip(),
        slot_index=slot_index,
        source_path=src,
        output_path=out_path,
        filename=filename,
        source_width=src_w,
        source_height=src_h,
        width=TARGET_WIDTH,
        height=TARGET_HEIGHT,
        aspect_ratio=TARGET_ASPECT_RATIO,
        size_bytes=len(jpeg_bytes),
        placed_box=placed_box,
        method=forced_method,
        choice_reason=analysis.reason,
        edge_analysis=analysis,
        jpeg_quality=quality_used,
        quality_downshifted=downshifted,
        encode_attempts=attempts,
        model_used=None,
    )
