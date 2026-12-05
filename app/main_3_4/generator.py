"""Shared target dimensions, filename conventions, and atomic file helpers.

Target formats for Taobao/Tmall Qianniu ``all_sucai`` (2026-11 live spec):
- 3:4 portrait JPEG recommended at ``1440x1920`` (minimum acceptable
  ``750x1000``), max 5 slots, <= 20 MB, minimum upload source dimensions
  >= 200 px, main-image prefix ``1_<itemId>_<n>.jpg``.
- 1:1 square JPEG recommended at ``1440x1440`` (minimum acceptable
  ``750x750``).
"""

from __future__ import annotations

from enum import StrEnum
import os
from pathlib import Path
import re
import tempfile

from app.browser.wrapper import validate_store_slug
from app.config import DOWNLOADS_DIR
from app.main_3_4.qianniu_spec import (
    MAX_MAIN_3_4_SLOTS as _SPEC_MAX_SLOTS,
    MIN_ACCEPTABLE_1_1_SIZE,
    MIN_ACCEPTABLE_3_4_HEIGHT,
    MIN_ACCEPTABLE_3_4_WIDTH,
    MODAL_MIN_SIDE_PX,
    UPLOAD_PREFIX_MAIN as _SPEC_UPLOAD_PREFIX_MAIN,
    VERIFIED_MODAL_MAX_BYTES,
    VERIFIED_RECOMMENDED_1_1_SIZE,
    VERIFIED_RECOMMENDED_3_4_HEIGHT,
    VERIFIED_RECOMMENDED_3_4_WIDTH,
)

# 1440x1920 / 1440x1440 是 2026-11 真店页面实测推荐输出目标；
# 750x1000 是平台最低可接受规格，保留 MIN_TARGET_* 供兼容校验使用。
TARGET_WIDTH = VERIFIED_RECOMMENDED_3_4_WIDTH
TARGET_HEIGHT = VERIFIED_RECOMMENDED_3_4_HEIGHT
TARGET_1_1_SIZE = VERIFIED_RECOMMENDED_1_1_SIZE
TARGET_ASPECT_RATIO = TARGET_WIDTH / TARGET_HEIGHT
MIN_TARGET_WIDTH = MIN_ACCEPTABLE_3_4_WIDTH
MIN_TARGET_HEIGHT = MIN_ACCEPTABLE_3_4_HEIGHT
MIN_TARGET_1_1_SIZE = MIN_ACCEPTABLE_1_1_SIZE
MAX_MAIN_3_4_SLOTS = _SPEC_MAX_SLOTS
MAX_OUTPUT_BYTES = VERIFIED_MODAL_MAX_BYTES
MIN_SOURCE_SIDE_PX = MODAL_MIN_SIDE_PX
UPLOAD_PREFIX_MAIN = _SPEC_UPLOAD_PREFIX_MAIN

DEFAULT_JPEG_QUALITY = 95
FALLBACK_JPEG_QUALITY = 75

_REPO_ROOT = Path(__file__).resolve().parents[2]


class GenerationFailureReason(StrEnum):
    """Typed rejection reasons for main-image filename/path validation."""

    INSUFFICIENT_SOURCE_IMAGES = 'insufficient_source_images'
    REQUESTED_COUNT_EXCEEDS_MAX = 'requested_count_exceeds_max'
    INVALID_REQUEST = 'invalid_request'
    SOURCE_NOT_FOUND = 'source_not_found'
    SOURCE_UNDECODABLE = 'source_undecodable'
    SOURCE_TOO_SMALL = 'source_too_small'
    SOURCE_NOT_SQUARE = 'source_not_square'
    OUTPUT_DIMENSIONS_INVALID = 'output_dimensions_invalid'
    OUTPUT_TOO_LARGE = 'output_too_large'
    OUTPUT_DIR_INSIDE_REPO = 'output_dir_inside_repo'
    PILLOW_UNAVAILABLE = 'pillow_unavailable'


class GenerationError(ValueError):
    """Typed failure carrying a structured reason and measured context."""

    def __init__(
        self,
        reason: GenerationFailureReason,
        detail: str,
        *,
        source_path: Path | None = None,
        slot_index: int | None = None,
        width: int | None = None,
        height: int | None = None,
        size_bytes: int | None = None,
    ) -> None:
        self.reason = reason
        self.detail = detail
        self.source_path = source_path
        self.slot_index = slot_index
        self.width = width
        self.height = height
        self.size_bytes = size_bytes
        super().__init__(f'{reason.value}: {detail}')


_R = GenerationFailureReason


def _validate_item_id(item_id: str) -> str:
    if not isinstance(item_id, str):
        raise GenerationError(_R.INVALID_REQUEST, 'item_id must be str')
    stripped = item_id.strip()
    if not stripped or '..' in stripped or '/' in stripped or '\\' in stripped:
        raise GenerationError(
            _R.INVALID_REQUEST, f'Invalid item_id: {item_id!r}'
        )
    return stripped


def candidate_filename(
    item_id: str, slot_index: int = 1, ext: str = 'jpg'
) -> str:
    """Format filename with Qianniu's ``1_<itemId>_<n>.jpg`` convention."""
    clean_item = _validate_item_id(item_id)
    if not 1 <= slot_index <= MAX_MAIN_3_4_SLOTS:
        raise GenerationError(
            _R.INVALID_REQUEST,
            f'slot_index must be 1..{MAX_MAIN_3_4_SLOTS}; got {slot_index}',
            slot_index=slot_index,
        )
    safe_item = re.sub(r'[^A-Za-z0-9_-]', '_', clean_item) or 'item'
    clean_ext = ext.lstrip('.').lower() or 'jpg'
    return f'{UPLOAD_PREFIX_MAIN}{safe_item}_{slot_index}.{clean_ext}'


def _ensure_outside_repo(target_dir: Path) -> Path:
    resolved = target_dir.resolve()
    repo_resolved = _REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise GenerationError(
            _R.OUTPUT_DIR_INSIDE_REPO,
            f'Output dir must be outside repo ({resolved})',
        )
    return target_dir


def resolve_store_download_dir(
    store_slug: str,
    *,
    downloads_root: Path | None = None,
    create: bool = True,
) -> Path:
    """Return ``<downloads_root>/<slug>`` after validating slug and guard."""
    try:
        slug = validate_store_slug(store_slug)
    except ValueError as exc:
        raise GenerationError(_R.INVALID_REQUEST, str(exc)) from exc
    root = Path(downloads_root) if downloads_root is not None else DOWNLOADS_DIR
    target_dir = _ensure_outside_repo(root / slug)
    if create:
        target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def _write_bytes_atomic(target: Path, data: bytes) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f'.{target.stem}.', suffix='.tmp', dir=target.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        try:
            os.link(tmp_path, target)
        except OSError:
            version = tempfile.mkdtemp(prefix='candidate-', dir=target.parent)
            target = Path(version) / target.name
            tmp_path.replace(target)
        return target
    finally:
        tmp_path.unlink(missing_ok=True)
