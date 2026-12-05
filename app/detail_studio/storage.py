"""Isolated disk storage and ZIP packaging for 7-slot Detail Studio."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import uuid
import zipfile

from PIL import Image, ImageOps, UnidentifiedImageError

from app import config as app_config
from app.browser.wrapper import store_slug as make_store_slug
from app.detail_studio.schemas import (
    DetailBatchStateOut,
    DetailProductProfileOut,
    DetailProjectOut,
    DetailReferenceOut,
    DetailSlotOut,
)
from app.detail_studio.spec import (
    DETAIL_STAGE_DEFS,
    DETAIL_STUDIO_DEFAULT_ASPECT,
    DETAIL_STUDIO_DEFAULT_WIDTH_PX,
    DetailStudioError,
    detail_export_filename,
    load_detail_preset_templates,
    spec_metadata,
)
from app.main_3_4.ai_generator_prompts import ensure_outside_repo
from app.main_3_4.ecommerce_presets import (
    apply_style_to_prompt,
    clean_and_render_placeholders,
)

MAX_REFERENCE_BYTES = 20 * 1024 * 1024
ALLOWED_IMAGE_EXTS = frozenset({'.png', '.jpg', '.jpeg', '.webp'})
_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$')
_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCKS: dict[str, threading.RLock] = {}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _lock_for(project_id: str) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _PROJECT_LOCKS.get(project_id)
        if lock is None:
            lock = threading.RLock()
            _PROJECT_LOCKS[project_id] = lock
        return lock


def get_detail_studio_root() -> Path:
    """Return ``<VIBE_SELLER_DIR>/detail_studio`` outside the repo."""
    override = os.environ.get('DETAIL_STUDIO_DIR', '').strip()
    if override:
        root = Path(override)
    else:
        env_home = os.environ.get('VIBE_HOME', '').strip()
        base = Path(env_home) if env_home else Path(app_config.VIBE_SELLER_DIR)
        root = base / 'detail_studio'
    ensure_outside_repo(root)
    return root


def sanitize_id(raw: str, *, label: str = 'ID') -> str:
    cleaned = (raw or '').strip()
    if not _ID_RE.fullmatch(cleaned) or '..' in cleaned:
        raise DetailStudioError('INVALID_ID', f'非法的{label}：{raw!r}')
    return cleaned


def resolve_store_slug(
    store_id: str | None, store_name: str | None = None
) -> str:
    sid = (store_id or '').strip()
    if not sid or sid == 'default':
        return 'default'
    slug = make_store_slug(store_name or sid, sid)
    return slug or 'default'


def _write_bytes_atomic(target: Path, data: bytes) -> Path:
    ensure_outside_repo(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{target.stem}.', suffix='.tmp', dir=target.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        os.replace(tmp_path, target)
        return target
    finally:
        tmp_path.unlink(missing_ok=True)


def _write_json_atomic(target: Path, payload: dict) -> Path:
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
    return _write_bytes_atomic(target, encoded)


def _find_project_dir_sync(project_id: str) -> Path | None:
    clean_id = sanitize_id(project_id, label='项目 ID')
    root = get_detail_studio_root()
    if not root.is_dir():
        return None
    for store_dir in sorted(root.iterdir()):
        if not store_dir.is_dir() or store_dir.is_symlink():
            continue
        cand = (store_dir / 'projects' / clean_id).resolve()
        if not cand.is_relative_to(root.resolve()):
            continue
        if cand.is_dir() and (cand / 'manifest.json').is_file():
            return cand
    return None


def _project_dir_for_create(store_slug: str, project_id: str) -> Path:
    clean_id = sanitize_id(project_id, label='项目 ID')
    safe_slug = sanitize_id(store_slug or 'default', label='店铺目录')
    target = get_detail_studio_root() / safe_slug / 'projects' / clean_id
    ensure_outside_repo(target)
    return target


def hydrate_project_urls(project: DetailProjectOut) -> DetailProjectOut:
    base = f'/api/detail-studio/projects/{project.id}'
    refs = [
        ref.model_copy(
            update={
                'preview_url': (
                    f'{base}/assets/refs/{Path(ref.rel_path).name}'
                    if ref.rel_path
                    else ref.preview_url
                )
            }
        )
        for ref in project.references
    ]
    slots: list[DetailSlotOut] = []
    for slot in project.slots:
        if slot.image_rel_path:
            fname = Path(slot.image_rel_path).name
            ts = slot.updated_at or project.updated_at
            qs = f'?v={abs(hash(ts)) % 10_000_000}' if ts else ''
            slots.append(
                slot.model_copy(
                    update={
                        'image_url': f'{base}/assets/outputs/{fname}{qs}',
                        'download_url': (
                            f'{base}/assets/outputs/{fname}?attachment=1'
                        ),
                    }
                )
            )
        else:
            slots.append(
                slot.model_copy(
                    update={'image_url': None, 'download_url': None}
                )
            )
    composition = project.composition
    attachments = {}
    for role in ('prefix', 'long', 'suffix'):
        image = getattr(composition, role)
        if image:
            attachments[role] = image.model_copy(
                update={
                    'url': f'{base}/assets/outputs/{Path(image.rel_path).name}',
                }
            )
    return project.model_copy(
        update={
            'references': refs,
            'slots': slots,
            'composition': composition.model_copy(update=attachments),
        }
    )


def build_initial_slots(
    *,
    product_name: str,
    selling_points: list[str],
    preset_style: str,
    user_hints: str,
    aspect_ratio: str = DETAIL_STUDIO_DEFAULT_ASPECT,
    resolution: str = '',
) -> list[DetailSlotOut]:
    presets = load_detail_preset_templates()
    by_id = {p['slot_id']: p for p in presets}
    selling_str = (
        '、'.join(selling_points)
        if selling_points
        else '精工品质、实用百搭、持久耐用'
    )
    ctx = {
        'prod_name': product_name or '商品',
        'selling_str': selling_str,
        'style': preset_style or '',
    }
    now = now_iso()
    slots: list[DetailSlotOut] = []
    for stage in DETAIL_STAGE_DEFS:
        meta = by_id.get(stage.slot_id) or {}
        tmpl = str(meta.get('template') or '')
        rendered = clean_and_render_placeholders(tmpl, ctx)
        if user_hints.strip():
            rendered = f'{rendered}，特别定制需求：{user_hints.strip()}。'
        if preset_style.strip():
            rendered = apply_style_to_prompt(
                rendered, preset_style.strip(), 'detail'
            )
        slots.append(
            DetailSlotOut(
                slot_id=stage.slot_id,
                index=stage.index,
                stage_name=stage.stage_name,
                title=str(meta.get('title') or stage.default_title),
                desc=str(meta.get('desc') or stage.default_desc),
                template=tmpl,
                default_template=str(meta.get('default_template') or tmpl),
                is_custom=bool(meta.get('is_custom', False)),
                prompt=rendered,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                ref_image_index=0,
                status='idle',
                updated_at=now,
            )
        )
    return slots


def decode_and_measure_image_sync(raw_bytes: bytes) -> tuple[int, int, str]:
    if not raw_bytes:
        raise DetailStudioError('EMPTY_IMAGE', '图片内容为空')
    if len(raw_bytes) > MAX_REFERENCE_BYTES:
        raise DetailStudioError(
            'IMAGE_TOO_LARGE', '参考图体积超过 20MB 上限', status_code=413
        )
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            transposed = ImageOps.exif_transpose(opened)
            fmt = (opened.format or '').upper()
            ext_map = {
                'PNG': 'png',
                'JPEG': 'jpg',
                'JPG': 'jpg',
                'WEBP': 'webp',
            }
            ext = ext_map.get(fmt)
            if not ext or transposed.width <= 0 or transposed.height <= 0:
                raise DetailStudioError(
                    'UNSUPPORTED_IMAGE_FORMAT',
                    '仅支持 PNG / JPG / WEBP 图片格式',
                    status_code=422,
                )
            return transposed.width, transposed.height, ext
    except DetailStudioError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise DetailStudioError(
            'INVALID_IMAGE_BYTES',
            '无法解码图片文件，请确认文件未损坏',
            status_code=422,
        ) from exc


def create_project_sync(
    *,
    store_id: str | None = None,
    store_name: str | None = None,
    item_id: str = '',
    title: str = '',
    product_name: str = '',
    selling_points: list[str] | None = None,
    preset_style: str = '现代极简商业风',
    user_hints: str = '',
    target_width_px: int = DETAIL_STUDIO_DEFAULT_WIDTH_PX,
    default_aspect_ratio: str = DETAIL_STUDIO_DEFAULT_ASPECT,
    default_resolution: str = '',
    ai_model: str = '',
    review_model: str = '',
    auto_review: bool = True,
) -> DetailProjectOut:
    project_id = f'ds_{uuid.uuid4().hex[:12]}'
    clean_store = (store_id or '').strip() or 'default'
    slug = resolve_store_slug(clean_store, store_name)
    pdir = _project_dir_for_create(slug, project_id)
    now = now_iso()
    clean_points = [
        str(s).strip() for s in (selling_points or []) if str(s).strip()
    ]
    clean_prod = (product_name or title or '').strip()
    clean_title = (title or clean_prod or f'详情套图 {project_id[-6:]}').strip()
    slots = build_initial_slots(
        product_name=clean_prod,
        selling_points=clean_points,
        preset_style=preset_style,
        user_hints=user_hints,
        aspect_ratio=default_aspect_ratio,
        resolution=default_resolution,
    )
    project = DetailProjectOut(
        id=project_id,
        store_id=clean_store,
        store_slug=slug,
        item_id=item_id.strip(),
        title=clean_title,
        product_name=clean_prod,
        selling_points=clean_points,
        preset_style=preset_style.strip(),
        user_hints=user_hints.strip(),
        target_width_px=target_width_px,
        default_aspect_ratio=default_aspect_ratio,
        default_resolution=default_resolution,
        ai_model=ai_model.strip(),
        review_model=review_model.strip(),
        auto_review=auto_review,
        profile=DetailProductProfileOut(),
        references=[],
        slots=slots,
        batch_state=DetailBatchStateOut(total=len(slots)),
        created_at=now,
        updated_at=now,
    )
    with _lock_for(project_id):
        (pdir / 'refs').mkdir(parents=True, exist_ok=True)
        (pdir / 'outputs').mkdir(parents=True, exist_ok=True)
        _write_json_atomic(
            pdir / 'manifest.json', project.model_dump(mode='json')
        )
    return hydrate_project_urls(project)


def get_project_sync(project_id: str) -> DetailProjectOut:
    clean_id = sanitize_id(project_id, label='项目 ID')
    with _lock_for(clean_id):
        pdir = _find_project_dir_sync(clean_id)
        if pdir is None:
            raise DetailStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到详情套图项目：{clean_id}',
                status_code=404,
            )
        manifest = pdir / 'manifest.json'
        try:
            raw = json.loads(manifest.read_text(encoding='utf-8'))
            project = DetailProjectOut.model_validate(raw)
        except Exception as exc:
            raise DetailStudioError(
                'PROJECT_CORRUPT',
                f'项目清单文件损坏：{clean_id}',
                status_code=500,
            ) from exc
    return hydrate_project_urls(project)


def update_project_sync(
    project_id: str,
    mutate: Callable[[DetailProjectOut], DetailProjectOut],
) -> DetailProjectOut:
    clean_id = sanitize_id(project_id, label='项目 ID')
    with _lock_for(clean_id):
        pdir = _find_project_dir_sync(clean_id)
        if pdir is None:
            raise DetailStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到详情套图项目：{clean_id}',
                status_code=404,
            )
        manifest = pdir / 'manifest.json'
        raw = json.loads(manifest.read_text(encoding='utf-8'))
        current = DetailProjectOut.model_validate(raw)
        updated = mutate(current)
        if not updated.updated_at or updated.updated_at == current.updated_at:
            updated = updated.model_copy(update={'updated_at': now_iso()})
        _write_json_atomic(manifest, updated.model_dump(mode='json'))
    return hydrate_project_urls(updated)


def list_projects_sync(
    *, store_id: str | None = None
) -> list[DetailProjectOut]:
    root = get_detail_studio_root()
    if not root.is_dir():
        return []
    out: list[DetailProjectOut] = []
    for store_dir in sorted(root.iterdir()):
        projects_dir = store_dir / 'projects'
        if (
            not store_dir.is_dir()
            or store_dir.is_symlink()
            or not projects_dir.is_dir()
        ):
            continue
        for entry in sorted(projects_dir.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            if not (entry / 'manifest.json').is_file():
                continue
            try:
                proj = get_project_sync(entry.name)
            except DetailStudioError:
                continue
            if store_id and proj.store_id != store_id:
                continue
            out.append(proj)
    out.sort(key=lambda p: (p.updated_at, p.created_at), reverse=True)
    return out


def delete_project_sync(project_id: str) -> None:
    clean_id = sanitize_id(project_id, label='项目 ID')
    with _lock_for(clean_id):
        pdir = _find_project_dir_sync(clean_id)
        if pdir is None:
            raise DetailStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到详情套图项目：{clean_id}',
                status_code=404,
            )
        ensure_outside_repo(pdir)
        shutil.rmtree(pdir)


def save_reference_sync(
    project_id: str,
    *,
    filename: str,
    raw_bytes: bytes,
    source_url: str | None = None,
) -> tuple[DetailProjectOut, DetailReferenceOut]:
    clean_id = sanitize_id(project_id, label='项目 ID')
    w, h, ext = decode_and_measure_image_sync(raw_bytes)
    ref_id = f'ref_{uuid.uuid4().hex[:10]}'
    disk_name = f'{ref_id}.{ext}'
    rel_path = f'refs/{disk_name}'
    safe_name = Path(filename or disk_name).name[:120] or disk_name
    with _lock_for(clean_id):
        pdir = _find_project_dir_sync(clean_id)
        if pdir is None:
            raise DetailStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到详情套图项目：{clean_id}',
                status_code=404,
            )
        _write_bytes_atomic(pdir / rel_path, raw_bytes)
        ref = DetailReferenceOut(
            ref_id=ref_id,
            filename=safe_name,
            rel_path=rel_path,
            width=w,
            height=h,
            size_bytes=len(raw_bytes),
            source_url=source_url,
            created_at=now_iso(),
        )

        def _add(proj: DetailProjectOut) -> DetailProjectOut:
            return proj.model_copy(
                update={'references': [*proj.references, ref]}
            )

        updated = update_project_sync(clean_id, _add)
    hydrated_ref = next(r for r in updated.references if r.ref_id == ref_id)
    return updated, hydrated_ref


def remove_reference_sync(project_id: str, ref_id: str) -> DetailProjectOut:
    clean_id = sanitize_id(project_id, label='项目 ID')
    clean_ref = sanitize_id(ref_id, label='参考图 ID')
    with _lock_for(clean_id):
        pdir = _find_project_dir_sync(clean_id)
        if pdir is None:
            raise DetailStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到详情套图项目：{clean_id}',
                status_code=404,
            )

        def _remove(proj: DetailProjectOut) -> DetailProjectOut:
            target = next(
                (r for r in proj.references if r.ref_id == clean_ref), None
            )
            if target is None:
                raise DetailStudioError(
                    'REFERENCE_NOT_FOUND',
                    f'未找到参考图：{clean_ref}',
                    status_code=404,
                )
            if target.rel_path:
                fpath = (pdir / target.rel_path).resolve()
                if fpath.is_relative_to(pdir.resolve()) and fpath.is_file():
                    fpath.unlink(missing_ok=True)
            remaining = [r for r in proj.references if r.ref_id != clean_ref]
            max_idx = max(0, len(remaining) - 1)
            fixed_slots = [
                slot.model_copy(
                    update={
                        'ref_image_index': min(slot.ref_image_index, max_idx)
                    }
                )
                for slot in proj.slots
            ]
            return proj.model_copy(
                update={'references': remaining, 'slots': fixed_slots}
            )

        return update_project_sync(clean_id, _remove)


def save_slot_output_sync(
    project_id: str,
    slot_id: str,
    output_bytes: bytes,
    *,
    ext: str = 'jpg',
) -> str:
    clean_id = sanitize_id(project_id, label='项目 ID')
    clean_slot = sanitize_id(slot_id, label='槽位 ID')
    clean_ext = ext.lstrip('.').lower() or 'jpg'
    disk_name = f'{clean_slot}_{uuid.uuid4().hex[:8]}.{clean_ext}'
    rel_path = f'outputs/{disk_name}'
    with _lock_for(clean_id):
        pdir = _find_project_dir_sync(clean_id)
        if pdir is None:
            raise DetailStudioError(
                'PROJECT_NOT_FOUND',
                f'未找到详情套图项目：{clean_id}',
                status_code=404,
            )
        _write_bytes_atomic(pdir / rel_path, output_bytes)
    return rel_path


def resolve_project_asset_sync(
    project_id: str, kind: str, filename: str
) -> Path:
    if kind not in ('refs', 'outputs'):
        raise DetailStudioError('INVALID_ASSET_KIND', '不支持的素材目录类型')
    clean_id = sanitize_id(project_id, label='项目 ID')
    safe_name = Path(filename or '').name
    if (
        not safe_name
        or safe_name.startswith('.')
        or Path(safe_name).suffix.lower() not in ALLOWED_IMAGE_EXTS
    ):
        raise DetailStudioError('INVALID_FILENAME', '非法的图片文件名')
    pdir = _find_project_dir_sync(clean_id)
    if pdir is None:
        raise DetailStudioError(
            'PROJECT_NOT_FOUND',
            f'未找到详情套图项目：{clean_id}',
            status_code=404,
        )
    sub_root = (pdir / kind).resolve()
    target = (sub_root / safe_name).resolve()
    if not target.is_relative_to(sub_root) or not target.is_file():
        raise DetailStudioError(
            'ASSET_NOT_FOUND', '请求的详情图文件不存在', status_code=404
        )
    return target


def read_project_rel_bytes_sync(project_id: str, rel_path: str) -> bytes:
    clean_id = sanitize_id(project_id, label='项目 ID')
    pdir = _find_project_dir_sync(clean_id)
    if pdir is None:
        raise DetailStudioError(
            'PROJECT_NOT_FOUND',
            f'未找到详情套图项目：{clean_id}',
            status_code=404,
        )
    target = (pdir / rel_path).resolve()
    if not target.is_relative_to(pdir.resolve()) or not target.is_file():
        raise DetailStudioError(
            'ASSET_NOT_FOUND', '图片文件不存在', status_code=404
        )
    return target.read_bytes()


def pack_project_zip_sync(
    project_id: str, *, approved_only: bool = False
) -> tuple[str, bytes]:
    project = get_project_sync(project_id)
    pdir = _find_project_dir_sync(project.id)
    if pdir is None:
        raise DetailStudioError(
            'PROJECT_NOT_FOUND',
            f'未找到详情套图项目：{project.id}',
            status_code=404,
        )

    buf = io.BytesIO()
    meta = spec_metadata()
    exported_count = 0
    manifest_lines = [
        f'项目 ID: {project.id}',
        f'商品名称: {project.product_name or project.title}',
        f'商品 ID: {project.item_id or "未绑定"}',
        f'视觉风格: {project.preset_style or "默认"}',
        f'目标定宽: {project.target_width_px}px',
        f'默认画幅: {project.default_aspect_ratio}',
        f'默认分辨率: {project.default_resolution or "默认"}',
        f'导出模式: {"仅人工已确认" if approved_only else "全部已生成详情图"}',
        '',
        '【淘宝详情规格说明（实事求是标注）】',
        *[f'- {note}' for note in meta['unverified_notes']],
        '',
        '【7 段式详情切片明细】',
    ]

    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        used_names: set[str] = set()
        for slot in sorted(project.slots, key=lambda s: s.index):
            if not slot.image_rel_path:
                manifest_lines.append(
                    f'{slot.index:02d}. [{slot.stage_name}] {slot.title}: 未生成'
                )
                continue
            human_dec = (
                slot.human_review.decision if slot.human_review else 'pending'
            )
            if approved_only and human_dec != 'approve':
                manifest_lines.append(
                    f'{slot.index:02d}. [{slot.stage_name}] {slot.title}: '
                    f'跳过（人工状态={human_dec}）'
                )
                continue
            target = (pdir / slot.image_rel_path).resolve()
            if (
                not target.is_relative_to(pdir.resolve())
                or not target.is_file()
            ):
                continue
            ext = target.suffix.lstrip('.').lower() or 'jpg'
            arc_name = detail_export_filename(
                slot.index, slot.slot_id, slot.title, ext=ext
            )
            if arc_name in used_names:
                arc_name = f'{slot.index:02d}_{slot.slot_id}.{ext}'
            used_names.add(arc_name)
            zf.writestr(arc_name, target.read_bytes())
            exported_count += 1
            ai_verdict = (
                slot.ai_review.verdict if slot.ai_review else 'unreviewed'
            )
            manifest_lines.append(
                f'{slot.index:02d}. [{slot.stage_name}] {arc_name} | '
                f'{slot.width}x{slot.height} | '
                f'{slot.aspect_ratio} / {slot.resolution or "默认"} | '
                f'AI={ai_verdict} | 人工={human_dec} | 提示词={slot.prompt}'
            )

        if exported_count == 0:
            raise DetailStudioError(
                'NO_EXPORTABLE_IMAGES',
                '当前没有可导出的详情图（请先生成图片，或关闭“仅导出已确认”）',
                status_code=400,
            )
        zf.writestr(
            'detail_manifest.txt', '\n'.join(manifest_lines).encode('utf-8')
        )

    safe_prod = re.sub(
        r'[^A-Za-z0-9_\-\u4e00-\u9fff]',
        '_',
        project.product_name or project.title or project.id,
    ).strip('_')[:40]
    zip_name = f'detail_7set_{safe_prod or project.id}.zip'
    return zip_name, buf.getvalue()
