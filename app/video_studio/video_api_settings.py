"""Write-only video API credentials, matching the original settings center."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import shutil
import tempfile
from threading import RLock
from typing import Any

from cryptography.fernet import InvalidToken

from app.agent_mcp.redact import restore_masked
from app.agent_mcp.support import ToolError
from app.config import VIBE_SELLER_DIR
from app.utils.crypto import decrypt_password, encrypt_password
from app.video_studio import VideoStudioError
from app.video_studio.stage7_remote import (
    DEFAULT_BASE_URL,
    VALID_PROTOCOLS,
    RemoteVideoConfig,
    is_valid_model_id,
)
from app.vision import mask_key

CONFIG_PATH = Path(VIBE_SELLER_DIR) / 'video-api.json'
FIELDS = ('base_url', 'api_key', 'protocol', 'default_model')
_LOCK = RLock()
_MODELS_CACHE: dict[tuple[str, str], list[dict[str, Any]]] = {}


def _models_cache_path() -> Path:
    return CONFIG_PATH.with_name('video-api-models.json')


def clear_video_models_cache() -> None:
    with _LOCK:
        prefix = str(CONFIG_PATH)
        for key in [k for k in _MODELS_CACHE if k[0] == prefix]:
            _MODELS_CACHE.pop(key, None)
        _models_cache_path().unlink(missing_ok=True)


def cache_video_models(origin: str, models: list[dict[str, Any]]) -> None:
    clean_origin = (origin or '').strip()
    if not clean_origin:
        return
    clean_models = [dict(item) for item in models if isinstance(item, Mapping)]
    with _LOCK:
        _MODELS_CACHE[(str(CONFIG_PATH), clean_origin)] = clean_models
        cache_path = _models_cache_path()
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {'origin': clean_origin, 'models': clean_models},
            ensure_ascii=False,
            indent=2,
        )
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=cache_path.parent,
                prefix='.video-api-models-',
                suffix='.tmp',
                delete=False,
            ) as stream:
                tmp_path = Path(stream.name)
                stream.write(payload)
                stream.flush()
            os.replace(tmp_path, cache_path)
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink()


def get_cached_video_models(origin: str | None = None) -> list[dict[str, Any]]:
    target_origin = (origin or '').strip()
    if not target_origin:
        try:
            target_origin = resolve_config().validate()
        except VideoStudioError:
            return []
    with _LOCK:
        cached = _MODELS_CACHE.get((str(CONFIG_PATH), target_origin))
        if cached is not None:
            return [dict(item) for item in cached]
        cache_path = _models_cache_path()
        if not cache_path.is_file():
            return []
        try:
            raw = json.loads(cache_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, Mapping) or raw.get('origin') != target_origin:
            return []
        rows = raw.get('models')
        if not isinstance(rows, list):
            return []
        models = [dict(item) for item in rows if isinstance(item, Mapping)]
        _MODELS_CACHE[(str(CONFIG_PATH), target_origin)] = models
        return [dict(item) for item in models]


def get_cached_model_capability(
    model: str, origin: str | None = None
) -> dict[str, Any] | None:
    cleaned = (model or '').strip()
    if not cleaned:
        return None
    for entry in get_cached_video_models(origin):
        if entry.get('id') == cleaned:
            return entry
        aliases = entry.get('aliases') or []
        if isinstance(aliases, list) and cleaned in aliases:
            return entry
    return None


def _load() -> dict[str, str]:
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
        if raw.get('version') != 1:
            raise ValueError
        plain = json.loads(decrypt_password(raw['ciphertext']))
        if not isinstance(plain, dict) or set(plain) - set(FIELDS):
            raise ValueError
        if any(not isinstance(value, str) for value in plain.values()):
            raise ValueError
        return plain
    except FileNotFoundError:
        return {}
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        InvalidToken,
    ):
        raise ValueError('视频接口加密配置无法读取，请检查配置备份') from None


def _save(config: Mapping[str, str]) -> None:
    data = json.dumps(
        {
            'version': 1,
            'ciphertext': encrypt_password(
                json.dumps(config, ensure_ascii=False)
            ),
        },
        ensure_ascii=False,
        indent=2,
    )
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    if CONFIG_PATH.exists():
        stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
        shutil.copy2(
            CONFIG_PATH,
            CONFIG_PATH.with_name(f'{CONFIG_PATH.name}.{stamp}.bak'),
        )
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=CONFIG_PATH.parent,
            prefix='.video-api-',
            suffix='.tmp',
            delete=False,
        ) as stream:
            tmp_path = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            tmp_path.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp_path, CONFIG_PATH)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


def stored_fields() -> dict[str, str]:
    with _LOCK:
        return dict(_load())


def resolve_config() -> RemoteVideoConfig:
    """Settings center first, environment as an explicit override."""
    stored = stored_fields()
    env_base = os.environ.get('VIDEO_API_BASE_URL', '').strip()
    env_key = os.environ.get('VIDEO_API_KEY', '').strip()
    env_proto = os.environ.get('VIDEO_API_PROTOCOL', '').strip().lower()
    stored_proto = stored.get('protocol', '').strip().lower()
    protocol = env_proto or stored_proto or 'auto'
    if protocol not in VALID_PROTOCOLS:
        protocol = 'auto'
    return RemoteVideoConfig(
        base_url=env_base or stored.get('base_url', '') or DEFAULT_BASE_URL,
        api_key=env_key or stored.get('api_key', ''),
        protocol=protocol,
    )


def save_settings(patch: dict) -> dict:
    if set(patch) - set(FIELDS) - {'clear_fields'}:
        raise ValueError('视频接口配置包含未知字段')
    clears = patch.get('clear_fields', [])
    if (
        not isinstance(clears, list)
        or any(not isinstance(key, str) or key not in FIELDS for key in clears)
        or set(clears) & set(patch)
    ):
        raise ValueError('clear_fields 必须仅包含要清空的字段')
    incoming = {key: value for key, value in patch.items() if key in FIELDS}
    for key, value in incoming.items():
        if (
            not isinstance(value, str)
            or len(value) > 8192
            or any(ord(char) < 32 for char in value)
        ):
            raise ValueError(f'{key} 必须为单行文本，长度不超过 8192')
        incoming[key] = value.strip()
    if 'protocol' in incoming:
        proto = incoming['protocol'].lower()
        if not proto:
            incoming['protocol'] = 'auto'
        elif proto not in VALID_PROTOCOLS:
            raise ValueError('protocol 必须为 auto、seedance 或 openai_videos')
        else:
            incoming['protocol'] = proto
    if 'default_model' in incoming and incoming['default_model']:
        if not is_valid_model_id(incoming['default_model']):
            raise ValueError(
                'default_model 格式无效（仅允许字母、数字及 . _ : -，长度 1–80）'
            )
    with _LOCK:
        current = _load()
        prev_base = current.get('base_url', '').strip()
        try:
            incoming = restore_masked(
                incoming, current, env_scope=True, empty_stays=True
            )
        except ToolError:
            raise ValueError('凭证尚未保存，不能用掩码替代真实值') from None
        base = incoming.get('base_url', current.get('base_url', '')).strip()
        if base:
            try:
                RemoteVideoConfig(
                    base_url=base, api_key='validation-key'
                ).validate()
            except VideoStudioError as exc:
                raise ValueError(exc.message) from None
        current.update(incoming)
        for key in clears:
            current.pop(key, None)
        if not current.get('default_model'):
            current.pop('default_model', None)
        if (
            'base_url' in incoming and incoming['base_url'] != prev_base
        ) or 'base_url' in clears:
            clear_video_models_cache()
        _save(current)
        return public_settings(current)


def public_settings(row: dict | None = None) -> dict:
    row = stored_fields() if row is None else row
    env_base = os.environ.get('VIDEO_API_BASE_URL', '').strip()
    env_key = os.environ.get('VIDEO_API_KEY', '').strip()
    env_proto = os.environ.get('VIDEO_API_PROTOCOL', '').strip().lower()
    base = env_base or row.get('base_url', '')
    key = env_key or row.get('api_key', '')
    stored_proto = row.get('protocol', '').strip().lower()
    protocol = env_proto or stored_proto or 'auto'
    if protocol not in VALID_PROTOCOLS:
        protocol = 'auto'
    default_model = row.get('default_model', '').strip()
    return {
        'configured': bool(base and key),
        'base_url': base,
        'base_url_set': bool(base),
        'api_key_set': bool(key),
        'api_key_masked': mask_key(key),
        'env_override': bool(env_base or env_key),
        'default_base_url': DEFAULT_BASE_URL,
        'protocol': protocol,
        'default_model': default_model,
    }
