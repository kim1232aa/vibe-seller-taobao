"""Safe path resolution, containment, and image/media validation."""

from __future__ import annotations

import io
import os
from pathlib import Path
import re

from app import config as app_config
from app.video_studio import VideoStudioError

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore[assignment]

_REPO_ROOT = Path(__file__).resolve().parents[2]

MAX_ASSET_BYTES = 20 * 1024 * 1024
ALLOWED_IMAGE_EXTS = frozenset({'.png', '.jpg', '.jpeg', '.webp'})
ALLOWED_MEDIA_EXTS = frozenset({
    '.mp4',
    '.mov',
    '.webm',
    '.mkv',
    '.mp3',
    '.wav',
    '.m4a',
})
_PROJECT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$')
_SENSITIVE_FILENAMES = frozenset({
    'vision.json',
    'jwt_secret',
    'vibe_seller.db',
    'secrets.json',
    'credentials.json',
})
_SENSITIVE_EXTS = frozenset({'.env', '.pem', '.key', '.p12', '.pfx'})
_AUTHORIZED_USER_SUBDIRS = (
    'stores',
    'tasks',
    'main_3_4',
    'material_center',
    'downloads',
    'video_studio',
)


def ensure_outside_repo(target_dir: Path) -> Path:
    """Reject any persistence or output path inside the source repository."""
    resolved = target_dir.resolve()
    repo_resolved = _REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise VideoStudioError(
            'OUTPUT_DIR_INSIDE_REPO',
            f'工作区数据目录必须位于仓库外（当前：{resolved}）',
            status_code=400,
        )
    return target_dir


def get_vibe_home_dir() -> Path:
    """Resolve user data root dynamically (honors VIBE_HOME or config patch)."""
    env_home = os.environ.get('VIBE_HOME', '').strip()
    if env_home:
        return Path(env_home)
    return Path(app_config.VIBE_SELLER_DIR)


def get_video_studio_root() -> Path:
    """Return ``<VIBE_SELLER_DIR>/video_studio`` outside the repository."""
    override = os.environ.get('VIDEO_STUDIO_DIR', '').strip()
    root = Path(override) if override else (get_vibe_home_dir() / 'video_studio')
    ensure_outside_repo(root)
    return root


def sanitize_project_id(project_id: str) -> str:
    cleaned = (project_id or '').strip()
    if not _PROJECT_ID_RE.fullmatch(cleaned) or '..' in cleaned:
        raise VideoStudioError(
            'INVALID_PROJECT_ID',
            '无效的视频项目 ID',
            status_code=400,
        )
    return cleaned


def sanitize_asset_id(asset_id: str) -> str:
    cleaned = (asset_id or '').strip()
    if not _PROJECT_ID_RE.fullmatch(cleaned) or '..' in cleaned:
        raise VideoStudioError(
            'INVALID_ASSET_ID',
            '无效的素材 ID',
            status_code=400,
        )
    return cleaned


def sanitize_draft_name(raw_name: str, fallback: str) -> str:
    raw = (raw_name or '').strip()
    if not raw:
        raw = fallback
    if (
        raw in {'.', '..'}
        or '/' in raw
        or '\\' in raw
        or '\x00' in raw
        or '..' in raw
        or raw.startswith('.')
        or Path(raw).is_absolute()
    ):
        raise VideoStudioError(
            'INVALID_DRAFT_NAME',
            '草稿名称必须为单个安全目录名，禁止路径分隔符、.. 或绝对路径',
            status_code=400,
        )
    cleaned = re.sub(r'[^A-Za-z0-9_\-\u4e00-\u9fff]+', '_', raw).strip('._')
    if not cleaned:
        raise VideoStudioError(
            'INVALID_DRAFT_NAME',
            '草稿名称为空或包含非法字符',
            status_code=400,
        )
    return cleaned[:64]


def allowed_local_roots() -> list[Path]:
    """Authorized directories from which local images/media can be imported."""
    roots: list[Path] = []
    vibe_home = get_vibe_home_dir()
    for sub in _AUTHORIZED_USER_SUBDIRS:
        candidate = vibe_home / sub
        if not candidate.is_symlink():
            roots.append(candidate)

    extra = os.environ.get('VIDEO_STUDIO_ALLOWED_DIRS', '')
    for entry in extra.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned:
            continue
        cand = Path(cleaned)
        if cand.is_symlink():
            continue
        try:
            ensure_outside_repo(cand)
        except VideoStudioError:
            continue
        roots.append(cand)
    return roots


def _has_forbidden_parts(parts: tuple[str, ...]) -> bool:
    for part in parts:
        if not part or part in ('.', '..') or part.startswith('.'):
            return True
        low = part.lower()
        if low in _SENSITIVE_FILENAMES:
            return True
    return False


def _has_symlink_component(root: Path, rel_parts: tuple[str, ...]) -> bool:
    cur = root
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def contain_safe_local_file(
    raw_path: str, *, allowed_exts: frozenset[str]
) -> Path:
    """Validate and resolve a safe local file inside authorized user dirs."""
    if not isinstance(raw_path, str):
        raise VideoStudioError('INVALID_PATH', '文件路径无效', status_code=400)
    probe = raw_path.strip()
    if (
        not probe
        or len(probe) > 512
        or '\n' in probe
        or '\r' in probe
        or '\x00' in probe
    ):
        raise VideoStudioError('INVALID_PATH', '文件路径格式非法', status_code=400)
    if len(probe) >= 2 and probe[0] == probe[-1] and probe[0] in ('"', "'"):
        probe = probe[1:-1].strip()
    input_path = Path(probe)
    if '..' in input_path.parts:
        raise VideoStudioError(
            'PATH_TRAVERSAL', '不允许路径穿越（..）', status_code=400
        )
    if input_path.is_symlink():
        raise VideoStudioError(
            'SYMLINK_FORBIDDEN', '不允许使用符号链接路径', status_code=400
        )

    roots = allowed_local_roots()
    if not roots:
        raise VideoStudioError(
            'NO_ALLOWED_ROOTS', '未找到授权的本地素材目录', status_code=400
        )

    target: Path | None = None
    if input_path.is_absolute():
        try:
            resolved = input_path.resolve(strict=True)
        except OSError as exc:
            raise VideoStudioError(
                'FILE_NOT_FOUND', f'本地文件不存在：{probe}', status_code=404
            ) from exc
        for root in roots:
            if not root.exists():
                continue
            res_root = root.resolve()
            if resolved.is_relative_to(res_root) and resolved != res_root:
                rel_parts = resolved.relative_to(res_root).parts
                if _has_forbidden_parts(rel_parts):
                    raise VideoStudioError(
                        'FORBIDDEN_PATH',
                        '禁止访问隐藏文件或敏感配置文件',
                        status_code=403,
                    )
                if input_path.is_relative_to(root) and _has_symlink_component(
                    root, input_path.relative_to(root).parts
                ):
                    raise VideoStudioError(
                        'SYMLINK_FORBIDDEN',
                        '路径中包含符号链接，已拒绝访问',
                        status_code=400,
                    )
                target = resolved
                break
        if target is None:
            raise VideoStudioError(
                'PATH_OUTSIDE_ALLOWED_ROOT',
                '只允许从用户工作区数据目录或 VIDEO_STUDIO_ALLOWED_DIRS 导入本地素材',
                status_code=403,
            )
    else:
        rel_clean = probe[2:] if probe.startswith('./') else probe
        rel_path = Path(rel_clean)
        if not rel_path.parts or _has_forbidden_parts(rel_path.parts):
            raise VideoStudioError(
                'FORBIDDEN_PATH',
                '禁止访问隐藏文件或非法相对路径',
                status_code=403,
            )
        for root in roots:
            candidate = root / rel_path
            if candidate.is_symlink():
                raise VideoStudioError(
                    'SYMLINK_FORBIDDEN',
                    '不允许使用符号链接路径',
                    status_code=400,
                )
            if _has_symlink_component(root, rel_path.parts):
                raise VideoStudioError(
                    'SYMLINK_FORBIDDEN',
                    '路径中包含符号链接，已拒绝访问',
                    status_code=400,
                )
            if candidate.is_file():
                res_root = root.resolve()
                resolved = candidate.resolve(strict=True)
                if not resolved.is_relative_to(res_root) or resolved == res_root:
                    continue
                if _has_forbidden_parts(resolved.relative_to(res_root).parts):
                    raise VideoStudioError(
                        'FORBIDDEN_PATH',
                        '禁止访问隐藏或敏感文件',
                        status_code=403,
                    )
                target = resolved
                break
        if target is None:
            raise VideoStudioError(
                'FILE_NOT_FOUND',
                f'在授权素材目录中未找到文件：{probe}',
                status_code=404,
            )

    if not target.is_file():
        raise VideoStudioError('FILE_NOT_FOUND', '目标不是普通文件', status_code=400)

    ext = target.suffix.lower()
    if ext in _SENSITIVE_EXTS or target.name.lower() in _SENSITIVE_FILENAMES:
        raise VideoStudioError(
            'FORBIDDEN_PATH', '禁止读取凭据或配置文件', status_code=403
        )
    if ext not in allowed_exts:
        raise VideoStudioError(
            'UNSUPPORTED_FILE_TYPE',
            f'不支持的文件扩展名 {ext or "(无)"}',
            status_code=400,
        )
    return target


def validate_safe_local_image_path(raw_path: str) -> Path:
    """Validate local image path and ensure bytes decode as an image."""
    path = contain_safe_local_file(raw_path, allowed_exts=ALLOWED_IMAGE_EXTS)
    raw = path.read_bytes()
    validate_and_decode_image_bytes(raw, filename=path.name)
    return path


def validate_safe_local_media_path(raw_path: str) -> Path:
    """Validate local video/audio file path for ffprobe inspection."""
    return contain_safe_local_file(raw_path, allowed_exts=ALLOWED_MEDIA_EXTS)


def validate_and_decode_image_bytes(
    raw: bytes, *, filename: str | None = None
) -> tuple[int, int, str]:
    """Validate uploaded/local image bytes; return ``(width, height, ext)``."""
    if not raw:
        raise VideoStudioError('EMPTY_IMAGE', '图片文件为空', status_code=400)
    if len(raw) > MAX_ASSET_BYTES:
        raise VideoStudioError(
            'IMAGE_TOO_LARGE',
            '图片大小超过 20MB 上限',
            status_code=413,
        )
    if Image is not None:
        try:
            with Image.open(io.BytesIO(raw)) as img:
                img.verify()
            with Image.open(io.BytesIO(raw)) as img2:
                width, height = img2.size
                fmt = (img2.format or '').upper()
        except Exception as exc:
            raise VideoStudioError(
                'INVALID_IMAGE_BYTES',
                f'无法解码图片文件{f" ({filename})" if filename else ""}',
                status_code=422,
            ) from exc
        ext_map = {'PNG': 'png', 'JPEG': 'jpg', 'JPG': 'jpg', 'WEBP': 'webp'}
        ext = ext_map.get(fmt)
        if not ext or width <= 0 or height <= 0:
            raise VideoStudioError(
                'UNSUPPORTED_IMAGE_FORMAT',
                '仅支持 PNG、JPG、WEBP 格式有效图片',
                status_code=422,
            )
        return width, height, ext

    # Fallback header sniff if Pillow is unavailable
    if raw[:8] == b'\x89PNG\r\n\x1a\n':
        return 0, 0, 'png'
    if raw[:3] == b'\xff\xd8\xff':
        return 0, 0, 'jpg'
    if raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
        return 0, 0, 'webp'
    raise VideoStudioError(
        'UNSUPPORTED_IMAGE_FORMAT',
        '无法识别的图片格式，仅支持 PNG/JPG/WEBP',
        status_code=422,
    )
