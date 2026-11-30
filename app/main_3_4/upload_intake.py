"""Deterministic validation, atomic storage, and slot helpers for uploads.

Handles per-slot local image uploads for the Taobao/Tmall 3:4 workbench
without modifying the user's bytes (no silent resize, crop, compression, or
aspect conversion) and keeps all saved files inside the authorized
``~/.vibe-seller/main_3_4/<store_slug>/`` directory.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import io
import os
from pathlib import Path
import secrets
import tempfile
from typing import Any

from fastapi import UploadFile

from app.browser.wrapper import (
    store_slug as derive_store_slug,
    validate_store_slug,
)
from app.main_3_4.image_decode import ReviewFormat
from app.main_3_4.qianniu_spec import (
    MAX_MAIN_3_4_SLOTS,
    VERIFIED_MODAL_MAX_BYTES,
    candidate_filename,
)
from app.main_3_4.review import (
    MIN_HEIGHT,
    MIN_WIDTH,
    check_image_bytes,
)
from app.main_3_4.slot_state import (
    select_active_candidates_by_slot as select_active_candidates_by_slot,
)
from app.main_3_4.slot_utils import (
    candidate_target_aspect as candidate_target_aspect,
    effective_slot_index as effective_slot_index,
    extract_source_url as extract_source_url,
    parse_slot_index_from_path as parse_slot_index_from_path,
)
from app.models.store import Store
from app.taobao_publish.models import DEFAULT_ASPECT_TOLERANCE, ImageAspect
from app.uploads import safe_suffix

MAX_UPLOAD_BYTES = VERIFIED_MODAL_MAX_BYTES
UPLOAD_READ_CHUNK_BYTES = 1024 * 1024
ALLOWED_UPLOAD_EXTENSIONS = frozenset({'.jpg', '.jpeg', '.png'})
UPLOAD_GENERATION_METHOD = 'upload'
UPLOAD_PROMPT_VERSION = 'upload'
UPLOAD_NOTE_PREFIX = '用户上传'

_REPO_ROOT = Path(__file__).resolve().parents[2]


class UploadValidationError(ValueError):
    """Typed failure carrying deterministic reason codes and measured detail."""

    def __init__(
        self,
        reasons: tuple[str, ...],
        detail: str,
        *,
        status_code: int = 400,
        width: int | None = None,
        height: int | None = None,
        size_bytes: int | None = None,
    ) -> None:
        self.reasons = reasons
        self.detail = detail
        self.status_code = status_code
        self.width = width
        self.height = height
        self.size_bytes = size_bytes
        super().__init__(detail)


@dataclass(frozen=True)
class ValidatedUploadImage:
    """Measured metadata for an upload that passed deterministic checks."""

    data: bytes
    image_format: ReviewFormat
    width: int
    height: int
    size_bytes: int
    aspect: ImageAspect
    risk: str = 'none'

    @property
    def extension(self) -> str:
        return 'png' if self.image_format == ReviewFormat.PNG else 'jpg'

    @property
    def generation_note(self) -> str:
        fmt_label = self.image_format.value.upper()
        return (
            f'{UPLOAD_NOTE_PREFIX}（{self.width}×{self.height}，{fmt_label}）'
        )


@dataclass(frozen=True)
class SavedSlotUpload:
    """On-disk location produced by atomic non-overwriting slot storage."""

    path: Path
    filename: str
    store_slug: str
    size_bytes: int


def _format_mb(num_bytes: int) -> str:
    mb = num_bytes / (1024 * 1024)
    if mb >= 1:
        return f'{mb:.2f}MB'
    kb = num_bytes / 1024
    if kb >= 1:
        return f'{kb:.1f}KB'
    return f'{num_bytes}B'


def validate_slot_index(slot_index: int) -> int:
    """Ensure *slot_index* is an integer in 1..5."""
    if (
        not isinstance(slot_index, int)
        or isinstance(slot_index, bool)
        or not 1 <= slot_index <= MAX_MAIN_3_4_SLOTS
    ):
        raise UploadValidationError(
            ('invalid_slot_index',),
            (
                f'格位编号无效（invalid_slot_index：实测 {slot_index}，'
                f'仅支持 1~{MAX_MAIN_3_4_SLOTS}）'
            ),
        )
    return slot_index


def validate_item_id_segment(item_id: str) -> str:
    """Reject traversal tokens or separators in *item_id*."""
    if not isinstance(item_id, str):
        raise UploadValidationError(('invalid_item_id',), '商品编号无效')
    stripped = item_id.strip()
    if (
        not stripped
        or '..' in stripped
        or '/' in stripped
        or '\\' in stripped
        or '\x00' in stripped
        or stripped.startswith('.')
    ):
        raise UploadValidationError(
            ('path_traversal',),
            f'商品编号包含非法路径字符（path_traversal：{item_id!r}）',
        )
    return stripped


def validate_upload_filename(filename: str | None) -> str | None:
    """Reject path traversal and non-JPG/PNG extensions on uploaded names."""
    if filename is None:
        return None
    raw = str(filename).strip()
    if not raw:
        return None
    if (
        '..' in raw
        or '/' in raw
        or '\\' in raw
        or '\x00' in raw
        or '\n' in raw
        or '\r' in raw
        or raw.startswith('.')
    ):
        raise UploadValidationError(
            ('path_traversal',),
            '文件名包含非法路径字符，已拒绝（path_traversal：不允许路径穿越）',
        )
    raw_suffix = Path(raw).suffix
    if raw_suffix:
        ext = safe_suffix(raw)
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            raise UploadValidationError(
                ('unsupported_format',),
                (
                    '仅支持 JPG/JPEG/PNG 图片'
                    f'（unsupported_format：实测扩展名 {raw_suffix}）'
                ),
            )
    return raw


async def read_upload_bytes_bounded(
    file: UploadFile,
    *,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> bytes:
    """Stream *file* in bounded chunks, rejecting payloads > *max_bytes*."""
    declared_size = getattr(file, 'size', None)
    if isinstance(declared_size, int) and declared_size > max_bytes:
        raise UploadValidationError(
            ('file_too_large',),
            (
                '文件大小超过上限'
                f'（file_too_large：实测 {_format_mb(declared_size)}，'
                f'上限 {_format_mb(max_bytes)}）'
            ),
            size_bytes=declared_size,
        )

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadValidationError(
                ('file_too_large',),
                (
                    '文件大小超过上限'
                    f'（file_too_large：实测超过 {_format_mb(total)}，'
                    f'上限 {_format_mb(max_bytes)}）'
                ),
                size_bytes=total,
            )
        chunks.append(chunk)

    if total == 0:
        raise UploadValidationError(
            ('empty_file',),
            '上传文件为空（empty_file：实测 0B）',
            size_bytes=0,
        )
    return b''.join(chunks)


def _classify_blank_or_solid(data: bytes, *, solid_tolerance: int = 2) -> str:
    """Distinguish all-transparent/pure-white blank images from solid fills."""
    try:
        from PIL import Image  # noqa: PLC0415 — lazy: Pillow is optional
    except ImportError:
        return 'blank'
    try:
        with Image.open(io.BytesIO(data)) as img:
            rgba = img.convert('RGBA')
            (r0, r1), (g0, g1), (b0, b1), (a0, a1) = rgba.getextrema()
            if a1 == 0:
                return 'blank'
            if (
                r0 >= 255 - solid_tolerance
                and g0 >= 255 - solid_tolerance
                and b0 >= 255 - solid_tolerance
                and r1 - r0 <= solid_tolerance
                and g1 - g0 <= solid_tolerance
                and b1 - b0 <= solid_tolerance
                and a1 - a0 <= solid_tolerance
            ):
                return 'blank'
            return 'solid'
    except Exception:
        return 'solid'


def validate_uploaded_image_bytes(
    data: bytes,
    *,
    filename: str | None = None,
    max_bytes: int = MAX_UPLOAD_BYTES,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    solid_tolerance: int = 2,
    target_aspect: ImageAspect = ImageAspect.PORTRAIT,
) -> ValidatedUploadImage:
    """Run layer-1 deterministic validation on raw uploaded image bytes.

    Never resizes, crops, re-encodes, or compresses the bytes. Raises
    :class:`UploadValidationError` with exact measured metrics on failure.
    """
    clean_name = validate_upload_filename(filename)
    det = check_image_bytes(
        data,
        filename=clean_name,
        max_bytes=max_bytes,
        tolerance=tolerance,
        solid_tolerance=solid_tolerance,
        expected_aspect=target_aspect,
    )
    if not det.ok:
        messages: list[str] = []
        w, h = det.width, det.height
        ratio_text = f'{w / h:.2f}' if (w and h) else '--'
        size_val = det.size_bytes if det.size_bytes is not None else len(data)
        for code in det.reasons:
            if code == 'empty_file':
                messages.append('上传文件为空（empty_file：实测 0B）')
            elif code == 'file_too_large':
                messages.append(
                    '文件大小超过上限'
                    f'（file_too_large：实测 {_format_mb(size_val)}，'
                    f'上限 {_format_mb(max_bytes)}）'
                )
            elif code == 'unsupported_format':
                messages.append(
                    '图片格式不支持（unsupported_format：仅支持 JPG/JPEG/PNG）'
                )
            elif code == 'undecodable_image':
                messages.append(
                    '图片已损坏或无法解码'
                    '（undecodable_image：请确认图片文件完整未损坏）'
                )
            elif code == 'square_aspect_for_3_4_slot':
                messages.append(
                    '图片比例不是 3:4（square_aspect_for_3_4_slot / '
                    f'wrong_aspect_ratio：实测 {w}×{h}，宽高比 {ratio_text} '
                    f'属于 1:1，要求 3:4 即 {0.75 - tolerance:.2f}~'
                    f'{0.75 + tolerance:.2f}）'
                )
            elif code == 'wrong_aspect_ratio':
                expected = (
                    '1:1' if target_aspect is ImageAspect.SQUARE else '3:4'
                )
                ratio = 1 if target_aspect is ImageAspect.SQUARE else 0.75
                messages.append(
                    f'图片比例不是 {expected}（wrong_aspect_ratio：'
                    f'实测 {w}×{h}，宽高比 {ratio_text}，'
                    f'要求 {expected} 即 {ratio - tolerance:.2f}~'
                    f'{ratio + tolerance:.2f}）'
                )
            elif code == 'undersized_image':
                min_height = (
                    MIN_WIDTH if target_aspect is ImageAspect.SQUARE else MIN_HEIGHT
                )
                messages.append(
                    '图片尺寸不足（undersized_image：'
                    f'实测 {w}×{h}，要求宽高至少 {MIN_WIDTH}×{min_height}）'
                )
            elif code == 'blank_or_solid_image':
                kind = _classify_blank_or_solid(
                    data, solid_tolerance=solid_tolerance
                )
                if kind == 'blank':
                    messages.append(
                        '图片为空白图（blank_or_solid_image / blank_image：'
                        f'实测 {w}×{h} 为全透明或纯白空白画面）'
                    )
                else:
                    messages.append(
                        '图片为纯色图（blank_or_solid_image / '
                        f'solid_color_image：实测 {w}×{h} 为单一纯色无有效主体）'
                    )
            else:
                messages.append(f'图片校验未通过（{code}）')

        raise UploadValidationError(
            det.reasons,
            '；'.join(messages) or '图片未通过规格校验',
            width=det.width,
            height=det.height,
            size_bytes=size_val,
        )

    assert det.image_format is not None
    assert det.width is not None and det.height is not None
    assert det.aspect is not None
    return ValidatedUploadImage(
        data=data,
        image_format=det.image_format,
        width=det.width,
        height=det.height,
        size_bytes=det.size_bytes or len(data),
        aspect=det.aspect,
        risk='none',
    )


def _publish_atomic_no_overwrite(
    tmp_path: Path,
    target_dir: Path,
    base_name: str,
    *,
    contain_fn: Callable[[str], Path],
) -> Path:
    """Publish *tmp_path* into *target_dir* atomically without overwriting."""
    base_stem = Path(base_name).stem
    ext = Path(base_name).suffix.lstrip('.')
    for attempt in range(16):
        if attempt == 0 and not (target_dir / base_name).exists():
            candidate_name = base_name
        else:
            ts = datetime.now(UTC).strftime('%Y%m%d%H%M%S%f')
            extra = secrets.token_hex(2) if attempt > 1 else ''
            candidate_name = f'{base_stem}_{ts}{extra}.{ext}'
        dest = target_dir / candidate_name
        contained = contain_fn(str(dest))
        try:
            os.link(tmp_path, contained)
            tmp_path.unlink(missing_ok=True)
            return contained
        except FileExistsError:
            continue
        except OSError:
            if contained.exists():
                continue
            tmp_path.replace(contained)
            return contained
    raise OSError(f'Could not allocate unique upload filename for {base_name}')


def save_uploaded_slot_image(
    data: bytes,
    *,
    store: Store,
    item_id: str,
    slot_index: int,
    image_format: ReviewFormat,
    vibe_seller_dir: Path,
    contain_fn: Callable[[str], Path],
    target_aspect: ImageAspect = ImageAspect.PORTRAIT,
) -> SavedSlotUpload:
    """Write validated bytes atomically under ``main_3_4/<store_slug>/``."""
    clean_item = validate_item_id_segment(item_id)
    valid_slot = validate_slot_index(slot_index)
    slug = validate_store_slug(derive_store_slug(store.name, store.id))

    target_dir = vibe_seller_dir / 'main_3_4' / slug
    resolved_dir = target_dir.resolve()
    repo_resolved = _REPO_ROOT.resolve()
    if resolved_dir == repo_resolved or resolved_dir.is_relative_to(
        repo_resolved
    ):
        raise UploadValidationError(
            ('output_dir_inside_repo',),
            f'上传存储目录不允许落在代码仓库内（{resolved_dir}）',
            status_code=500,
        )

    ext = 'png' if image_format == ReviewFormat.PNG else 'jpg'
    base_name = candidate_filename(
        clean_item, valid_slot, ext=ext, target_aspect=target_aspect
    )
    target_dir.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{Path(base_name).stem}.',
        suffix='.tmp',
        dir=target_dir,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        saved_path = _publish_atomic_no_overwrite(
            tmp_path,
            target_dir,
            base_name,
            contain_fn=contain_fn,
        )
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return SavedSlotUpload(
        path=saved_path,
        filename=saved_path.name,
        store_slug=slug,
        size_bytes=len(data),
    )


def candidate_upload_metadata(
    candidate: Any,
    ai_review: dict[str, Any] | None,
) -> tuple[str | None, str | None, str | None, int]:
    """Read M34 optional candidate columns defensively for pre/post-M34 DBs."""
    gen_method = getattr(candidate, 'generation_method', None)
    gen_note = getattr(candidate, 'generation_note', None)
    risk = getattr(candidate, 'risk', None)
    retry_count = int(getattr(candidate, 'retry_count', 0) or 0)
    is_upload = (
        gen_method == UPLOAD_GENERATION_METHOD
        or getattr(candidate, 'prompt_version', '') == UPLOAD_PROMPT_VERSION
    )
    if is_upload:
        gen_method = gen_method or UPLOAD_GENERATION_METHOD
        gen_note = gen_note or UPLOAD_NOTE_PREFIX
        if risk is None:
            det = (
                ai_review.get('deterministic')
                if isinstance(ai_review, dict)
                else None
            )
            risk = (
                'none'
                if not isinstance(det, dict) or det.get('ok', True)
                else 'deterministic_failed'
            )
    return gen_method, gen_note, risk, retry_count


def resolve_candidate_out_extras(
    candidate: Any,
    ai_review: dict[str, Any] | None,
    *,
    dims: tuple[int | None, int | None, int | None] | None = None,
    slot_index: int | None = None,
    generation_note: str | None = None,
    risk: str | None = None,
) -> dict[str, Any]:
    """Assemble M39 upload & dimension fields for ``CandidateOut``."""
    gen_method, meta_note, meta_risk, retry_count = candidate_upload_metadata(
        candidate, ai_review
    )
    det = ai_review.get('deterministic') if isinstance(ai_review, dict) else {}
    w, h, sz = dims if dims is not None else (None, None, None)
    if isinstance(det, dict):
        w = w if w is not None else det.get('width')
        h = h if h is not None else det.get('height')
        sz = sz if sz is not None else det.get('size_bytes')
    return {
        'slot_index': (
            slot_index
            if slot_index is not None
            else effective_slot_index(candidate)
        ),
        'generation_method': gen_method,
        'generation_note': generation_note or meta_note,
        'risk': risk or meta_risk,
        'retry_count': retry_count,
        'target_aspect': candidate_target_aspect(candidate),
        'width': w if isinstance(w, int) else None,
        'height': h if isinstance(h, int) else None,
        'size_bytes': sz if isinstance(sz, int) else None,
    }


def build_candidate_out(
    store_id: str,
    candidate: Any,
    *,
    parse_list_fn: Callable[[str | None], list[Any]],
    parse_dict_fn: Callable[[str | None], dict[str, Any] | None],
    dims: tuple[int | None, int | None, int | None] | None = None,
    slot_index: int | None = None,
    generation_note: str | None = None,
    risk: str | None = None,
) -> Any:
    """Build ``CandidateOut`` preserving M34 columns and M39 upload/dims."""
    from app.main_3_4.schemas import CandidateOut  # noqa: PLC0415

    ai_review = parse_dict_fn(candidate.ai_review)
    extras = resolve_candidate_out_extras(
        candidate,
        ai_review,
        dims=dims,
        slot_index=slot_index,
        generation_note=generation_note,
        risk=risk,
    )
    return CandidateOut(
        candidate_id=candidate.candidate_id,
        item_id=candidate.item_id,
        task_id=candidate.task_id,
        image_path=candidate.image_path,
        prompt_version=candidate.prompt_version,
        model=candidate.model,
        reference_images=parse_list_fn(candidate.reference_images),
        ai_review=ai_review,
        human_review=parse_dict_fn(candidate.human_review),
        download_url=(
            f'/api/stores/{store_id}/main-3-4/candidates/'
            f'{candidate.candidate_id}/download'
        ),
        created_at=candidate.created_at,
        **extras,
    )


def probe_image_meta(
    path_str: str,
) -> tuple[int | None, int | None, int | None]:
    """Read ``(width, height, size_bytes)`` from image headers without full decode."""
    if not path_str or not path_str.strip():
        return (None, None, None)
    try:
        path = Path(path_str)
        if not path.is_file():
            return (None, None, None)
        size_bytes = path.stat().st_size
    except OSError:
        return (None, None, None)
    try:
        from PIL import Image  # noqa: PLC0415 — lazy: Pillow is optional

        with Image.open(path) as img:
            w, h = img.size
            if w > 0 and h > 0:
                return (int(w), int(h), int(size_bytes))
    except Exception:
        pass
    return (None, None, int(size_bytes))


def probe_candidates_meta(
    candidates: Sequence[Any],
    *,
    contain_fn: Callable[[str], Path],
) -> dict[str, tuple[int | None, int | None, int | None]]:
    """Batch-probe dimensions for local candidates inside authorized roots."""
    result: dict[str, tuple[int | None, int | None, int | None]] = {}
    for cand in candidates:
        cid = getattr(cand, 'candidate_id', None)
        raw_path = getattr(cand, 'image_path', None)
        if not cid or not raw_path:
            continue
        try:
            resolved = contain_fn(raw_path)
        except Exception:
            continue
        result[cid] = probe_image_meta(str(resolved))
    return result
