"""Local encrypted backups for managed profiles; no plaintext fallback."""

import asyncio
import base64
import binascii
from collections.abc import Iterable
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from playwright.async_api import Error as PlaywrightError

from app.browser.taobao_auth import (
    CdpSend,
    Cookie,
    PlatformSpec,
    domain_matches,
    platform_of,
)

_MAGIC = b'VIBE-AES256-GCM\x01'
_KEY_FILE = '.vibe-cookie-vault.key'
_LEGACY_COOKIE_FILE = '.vibe-session-cookies.v1'
_SAFE_PLATFORM_ID = re.compile(r'^[a-z0-9][a-z0-9_-]*$')
_KEY_ENV = 'VIBE_COOKIE_VAULT_KEY'
_KEYCHAIN_MISSING = (-25300) % 256  # errSecItemNotFound is an 8-bit exit code.
_KEYCHAIN_ACCOUNT = 'vibe-seller'
_BYTE_POINTER = ctypes.c_void_p


class VaultUnavailableError(RuntimeError):
    """A vault cannot be safely used; callers may continue without it."""


class _DataBlob(ctypes.Structure):
    _fields_ = [('cbData', ctypes.c_uint32), ('pbData', _BYTE_POINTER)]


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    try:
        crypt32 = ctypes.WinDLL('crypt32.dll', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32.dll', use_last_error=True)
        if protect:
            call = crypt32.CryptProtectData
            description = ctypes.c_wchar_p
        else:
            call = crypt32.CryptUnprotectData
            description = ctypes.POINTER(ctypes.c_wchar_p)
        call.argtypes = [
            ctypes.POINTER(_DataBlob),
            description,
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(_DataBlob),
        ]
        call.restype = ctypes.c_int
        free = kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        buf = ctypes.create_string_buffer(data)
        source, result = (
            _DataBlob(len(data), ctypes.addressof(buf)),
            _DataBlob(),
        )
        try:
            # UI forbidden; keep the protection scoped to the current user.
            if not call(
                ctypes.byref(source),
                None,
                None,
                None,
                None,
                1,
                ctypes.byref(result),
            ):
                raise VaultUnavailableError('DPAPI could not access vault key')
            if not result.pbData or not result.cbData:
                raise VaultUnavailableError('DPAPI returned an empty vault key')
            return ctypes.string_at(result.pbData, result.cbData)
        finally:
            ctypes.memset(ctypes.addressof(buf), 0, len(buf))
            if result.pbData:
                if not protect:
                    ctypes.memset(result.pbData, 0, result.cbData)
                free(result.pbData)
    except (AttributeError, OSError):
        raise VaultUnavailableError('DPAPI is unavailable') from None


def _atomic_write(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb',
            dir=path.parent,
            prefix='.vibe-vault-',
            delete=False,
        ) as stream:
            tmp = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            # Install atomically without replacing another process's key.
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _direct_file(directory: Path, name: str) -> Path:
    path = directory / name
    if path.is_symlink() or path.resolve() != path:
        raise VaultUnavailableError('Vault file must not be redirected')
    return path


def _windows_key(root: Path, *, create: bool) -> bytes:
    path = _direct_file(root, _KEY_FILE)
    try:
        blob = path.read_bytes()
    except FileNotFoundError:
        if not create:
            raise VaultUnavailableError('DPAPI vault key is missing') from None
        key = os.urandom(32)
        try:
            _atomic_write(path, _dpapi(key, protect=True), exclusive=True)
        except FileExistsError:
            blob = _direct_file(root, _KEY_FILE).read_bytes()
        else:
            return key
    return _dpapi(blob, protect=False)


def _security(
    *args: str, input: bytes | None = None
) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ['/usr/bin/security', *args],
            input=input,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise VaultUnavailableError('Keychain is unavailable') from None


def _keychain_key(root: Path, *, create: bool) -> bytes:
    service = (
        'vibe-seller-browser-vault-'
        + hashlib.sha256(os.fsencode(root)).hexdigest()
    )
    find = (
        'find-generic-password',
        '-a',
        _KEYCHAIN_ACCOUNT,
        '-s',
        service,
        '-w',
    )
    found = _security(*find)
    if found.returncode == _KEYCHAIN_MISSING and create:
        # Send the generated key through stdin, not the process command line.
        password = base64.b64encode(os.urandom(32))
        command = (
            f'add-generic-password -a {_KEYCHAIN_ACCOUNT} -s {service} -w '
        )
        _security('-i', input=command.encode('ascii') + password + b'\n')
        # Do not use -U. Re-read to verify the add or use the concurrent winner.
        found = _security(*find)
    if found.returncode != 0:
        raise VaultUnavailableError('Keychain could not access vault key')
    try:
        return base64.b64decode(found.stdout.strip(), validate=True)
    except binascii.Error:
        raise VaultUnavailableError('Keychain vault key is invalid') from None


def _master_key(root: Path, platform: str, *, create: bool) -> bytes:
    if platform == 'win32':
        key = _windows_key(root, create=create)
    elif platform == 'darwin':
        key = _keychain_key(root, create=create)
    else:
        raw = os.environ.get(_KEY_ENV, '').strip()
        try:
            if re.fullmatch('[0-9a-fA-F]{64}', raw):
                key = bytes.fromhex(raw)
            else:
                key = base64.b64decode(raw, validate=True)
        except (ValueError, binascii.Error):
            key = b''
        if len(key) != 32:
            raise VaultUnavailableError(
                f'Configure {_KEY_ENV} with a 32-byte key'
            )
    if len(key) != 32:
        raise VaultUnavailableError('Vault master key is not 32 bytes')
    return key


def _store(path: Path, value, key: bytes, scope: bytes) -> None:
    nonce = os.urandom(12)
    try:
        data = json.dumps(value, allow_nan=False).encode('utf-8')
        payload = AESGCM(key).encrypt(nonce, data, _MAGIC + scope)
        _atomic_write(path, _MAGIC + nonce + payload)
    except (OSError, ValueError, TypeError):
        raise VaultUnavailableError('Could not save encrypted vault') from None


def _load(raw: bytes, key: bytes, scope: bytes):
    body = raw.removeprefix(_MAGIC)
    if len(body) == len(raw) or len(body) < 12 + 16:
        raise VaultUnavailableError('Unrecognized encrypted vault format')
    try:
        clear = AESGCM(key).decrypt(body[:12], body[12:], _MAGIC + scope)
        return json.loads(clear)
    except (InvalidTag, ValueError):
        raise VaultUnavailableError('Could not decrypt vault') from None


def _aad(*parts: str) -> bytes:
    return json.dumps(parts, separators=(',', ':')).encode('ascii')


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise VaultUnavailableError('Could not read encrypted vault') from None


def _cookie_id(cookie: Cookie) -> tuple[str, str] | None:
    name, domain = cookie.get('name'), cookie.get('domain')
    if isinstance(name, str) and isinstance(domain, str) and domain:
        return name, domain.lower()
    return None


# GetCookies returns read-only fields such as size and session, which are
# not accepted by SetCookies. Preserve only CookieParam fields and no values
# that would reinterpret a partitioned cookie as an unpartitioned cookie.
_STRING_FIELDS = ('path', 'sameSite', 'priority', 'sourceScheme')


def _filtered(cookies: Iterable[Cookie], spec: PlatformSpec) -> list[dict]:
    kept = []
    for cookie in cookies:
        identity = _cookie_id(cookie)
        value = cookie.get('value')
        if (
            identity is None
            or not isinstance(value, str)
            or not domain_matches(identity[1], spec.cookie_domains)
            or cookie.get('partitionKeyOpaque')
        ):
            continue
        valid = {
            'name': identity[0],
            'domain': cookie['domain'],
            'value': value,
        }
        for field in _STRING_FIELDS:
            v = cookie.get(field)
            if isinstance(v, str):
                valid[field] = v
        for field in ('secure', 'httpOnly', 'sameParty'):
            v = cookie.get(field)
            if isinstance(v, bool):
                valid[field] = v
        expires = cookie.get('expires')
        if type(expires) in (int, float) and math.isfinite(expires):
            valid['expires'] = expires
        port = cookie.get('sourcePort')
        if type(port) is int and -1 <= port <= 65535:
            valid['sourcePort'] = port
        if (partition := cookie.get('partitionKey')) is not None:
            if isinstance(partition, str) and partition.strip():
                # Chrome returns ``partitionKey`` for a cookie partitioned by a
                # top-level site as the bare origin string (e.g.
                # ``https://taobao.com``). Taobao's ``_m_h5_tk`` mtop token is
                # exactly such a cookie; dropping it silently removed the only
                # signing token the HTTP writeback channel needs.
                valid['partitionKey'] = {
                    'topLevelSite': partition,
                    'hasCrossSiteAncestor': bool(
                        cookie.get('_crHasCrossSiteAncestor')
                    ),
                }
            elif not (
                isinstance(partition, dict)
                and isinstance(partition.get('topLevelSite'), str)
                and isinstance(partition.get('hasCrossSiteAncestor'), bool)
            ):
                continue
            else:
                valid['partitionKey'] = {
                    'topLevelSite': partition['topLevelSite'],
                    'hasCrossSiteAncestor': partition['hasCrossSiteAncestor'],
                }
        kept.append(valid)
    return kept


def _cookie_file(spec: PlatformSpec) -> str:
    if not isinstance(spec.id, str) or not spec.id.strip():
        raise ValueError('A nonempty platform ID is required')
    if _SAFE_PLATFORM_ID.fullmatch(spec.id):
        return f'.vibe-session-cookies-{spec.id}.v1'
    digest = hashlib.sha256(spec.id.encode('utf-8')).hexdigest()[:16]
    return f'.vibe-session-cookies-h-{digest}.v1'


class CookieVault:
    """Encrypted cookie jar confined to a child of the managed profile root."""

    def __init__(self, profile_root: Path, *, platform: str | None = None):
        self._root = Path(profile_root)
        self._platform = sys.platform if platform is None else platform

    def _entry(
        self, profile_dir: Path, spec: PlatformSpec
    ) -> tuple[Path, Path, bytes]:
        cookie_file = _cookie_file(spec)
        try:
            root = self._root.resolve()
            profile = Path(profile_dir).resolve()
            relative = profile.relative_to(root)
            if relative.parts:
                name = relative.as_posix()
                if self._platform == 'win32':
                    name = name.casefold()
                return (
                    root,
                    _direct_file(profile, cookie_file),
                    _aad(
                        'cookies',
                        name,
                        spec.id,
                        spec.account_type,
                    ),
                )
        except (ValueError, OSError, RuntimeError) as error:
            if isinstance(error, VaultUnavailableError):
                raise
        raise VaultUnavailableError(
            'Cookie profile is outside the managed profile root'
        )

    def _save(
        self, profile_dir: Path, spec: PlatformSpec, cookies: Iterable[Cookie]
    ) -> int:
        root, path, scope = self._entry(profile_dir, spec)
        kept = _filtered(cookies, spec)
        if kept:
            try:
                key = _master_key(
                    root, self._platform, create=not path.exists()
                )
            except OSError:
                raise VaultUnavailableError(
                    'Could not access vault key'
                ) from None
            _store(path, kept, key, scope)
        return len(kept)

    async def save(
        self, profile_dir: Path, spec: PlatformSpec, cookies: Iterable[Cookie]
    ) -> int:
        """Save in a worker thread; an empty snapshot doesn't replace a backup."""
        return await asyncio.to_thread(self._save, profile_dir, spec, cookies)

    def _load(self, profile_dir: Path, spec: PlatformSpec) -> list[dict]:
        root, path, scope = self._entry(profile_dir, spec)
        raw = _read(path)
        if raw is None:
            legacy = _direct_file(path.parent, _LEGACY_COOKIE_FILE)
            raw = _read(legacy)
            if raw is None:
                return []
        try:
            key = _master_key(root, self._platform, create=False)
        except OSError:
            raise VaultUnavailableError('Could not access vault key') from None
        data = _load(raw, key, scope)
        if not isinstance(data, list) or not all(
            isinstance(c, dict) for c in data
        ):
            raise VaultUnavailableError('Invalid encrypted cookie jar')
        return _filtered(data, spec)

    async def load(self, profile_dir: Path, spec: PlatformSpec) -> list[dict]:
        return await asyncio.to_thread(self._load, profile_dir, spec)


class CredentialVault:
    """Per-account secrets using the same protected key as the cookie vault."""

    def __init__(self, data_root: Path, *, platform: str | None = None):
        self._root = Path(data_root)
        self._platform = sys.platform if platform is None else platform

    def _entry(self, account_id: str) -> tuple[Path, Path, bytes]:
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError('A nonempty account ID is required')
        scope = _aad('password', account_id)
        file_id = hashlib.sha256(scope).hexdigest()
        root = self._root.resolve()
        return root, _direct_file(root, f'.vibe-password-{file_id}.v1'), scope

    def _set(self, account_id: str, password: str) -> None:
        if not isinstance(password, str) or not password:
            raise ValueError('A nonempty password is required')
        try:
            root, path, scope = self._entry(account_id)
            key = _master_key(root, self._platform, create=not path.exists())
        except OSError:
            raise VaultUnavailableError('Could not access vault key') from None
        _store(path, password, key, scope)

    async def set_password(self, account_id: str, password: str) -> None:
        await asyncio.to_thread(self._set, account_id, password)

    def _get(self, account_id: str) -> str | None:
        try:
            root, path, scope = self._entry(account_id)
            raw = _read(path)
            if raw is None:
                return None
            key = _master_key(root, self._platform, create=False)
        except OSError:
            raise VaultUnavailableError('Could not access vault key') from None
        password = _load(raw, key, scope)
        if not isinstance(password, str) or not password:
            raise VaultUnavailableError('Invalid encrypted credential')
        return password

    async def get_password(self, account_id: str) -> str | None:
        return await asyncio.to_thread(self._get, account_id)

    def _delete(self, account_id: str) -> bool:
        try:
            _, path, _ = self._entry(account_id)
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError:
            raise VaultUnavailableError(
                'Could not delete vault entry'
            ) from None
        return True

    async def delete_password(self, account_id: str) -> bool:
        return await asyncio.to_thread(self._delete, account_id)

    async def has_password(self, account_id: str) -> bool:
        return await self.get_password(account_id) is not None


async def read_session_cookies(send: CdpSend) -> list[dict]:
    """Read the managed browser's cookie jar via its trusted CDP session."""
    try:
        async with asyncio.timeout(5):
            result = await send('Storage.getCookies', {})
        cookies = result['cookies']
        if isinstance(cookies, list) and all(
            isinstance(c, dict)
            and _cookie_id(c) is not None
            and isinstance(c.get('value'), str)
            for c in cookies
        ):
            return cookies
    except (KeyError, TypeError, OSError, PlaywrightError):
        pass
    raise VaultUnavailableError('Could not read browser cookies') from None


async def restore_session_cookies(
    send: CdpSend,
    cookies: Iterable[Cookie],
    spec: PlatformSpec,
) -> int:
    """Gap-fill by name/domain before navigation, on the owning CDP session.

    A failed live read is not an empty jar. The caller must serialize restore
    with navigation/cookie writes in this profile; CDP has no compare-and-set.
    """
    pending = await asyncio.to_thread(_filtered, cookies, spec)
    if not pending:
        return 0
    have = {_cookie_id(c) for c in await read_session_cookies(send)}
    missing = []
    now = time.time()
    for cookie in pending:
        identity = _cookie_id(cookie)
        if identity in have:
            continue
        if (expiry := cookie.get('expires', -1)) <= 0:
            cookie.pop('expires', None)
        elif expiry <= now:
            continue
        missing.append(cookie)
        # Once accessible paths/partitions are missing, preserve every saved
        # variant for that name/domain, but do not replace any live variant.
    if not missing:
        return 0
    try:
        async with asyncio.timeout(5):
            result = await send('Storage.setCookies', {'cookies': missing})
        if not isinstance(result, dict) or 'error' in result:
            raise VaultUnavailableError('Could not restore browser cookies')
    except (OSError, PlaywrightError):
        raise VaultUnavailableError(
            'Could not restore browser cookies'
        ) from None
    return len(missing)


def store_taobao_platforms(raw_platforms: str | None) -> list[str]:
    """Filter a serialized ``Store.platforms`` field to managed sellers."""
    try:
        parsed = json.loads(raw_platforms) if raw_platforms else []
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [
        p for p in parsed if isinstance(p, str) and platform_of(p) is not None
    ]
