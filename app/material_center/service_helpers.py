"""Shared serialization, storage, and archive helpers for Material Center."""

from __future__ import annotations

from datetime import UTC, datetime
import io
from pathlib import Path
from typing import Any
import zipfile

from fastapi import HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.browser.downloads import ARCHIVE_NAME
from app.browser.wrapper import store_slug
from app.config import (
    DOWNLOADS_DIR as _CONFIG_DOWNLOADS_DIR,
    MATERIAL_CENTER_DIR as _CONFIG_MATERIAL_CENTER_DIR,
)
from app.main_3_4.ai_generator_prompts import (
    RATIO_NONCOMPLIANT_GENERATION_MODELS,
    ensure_outside_repo,
)
from app.main_3_4.generator import _write_bytes_atomic
from app.main_3_4.model_registry import default_generation
from app.main_3_4.sucai_readback import normalize_image_url
from app.material_center.spec import (
    COPY_FIELD_LABELS,
    MATERIAL_MAX_BYTES,
    OVERLAY_METHOD,
    MaterialSpecError,
    MaterialType,
    clamp_copy_fields,
    material_filename,
    validate_item_id,
)
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store
from app.vision_gateways import split_gateway_model

_DEFAULT_COPY = {
    'sell_point_1': '',
    'sell_point_2': '',
    'short_title': '',
    'item_title_8': '',
    'recommend_reason': '',
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _store_assets_dir(
    store: Store, item_id: str, downloads_dir: Path | None = None
) -> Path:
    slug = store_slug(store.name, store.id)
    safe_item = validate_item_id(item_id)
    if (
        downloads_dir is not None
        and Path(downloads_dir) != _CONFIG_DOWNLOADS_DIR
    ):
        target = Path(downloads_dir) / slug / 'material_center' / safe_item
    else:
        target = _CONFIG_MATERIAL_CENTER_DIR / slug / safe_item
    try:
        ensure_outside_repo(target)
    except Exception as exc:
        raise MaterialSpecError(str(exc)) from exc
    return target


def resolve_material_asset_path(raw_path: str | Path) -> Path:
    """Resolve candidate asset path, recovering legacy files swept into _prev."""
    path = Path(raw_path)
    if path.is_file():
        return path
    parts = path.parts
    if 'material_center' in parts:
        idx = parts.index('material_center')
        if idx >= 1:
            store_dir = Path(*parts[:idx])
            rel = Path(*parts[idx:])
            prev_root = store_dir / ARCHIVE_NAME
            if prev_root.is_dir():
                matches = sorted(prev_root.glob(f'*/{rel.as_posix()}'))
                for cand in reversed(matches):
                    if cand.is_file():
                        return cand
    return path


def read_material_asset(raw_path: str) -> bytes:
    return resolve_material_asset_path(raw_path).read_bytes()


def _write_asset_sync(
    store: Store,
    item_id: str,
    downloads_dir: Path,
    filename: str,
    raw_bytes: bytes,
    *,
    candidate_id: str | None = None,
) -> Path:
    if len(raw_bytes) > MATERIAL_MAX_BYTES:
        raise MaterialSpecError('候选图片超过素材中心 3MB 上限，未写入文件')
    target_dir = _store_assets_dir(store, item_id, downloads_dir)
    if candidate_id:
        target_dir /= candidate_id
    return _write_bytes_atomic(target_dir / filename, raw_bytes)


def _merge_copy_draft(
    existing: dict[str, Any] | None, qianniu_assets: dict[str, Any]
) -> dict[str, str]:
    merged = dict(_DEFAULT_COPY)
    remote = qianniu_assets.get('copy_fields') or {}
    for k in merged:
        val = (existing or {}).get(k) or remote.get(k) or ''
        merged[k] = str(val)
    return clamp_copy_fields(merged)


def _has_qianniu_asset(item: MaterialCenterItem, mt: MaterialType) -> bool:
    slot = (item.qianniu_assets or {}).get(mt.value) or {}
    return bool(slot.get('url')) and not slot.get('issue')


def overlay_review_allows_approval(cand: MaterialCenterCandidate) -> bool:
    if cand.generation_method != OVERLAY_METHOD:
        return True
    ai = cand.ai_review or {}
    return (
        ai.get('verdict') == 'pass'
        and (ai.get('checks') or {}).get('compliance_and_safety') is True
    )


def _candidate_is_approved(cand: MaterialCenterCandidate) -> bool:
    hr = cand.human_review or {}
    return hr.get('decision') == 'approve' and overlay_review_allows_approval(
        cand
    )


def material_urls_match(
    expected_url: str | None, observed_url: str | None
) -> bool:
    """Compare Qianniu material image URLs tolerating scheme/OSS query differences."""
    exp = str(expected_url or '').strip()
    obs = str(observed_url or '').strip()
    if not exp or not obs:
        return False
    norm_exp = normalize_image_url(exp)
    norm_obs = normalize_image_url(obs)
    if norm_exp and norm_obs and norm_exp == norm_obs:
        return True
    exp_path = norm_exp.split('://', 1)[-1].split('/', 1)[-1].split('?', 1)[0]
    obs_path = norm_obs.split('://', 1)[-1].split('/', 1)[-1].split('?', 1)[0]
    return bool(exp_path and obs_path and exp_path == obs_path)


def _candidate_is_written(
    item: MaterialCenterItem, cand: MaterialCenterCandidate
) -> bool:
    hr = cand.human_review or {}
    written_url = str(hr.get('written_url') or '').strip()
    if not written_url:
        return False
    slot = (item.qianniu_assets or {}).get(cand.material_type) or {}
    if slot.get('issue'):
        return False
    return material_urls_match(written_url, slot.get('url'))


def _candidate_pending_writeback(
    item: MaterialCenterItem, cand: MaterialCenterCandidate
) -> bool:
    return _candidate_is_approved(cand) and not _candidate_is_written(
        item, cand
    )


def _compute_item_status(
    item: MaterialCenterItem, cands: list[MaterialCenterCandidate]
) -> str:
    if any(
        (c.ai_review or {}).get('verdict') == 'reject'
        and not _candidate_is_approved(c)
        for c in cands
    ):
        if any(_candidate_pending_writeback(item, c) for c in cands):
            return 'ready'
        return 'ai_rejected'
    if any((c.human_review or {}).get('decision') is None for c in cands):
        return 'pending_human_review'
    if any(_candidate_pending_writeback(item, c) for c in cands):
        return 'ready'
    if all(
        _has_qianniu_asset(item, mt)
        for mt in (
            MaterialType.WHITE_BG,
            MaterialType.TRANSPARENT,
            MaterialType.SCENE,
        )
    ):
        return 'done'
    return 'synced'


def _candidate_out(
    store_id: str, cand: MaterialCenterCandidate
) -> dict[str, Any]:
    root = f'/api/stores/{store_id}/material-center/candidates'
    return {
        'candidate_id': cand.candidate_id,
        'item_id': cand.item_id,
        'material_type': cand.material_type,
        'image_url': f'{root}/{cand.candidate_id}/download?attachment=0',
        'download_url': f'{root}/{cand.candidate_id}/download?attachment=1',
        'image_format': cand.image_format,
        'width': cand.width,
        'height': cand.height,
        'size_bytes': cand.size_bytes,
        'has_alpha': cand.has_alpha,
        'target_aspect': cand.target_aspect,
        'model': cand.model,
        'generation_method': cand.generation_method,
        'custom_prompt': cand.custom_prompt,
        'generation_note': cand.generation_note,
        'reference_images': list(cand.reference_images or []),
        'ai_review': cand.ai_review,
        'human_review': cand.human_review,
        'created_at': cand.created_at,
    }


def serialize_item(
    item: MaterialCenterItem, cands: list[MaterialCenterCandidate]
) -> dict[str, Any]:
    return {
        'id': item.id,
        'store_id': item.store_id,
        'item_id': item.item_id,
        'title': item.title,
        'price': item.price,
        'shelf_status': item.shelf_status,
        'cover_url': item.cover_url,
        'reference_images': list(item.reference_images or []),
        'qianniu_assets': dict(item.qianniu_assets or {}),
        'copy_draft': dict(item.copy_draft or dict(_DEFAULT_COPY)),
        'status': item.status,
        'last_error': item.last_error,
        'last_synced_at': item.last_synced_at,
        'candidates': [_candidate_out(item.store_id, c) for c in cands],
        'updated_at': item.updated_at,
    }


async def load_item_and_candidates(
    db: AsyncSession, store_id: str, item_id: str
) -> tuple[MaterialCenterItem, list[MaterialCenterCandidate]]:
    row = await db.scalar(
        select(MaterialCenterItem).where(
            MaterialCenterItem.store_id == store_id,
            MaterialCenterItem.item_id == item_id,
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail='未找到该商品素材记录')
    cands = list(
        await db.scalars(
            select(MaterialCenterCandidate)
            .where(MaterialCenterCandidate.center_item_id == row.id)
            .order_by(desc(MaterialCenterCandidate.created_at))
        )
    )
    return row, cands


def _item_missing_types(
    item: MaterialCenterItem, cands: list[MaterialCenterCandidate]
) -> set[str]:
    missing: set[str] = set()
    approved_types = {
        c.material_type for c in cands if _candidate_is_approved(c)
    }
    for mt in (
        MaterialType.WHITE_BG,
        MaterialType.TRANSPARENT,
        MaterialType.SCENE,
    ):
        if not _has_qianniu_asset(item, mt) and mt.value not in approved_types:
            missing.add(mt.value)
    draft = item.copy_draft or {}
    if not any((draft.get(k) or '').strip() for k in _DEFAULT_COPY):
        missing.add('copy')
    return missing


def compute_counts(
    pairs: list[tuple[MaterialCenterItem, list[MaterialCenterCandidate]]],
) -> dict[str, int]:
    counts = {
        'total': len(pairs),
        'missing_white_bg': 0,
        'missing_transparent': 0,
        'missing_scene': 0,
        'missing_copy': 0,
        'pending_human_review': 0,
        'ready': 0,
        'done': 0,
    }
    for item, cands in pairs:
        missing = _item_missing_types(item, cands)
        if 'white_bg' in missing:
            counts['missing_white_bg'] += 1
        if 'transparent' in missing:
            counts['missing_transparent'] += 1
        if 'scene' in missing:
            counts['missing_scene'] += 1
        if 'copy' in missing:
            counts['missing_copy'] += 1
        if item.status == 'pending_human_review':
            counts['pending_human_review'] += 1
        elif item.status == 'ready':
            counts['ready'] += 1
        elif item.status == 'done':
            counts['done'] += 1
    return counts


def _resolve_generation_provider(
    requested_model: str | None,
) -> tuple[str, str, str]:
    chosen = (requested_model or '').strip() or default_generation()
    if not chosen:
        raise HTTPException(
            status_code=400, detail='未配置可用的生图模型，请在设置中检查'
        )
    _, bare = split_gateway_model(chosen)
    if (
        chosen in RATIO_NONCOMPLIANT_GENERATION_MODELS
        or bare in RATIO_NONCOMPLIANT_GENERATION_MODELS
    ):
        raise HTTPException(
            status_code=400,
            detail=f'模型 {chosen} 不遵守尺寸比例参数，请换用支持 1:1 / 3:4 的模型',
        )
    if chosen.startswith('birdsun:'):
        return chosen, chosen.split(':', 1)[1], 'birdsun'
    if chosen.startswith('nano:'):
        return chosen, chosen.split(':', 1)[1], 'nano'
    return chosen, chosen, 'magpie'


def pack_material_archive_sync(
    item: MaterialCenterItem, cands: list[MaterialCenterCandidate]
) -> bytes:
    """Pack approved (else latest non-rejected) candidates + copy_fields.txt."""
    selected: dict[str, MaterialCenterCandidate] = {}
    for mt in (
        MaterialType.WHITE_BG.value,
        MaterialType.TRANSPARENT.value,
        MaterialType.SCENE.value,
    ):
        of_type = [c for c in cands if c.material_type == mt]
        approved = next((c for c in of_type if _candidate_is_approved(c)), None)
        fallback = next(
            (
                c
                for c in of_type
                if (c.human_review or {}).get('decision') != 'reject'
            ),
            None,
        )
        pick = approved or fallback
        if pick is not None:
            selected[mt] = pick

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for mt, cand in selected.items():
            p = resolve_material_asset_path(cand.image_path)
            if p.is_file():
                arc_name = material_filename(
                    item.item_id,
                    mt,
                    ext=cand.image_format,
                    target_aspect=cand.target_aspect,
                )
                zf.writestr(arc_name, p.read_bytes())
        lines = [
            f'商品ID: {item.item_id}',
            f'商品标题: {item.title}',
            '',
        ]
        draft = item.copy_draft or {}
        for k, label in COPY_FIELD_LABELS.items():
            lines.append(f'{label}: {draft.get(k, "")}')
        zf.writestr('copy_fields.txt', '\n'.join(lines).encode('utf-8'))
    return buf.getvalue()


now_iso = _now_iso
has_qianniu_asset = _has_qianniu_asset
resolve_generation_provider = _resolve_generation_provider
