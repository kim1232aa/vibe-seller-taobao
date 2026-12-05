"""Store-platform guards, JSON/path helpers, and writeback planning."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import json
from pathlib import Path
import sys
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import VIBE_SELLER_DIR
from app.main_3_4.schemas import WritebackPlanResponse, WritebackPlanSlotOut
from app.main_3_4.slot_state import (
    evaluate_human_confirm_completeness,
    parse_slot_occupancy,
    select_active_candidates_by_slot,
)
from app.main_3_4.slot_utils import (
    candidate_target_aspect,
    effective_slot_index,
    extract_source_url,
    resolve_candidate_source_index,
)
from app.models.main_3_4 import Main34Candidate, Main34Item
from app.models.store import Store
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)

SUPPORTED_PLATFORMS = frozenset({'taobao', 'tmall'})
VALID_SHELF_STATUSES = frozenset({'on_sale', 'in_stock', 'delisted'})

_DEFAULT_VIBE_SELLER_DIR = VIBE_SELLER_DIR
_SKIP_NAMES = frozenset({'.claude', '.mcp.json', 'CLAUDE.md'})
_AUTHORIZED_SUBDIRS = ('tasks', 'stores', 'main_3_4')


def _vibe_seller_dir() -> Path:
    repo_mod = sys.modules.get('app.main_3_4.repository')
    if repo_mod is not None:
        patched = getattr(repo_mod, 'VIBE_SELLER_DIR', None)
        if patched is not None and patched is not _DEFAULT_VIBE_SELLER_DIR:
            return patched
    return VIBE_SELLER_DIR


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def parse_json_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def parse_json_dict(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def store_platforms(store: Store) -> list[str]:
    """Resolve normalized platforms matching ``app/routers/stores.py``."""
    try:
        pc = (
            json.loads(store.platform_countries)
            if store.platform_countries
            else {}
        )
    except (ValueError, TypeError):
        pc = {}
    if isinstance(pc, dict) and pc:
        raw = list(pc.keys())
    else:
        try:
            parsed = json.loads(store.platforms) if store.platforms else []
        except (ValueError, TypeError):
            parsed = []
        raw = parsed if isinstance(parsed, list) else []
    return [str(p).strip().lower() for p in raw if str(p).strip()]


def is_supported_store(store: Store) -> bool:
    """True only when the store targets Taobao or Tmall."""
    return bool(SUPPORTED_PLATFORMS & set(store_platforms(store)))


async def require_store(db: AsyncSession, store_id: str) -> Store:
    store = await db.get(Store, store_id)
    if store is None:
        raise HTTPException(status_code=404, detail='Store not found')
    return store


async def require_taobao_store(db: AsyncSession, store_id: str) -> Store:
    store = await require_store(db, store_id)
    if not is_supported_store(store):
        raise HTTPException(
            status_code=400,
            detail=(
                '3:4 main-image workbench is only supported for taobao or '
                'tmall stores'
            ),
        )
    return store


def build_writeback_plan(
    item: Main34Item,
    all_candidates: Sequence[Main34Candidate],
) -> WritebackPlanResponse:
    """Build the ordered per-slot writeback plan from confirmed candidates."""
    sources = parse_json_list(item.source_images)
    occupancy = parse_slot_occupancy(item.slot_occupancy)
    active = select_active_candidates_by_slot(all_candidates)
    all_confirmed, missing_slots, approved = (
        evaluate_human_confirm_completeness(sources, occupancy, active)
    )
    plan_slots: list[WritebackPlanSlotOut] = []
    file_missing: list[int] = []
    for cand in approved:
        slot = effective_slot_index(cand)
        try:
            resolve_candidate_path(cand, require_exists=True)
        except HTTPException:
            # Approved on paper but the image file is gone from disk —
            # the slot is not writable until a fresh candidate exists.
            if slot is not None:
                file_missing.append(slot)
            continue
        refs = parse_json_list(cand.reference_images)
        src_url = extract_source_url(refs[0]) if refs else None
        if src_url is None and slot is not None and slot <= len(sources):
            src_url = extract_source_url(sources[slot - 1])
        plan_slots.append(
            WritebackPlanSlotOut(
                slot_index=slot,
                candidate_id=cand.candidate_id,
                image_path=cand.image_path,
                filename=Path(cand.image_path.replace('\\', '/')).name,
                download_url=(
                    f'/api/stores/{item.store_id}/main-3-4/candidates/'
                    f'{cand.candidate_id}/download'
                ),
                source_index=resolve_candidate_source_index(cand, sources),
                source_image_url=src_url,
                target_aspect=candidate_target_aspect(cand),
            )
        )
    return WritebackPlanResponse(
        store_id=item.store_id,
        item_id=item.item_id,
        status=item.status,
        ready=all_confirmed and not file_missing and bool(plan_slots),
        missing_slots=sorted({*missing_slots, *file_missing}),
        slots=plan_slots,
    )


def count_valid_3_4_images(entries: list[Any]) -> int:
    """Count entries with a URL and verified portrait dimensions."""
    count = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = (
            entry.get('url')
            or entry.get('src')
            or entry.get('picture_path')
            or ''
        )
        width = entry.get('width')
        height = entry.get('height')
        if not isinstance(url, str) or not url.strip():
            continue
        if not isinstance(width, int) or not isinstance(height, int):
            continue
        if width <= 0 or height <= 0:
            continue
        if (
            image_aspect(width, height, DEFAULT_ASPECT_TOLERANCE)
            == ImageAspect.PORTRAIT
        ):
            count += 1
    return count


def _has_forbidden_segment(parts: tuple[str, ...]) -> bool:
    return any(
        not part or part == '..' or part.startswith('.') or part in _SKIP_NAMES
        for part in parts
    )


def _has_symlink_inside(root: Path, rel_parts: tuple[str, ...]) -> bool:
    for idx in range(1, len(rel_parts) + 1):
        if (root / Path(*rel_parts[:idx])).is_symlink():
            return True
    return False


def _authorized_roots(task_id: str | None) -> list[tuple[Path, Path]]:
    base_dir = _vibe_seller_dir()
    tasks_unres = base_dir / 'tasks'
    tasks_res = tasks_unres.resolve()
    if task_id and task_id.strip():
        tid = task_id.strip()
        if (
            '/' in tid
            or '\\' in tid
            or '..' in tid
            or tid.startswith('.')
            or tid in _SKIP_NAMES
        ):
            raise HTTPException(status_code=400, detail='Invalid task id')
        unres = tasks_unres / tid
        if unres.is_symlink():
            raise HTTPException(status_code=400, detail='Invalid task id')
        res = unres.resolve()
        if not res.is_relative_to(tasks_res) or res == tasks_res:
            raise HTTPException(status_code=400, detail='Invalid task id')
        return [(unres, res)]
    roots: list[tuple[Path, Path]] = []
    for sub in _AUTHORIZED_SUBDIRS:
        unres = base_dir / sub
        if not unres.is_symlink():
            roots.append((unres, unres.resolve()))
    return roots


def contain_candidate_path(
    raw: str,
    *,
    task_id: str | None = None,
    require_exists: bool = False,
) -> Path:
    """Resolve *raw* strictly within authorized workspace directories.

    Mirrors ``app.routers.tasks_files`` (``_safe_task_file`` /
    ``_contained_result_file``): rejects traversal, dotfiles, symlinks,
    and paths outside ``tasks/``, ``stores/``, or ``main_3_4/``.
    """
    if not (
        isinstance(raw, str)
        and 0 < len(raw.strip()) <= 512
        and '\n' not in raw
        and '\x00' not in raw
    ):
        raise HTTPException(
            status_code=400, detail='Invalid candidate image path'
        )
    probe = raw.strip()
    if len(probe) >= 2 and probe[0] == probe[-1] and probe[0] in ('"', "'"):
        probe = probe[1:-1].strip()
    if not probe or '..' in Path(probe).parts:
        raise HTTPException(
            status_code=400, detail='Path traversal is not allowed'
        )
    roots = _authorized_roots(task_id)
    if not roots:
        raise HTTPException(
            status_code=400, detail='No authorized candidate image root'
        )

    cand_input = Path(probe)
    target: Path | None = None
    if cand_input.is_absolute():
        if cand_input.is_symlink():
            raise HTTPException(
                status_code=400,
                detail='Symlinks are not allowed in candidate image paths',
            )
        try:
            resolved = cand_input.resolve()
        except OSError as exc:
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            ) from exc
        for unres_root, res_root in roots:
            if resolved.is_relative_to(res_root) and resolved != res_root:
                rel_res = resolved.relative_to(res_root).parts
                if _has_forbidden_segment(rel_res):
                    raise HTTPException(
                        status_code=400, detail='Invalid candidate image path'
                    )
                if cand_input.is_relative_to(
                    unres_root
                ) and _has_symlink_inside(
                    unres_root, cand_input.relative_to(unres_root).parts
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            'Symlinks are not allowed in candidate image paths'
                        ),
                    )
                if cand_input.is_relative_to(res_root) and _has_symlink_inside(
                    res_root, cand_input.relative_to(res_root).parts
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            'Symlinks are not allowed in candidate image paths'
                        ),
                    )
                target = resolved
                break
        if target is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    'Candidate image path must stay inside an authorized '
                    'workspace directory'
                ),
            )
    else:
        rel = probe[2:] if probe.startswith('./') else probe
        rel_path = Path(rel)
        if not rel_path.parts or _has_forbidden_segment(rel_path.parts):
            raise HTTPException(
                status_code=400, detail='Invalid relative candidate image path'
            )
        chosen = roots[-1]
        if len(roots) > 1:
            for root_pair in roots:
                probe_path = root_pair[0] / rel_path
                if (
                    probe_path.is_symlink()
                    or probe_path.exists()
                    or (root_pair[0] / rel_path.parts[0]).exists()
                ):
                    chosen = root_pair
                    break
        unres_root, res_root = chosen
        if _has_symlink_inside(unres_root, rel_path.parts):
            raise HTTPException(
                status_code=400,
                detail='Symlinks are not allowed in candidate image paths',
            )
        try:
            resolved = (unres_root / rel_path).resolve()
        except OSError as exc:
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            ) from exc
        if not resolved.is_relative_to(res_root) or resolved == res_root:
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            )
        if _has_forbidden_segment(resolved.relative_to(res_root).parts):
            raise HTTPException(
                status_code=400, detail='Invalid candidate image path'
            )
        target = resolved

    if require_exists and not target.is_file():
        raise HTTPException(
            status_code=404, detail='Candidate image file not found'
        )
    return target


def resolve_candidate_path(
    candidate: Main34Candidate,
    *,
    require_exists: bool = False,
) -> Path:
    """Resolve an attached candidate path within authorized workspace roots."""
    return contain_candidate_path(
        candidate.image_path,
        task_id=candidate.task_id,
        require_exists=require_exists,
    )
