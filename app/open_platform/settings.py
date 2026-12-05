"""Encrypted, write-only credentials for one application per platform."""

from collections.abc import Mapping
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import shutil
import tempfile
from threading import RLock
from typing import Literal

from cryptography.fernet import InvalidToken

from app.agent_mcp.redact import restore_masked
from app.agent_mcp.support import ToolError
from app.config import VIBE_SELLER_DIR
from app.open_platform.base import Credentials
from app.open_platform.read_methods import TOP_NOTICE, method_catalog
from app.utils.crypto import decrypt_password, encrypt_password
from app.vision import mask_key

Platform = Literal['taobao', 'pdd', 'douyin']
CONFIG_PATH = Path(VIBE_SELLER_DIR) / 'open-platform.json'
FIELDS = {
    'taobao': ('app_key', 'app_secret', 'session_key'),
    'pdd': ('app_key', 'app_secret', 'access_token'),
    'douyin': ('app_key', 'app_secret', 'access_token'),
}
_LOCK = RLock()


def _load() -> dict[str, dict[str, str]]:
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
        if raw.get('version') != 1:
            raise ValueError
        plain = json.loads(decrypt_password(raw['ciphertext']))
        if not isinstance(plain, dict):
            raise ValueError
        for platform, row in plain.items():
            if platform not in FIELDS or not isinstance(row, dict):
                raise ValueError
            if set(row) - set(FIELDS[platform]):
                raise ValueError
            if any(not isinstance(value, str) for value in row.values()):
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
        raise ValueError('开放平台加密配置无法读取，请检查配置备份') from None


def _save(config: Mapping) -> None:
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
            prefix='.open-platform-',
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


def stored_fields(platform: Platform) -> dict[str, str]:
    with _LOCK:
        return dict(_load().get(platform, {}))


def save_credentials(platform: Platform, patch: dict) -> dict:
    allowed = set(FIELDS[platform])
    if set(patch) - allowed - {'clear_fields'}:
        raise ValueError('开放平台配置包含未知字段')
    clears = patch.get('clear_fields', [])
    if (
        not isinstance(clears, list)
        or any(not isinstance(key, str) or key not in allowed for key in clears)
        or set(clears) & set(patch)
    ):
        raise ValueError('clear_fields 必须仅包含要清空的凭证字段')
    incoming = {key: value for key, value in patch.items() if key in allowed}
    for key, value in incoming.items():
        if (
            not isinstance(value, str)
            or len(value) > 8192
            or any(ord(char) < 32 for char in value)
        ):
            raise ValueError(f'{key} 必须为单行文本，长度不超过 8192')
        incoming[key] = value.strip()
    with _LOCK:
        config = _load()
        current = dict(config.get(platform, {}))
        try:
            incoming = restore_masked(
                incoming, current, env_scope=True, empty_stays=True
            )
        except ToolError:
            raise ValueError('凭证尚未保存，不能用掩码替代真实值') from None
        current.update(incoming)
        for key in clears:
            current.pop(key, None)
        config[platform] = current
        _save(config)
        return public_platform(platform, current)


def get_credentials(platform: Platform) -> Credentials:
    row = stored_fields(platform)
    if not all(row.get(key) for key in FIELDS[platform]):
        raise ValueError('请先保存完整的应用凭证和店铺授权')
    return Credentials(
        app_key=row['app_key'],
        app_secret=row['app_secret'],
        session=row.get('session_key'),
        access_token=row.get('access_token'),
    )


def public_platform(platform: Platform, row: dict | None = None) -> dict:
    row = stored_fields(platform) if row is None else row
    return {
        'platform': platform,
        'configured': all(bool(row.get(key)) for key in FIELDS[platform]),
        'fields': {
            key: {'set': bool(row.get(key)), 'masked': mask_key(row.get(key))}
            for key in FIELDS[platform]
        },
        'methods': method_catalog(platform),
        'notice': TOP_NOTICE
        if platform == 'taobao'
        else ('需在对应开放平台创建应用并取得店铺授权；当前授权未实店验证。'),
    }


def public_config() -> dict:
    with _LOCK:
        config = _load()
        return {
            'platforms': [
                public_platform(platform, config.get(platform, {}))
                for platform in FIELDS
            ]
        }
