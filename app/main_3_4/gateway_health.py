"""Gateway key health scoring and 24h upload-quota cooldown (from tiktok-workbench).

Pure Python port of ``internal/llm/health.go`` and ``cooldown.go``: no secrets
are stored, only canonical identities (e.g. a masked key fingerprint).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
import hashlib
import os
from pathlib import Path
import re
import threading
from typing import Any

from app.config import VIBE_SELLER_DIR as _INITIAL_VIBE_SELLER_DIR
from app.utils.json_file import read_json_object, update_json_file

DEFAULT_COOLDOWN = timedelta(hours=24)
INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1
_INITIAL_VIBE_HOME_ENV = os.environ.get('VIBE_HOME', '').strip()
COOLDOWN_PATH: Path | None = None

_UPLOAD_QUOTA_RE = re.compile(
    r'(?:文件上传上限|file upload limit|file_upload_throttled|throttled|'
    r'latin-1[\s\S]*codec|ordinal not in range\(256\)|/backend-api/files)',
    re.IGNORECASE,
)
_IDENTITY_RE = re.compile(r'^key:[0-9a-f]{12,64}$')
_STATUS_CODE_RE = re.compile(r'\b(?:HTTP|status)\s+(\d{3})\b', re.IGNORECASE)


def clamp_int64(value: int) -> int:
    """Clamp *value* to signed 64-bit integer range [INT64_MIN, INT64_MAX]."""
    if value < INT64_MIN:
        return INT64_MIN
    if value > INT64_MAX:
        return INT64_MAX
    return value


def is_key_identity(value: object) -> bool:
    """True when *value* is an irreversible short key fingerprint."""
    if not isinstance(value, str):
        return False
    return bool(_IDENTITY_RE.fullmatch(value.strip().lower()))


def key_identity(api_key: str | None) -> str:
    """Return an irreversible short fingerprint for *api_key* ('' if blank)."""
    cleaned = (api_key or '').strip()
    if not cleaned:
        return ''
    digest = hashlib.sha256(cleaned.encode('utf-8')).hexdigest()[:16]
    return f'key:{digest}'


def normalize_health_identity(value: str | None) -> str:
    """Normalize an identity string, hashing raw keys to short fingerprints."""
    cleaned = (value or '').strip()
    if not cleaned:
        return ''
    lowered = cleaned.lower()
    if _IDENTITY_RE.fullmatch(lowered):
        return lowered
    return key_identity(cleaned)


@dataclass(frozen=True)
class UpstreamError:
    """Data-only upstream error summary; never includes credentials."""

    status_code: int = 0
    code: str = ''
    type: str = ''
    message: str = ''
    request_id: str = ''

    def __str__(self) -> str:
        if self.code:
            return f'upstream error (status={self.status_code}, code={self.code})'
        return f'upstream error (status={self.status_code})'


def is_upload_quota(err: UpstreamError) -> bool:
    text = f'{err.code} {err.type} {err.message}'
    return bool(_UPLOAD_QUOTA_RE.search(text))


@dataclass(frozen=True)
class Health:
    """Non-secret health inputs for one gateway key/account."""

    identity: str = ''
    health_score: int | None = None
    upload_throttled: bool = False
    status: str = ''
    upload_count_today: int = 0
    access_token_status: str = ''
    has_access_token: bool = False
    last_remote_check_result: str = ''
    status_category: str = ''
    quota_remaining: int | None = None
    quota: int = 0
    success_count: int | None = None
    success: int = 0
    failure_count: int | None = None
    fail: int = 0
    image_inflight: int = 0


def score_account(h: Health) -> int:
    """Integer health score in [INT64_MIN, INT64_MAX]; higher is better.

    Mirrors the Go formula with saturating signed 64-bit integer clamping.
    """
    if h.health_score is not None:
        return clamp_int64(h.health_score)

    status_trimmed = h.status.strip()
    if h.upload_throttled or status_trimmed == '限流':
        return -20000

    score = 0
    upload_count = clamp_int64(h.upload_count_today)
    if upload_count <= 0:
        score += 3000
    elif upload_count <= 3:
        score += 2000 - upload_count * 200
    elif upload_count < 10:
        score += 1000 - upload_count * 100

    token_status = h.access_token_status.strip().lower()
    if token_status == 'valid' or (h.has_access_token and token_status == ''):
        score += 1000
    elif token_status == 'expiring':
        score += 300

    remote_check = h.last_remote_check_result.strip().lower()
    if remote_check == 'ok':
        score += 500
    elif remote_check == 'error':
        score -= 500

    category = h.status_category.strip().lower()
    if category == 'normal' or status_trimmed == '正常':
        score += 500
    elif category:
        score -= 300

    quota = h.quota if h.quota_remaining is None else h.quota_remaining
    quota = max(0, min(quota, 50))
    score += quota * 20

    success = clamp_int64(h.success if h.success_count is None else h.success_count)
    success = max(0, success)
    failure = clamp_int64(h.fail if h.failure_count is None else h.failure_count)
    failure = max(0, failure)

    if success > 0 or failure > 0:
        total = success + failure
        # round-half-up of success * 400 / total
        q, rem = divmod(success * 400, total)
        if rem >= total - rem:
            q += 1
        score += q
        if failure > 20 and failure > success * 2:
            score -= 600

    inflight = max(0, clamp_int64(h.image_inflight))
    score -= inflight * 150
    return clamp_int64(score)


def sort_by_health(items: list[Health]) -> list[Health]:
    """Return a new list sorted by score desc, identity asc, then index."""
    return [
        item
        for _, item in sorted(
            enumerate(items),
            key=lambda pair: (
                -score_account(pair[1]),
                pair[1].identity.strip().lower(),
                pair[0],
            ),
        )
    ]


@dataclass
class Cooldown:
    """Thread-safe in-memory 24h cooldown keyed by canonical identity."""

    duration: timedelta = DEFAULT_COOLDOWN
    clock: object = None
    _entries: dict[str, datetime] = field(default_factory=dict, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def _now(self) -> datetime:
        if callable(self.clock):
            return self.clock()
        return datetime.now(UTC)

    @staticmethod
    def _norm(identity: str) -> str:
        return (identity or '').strip().lower()

    def note(self, identity: str, upstream: UpstreamError) -> bool:
        """Record a cooldown if ``upstream`` is an upload-quota error."""
        if not is_upload_quota(upstream):
            return False
        norm = self._norm(identity)
        if not norm:
            return False
        now = self._now()
        duration = self.duration if self.duration > timedelta(0) else DEFAULT_COOLDOWN
        with self._lock:
            self._entries[norm] = now + duration
        return True

    def blocked(self, identity: str) -> bool:
        norm = self._norm(identity)
        if not norm:
            return False
        now = self._now()
        with self._lock:
            exp = self._entries.get(norm)
            if exp is None:
                return False
            if now < exp:
                return True
            del self._entries[norm]
            return False

    def clear(self, identity: str) -> bool:
        """Remove an active cooldown entry for *identity*."""
        norm = self._norm(identity)
        if not norm:
            return False
        with self._lock:
            return self._entries.pop(norm, None) is not None

    def snapshot(self) -> dict[str, datetime]:
        now = self._now()
        with self._lock:
            result = {}
            for key, exp in list(self._entries.items()):
                if now < exp:
                    result[key] = exp
                else:
                    del self._entries[key]
            return result

    def restore(self, mapping: dict[str, datetime] | None):
        now = self._now()
        with self._lock:
            self._entries = {}
            if not mapping:
                return
            for key, exp in mapping.items():
                norm = self._norm(key)
                if not norm or exp is None or now >= exp:
                    continue
                existing = self._entries.get(norm)
                if existing is None or exp > existing:
                    self._entries[norm] = exp


def upstream_error_from_exception(exc: Exception) -> UpstreamError:
    """Extract a secret-free :class:`UpstreamError` from an exception."""
    if isinstance(exc, UpstreamError):
        return exc
    attached = getattr(exc, 'upstream_error', None)
    if isinstance(attached, UpstreamError):
        return attached
    resp = getattr(exc, 'response', None)
    status_code = 0
    parts = [str(exc)]
    if resp is not None:
        raw_status = getattr(resp, 'status_code', 0)
        if isinstance(raw_status, int):
            status_code = raw_status
        body_text = getattr(resp, 'text', '')
        if isinstance(body_text, str) and body_text.strip():
            parts.append(body_text.strip()[:500])
    message = ' '.join(p for p in parts if p)
    if not status_code:
        match = _STATUS_CODE_RE.search(message)
        if match:
            status_code = int(match.group(1))
    return UpstreamError(status_code=status_code, message=message)


def _coerce_opt_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return clamp_int64(value)
    if isinstance(value, float):
        return clamp_int64(int(value))
    if isinstance(value, str) and value.strip():
        return clamp_int64(int(value.strip()))
    raise ValueError(f'invalid integer health value: {value!r}')


def _coerce_int(value: object, default: int = 0) -> int:
    parsed = _coerce_opt_int(value)
    return default if parsed is None else parsed


def _coerce_str(value: object, default: str = '') -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f'invalid string health value: {value!r}')
    return value


def parse_health_entry(
    raw: Health | Mapping[str, Any], *, identity: str = ''
) -> Health:
    """Coerce a mapping or :class:`Health` into a normalized ``Health``."""
    safe_id = normalize_health_identity(identity) if identity else ''
    if isinstance(raw, Health):
        target_id = safe_id or normalize_health_identity(raw.identity)
        return replace(raw, identity=target_id)
    if not isinstance(raw, Mapping):
        raise ValueError('health entry must be an object')
    entry_id = safe_id or normalize_health_identity(
        _coerce_str(raw.get('identity'), '')
    )
    return Health(
        identity=entry_id,
        health_score=_coerce_opt_int(raw.get('health_score')),
        upload_throttled=bool(raw.get('upload_throttled', False)),
        status=_coerce_str(raw.get('status'), ''),
        upload_count_today=_coerce_int(raw.get('upload_count_today'), 0),
        access_token_status=_coerce_str(raw.get('access_token_status'), ''),
        has_access_token=bool(raw.get('has_access_token', False)),
        last_remote_check_result=_coerce_str(
            raw.get('last_remote_check_result'), ''
        ),
        status_category=_coerce_str(raw.get('status_category'), ''),
        quota_remaining=_coerce_opt_int(raw.get('quota_remaining')),
        quota=_coerce_int(raw.get('quota'), 0),
        success_count=_coerce_opt_int(raw.get('success_count')),
        success=_coerce_int(raw.get('success'), 0),
        failure_count=_coerce_opt_int(raw.get('failure_count')),
        fail=_coerce_int(raw.get('fail'), 0),
        image_inflight=max(0, _coerce_int(raw.get('image_inflight'), 0)),
    )


def health_to_dict(h: Health, *, identity: str = '') -> dict[str, Any]:
    """Serialize non-default :class:`Health` fields with a safe fingerprint."""
    safe_id = normalize_health_identity(identity or h.identity)
    defaults = asdict(Health())
    out: dict[str, Any] = {'identity': safe_id} if safe_id else {}
    for k, val in asdict(h).items():
        if k != 'identity' and val != defaults[k]:
            out[k] = val
    return out


def match_key_health_entry(identity: str, source: object) -> object | None:
    """Find a configured health entry matching canonical fingerprint *identity*."""
    if not is_key_identity(identity):
        return None
    norm = identity.strip().lower()
    if isinstance(source, Mapping):
        for sk, sv in source.items():
            if is_key_identity(sk) and sk.strip().lower() == norm:
                return sv
        return None

    if isinstance(source, list | tuple):
        for item in source:
            ident = (
                item.identity
                if isinstance(item, Health)
                else (item.get('identity') if isinstance(item, Mapping) else '')
            )
            if is_key_identity(ident) and ident.strip().lower() == norm:
                return item
    return None


def effective_health(h: Health, *, active_inflight: int = 0) -> Health:
    """Apply live inflight count onto configured :class:`Health`."""
    extra = max(0, clamp_int64(active_inflight))
    if extra == 0:
        return h
    inflight = clamp_int64(max(0, clamp_int64(h.image_inflight)) + extra)
    if h.health_score is not None:
        return replace(
            h,
            health_score=clamp_int64(clamp_int64(h.health_score) - extra * 150),
            image_inflight=inflight,
        )
    return replace(h, image_inflight=inflight)


def _lookup_health(
    raw_key: str, health_by_key: Mapping[str, Health]
) -> Health | None:
    fp = key_identity(raw_key)
    if fp and fp in health_by_key:
        return health_by_key[fp]
    if raw_key in health_by_key:
        return health_by_key[raw_key]
    return None


def _is_key_blocked(raw_key: str, cooldown: Cooldown | None) -> bool:
    if cooldown is None:
        return False
    fp = key_identity(raw_key)
    return (bool(fp) and cooldown.blocked(fp)) or cooldown.blocked(raw_key)


def order_keys_by_health(
    keys: list[str],
    health_by_key: Mapping[str, Health],
    cooldown: Cooldown | None = None,
) -> list[str]:
    """Order non-cooled keys without fallback-unblocking or storing raw keys.

    Preserves the configured order when no health data matches any key, and
    sorts configured pools by score desc, normalized identity asc, then index.
    Returns ``[]`` if every key is currently blocked by *cooldown*.
    """
    indexed = list(enumerate(keys))
    available = [
        (idx, k) for idx, k in indexed if not _is_key_blocked(k, cooldown)
    ]
    if not available:
        return []
    has_health = bool(health_by_key) and any(
        _lookup_health(k, health_by_key) is not None for k in keys
    )
    if not has_health:
        return [k for _, k in available]

    def _sort_key(pair: tuple[int, str]) -> tuple[int, str, int]:
        idx, raw_key = pair
        fp = key_identity(raw_key)
        entry = _lookup_health(raw_key, health_by_key) or Health(
            identity=fp or raw_key
        )
        norm_id = (entry.identity or fp or raw_key).strip().lower()
        return (-score_account(entry), norm_id, idx)

    return [k for _, k in sorted(available, key=_sort_key)]


def default_cooldown_path() -> Path:
    """User-data path for persisted 24h cooldowns (never inside the repo)."""
    if COOLDOWN_PATH is not None:
        return COOLDOWN_PATH
    from app import config, vision  # noqa: PLC0415

    if config.VIBE_SELLER_DIR != _INITIAL_VIBE_SELLER_DIR:
        return config.VIBE_SELLER_DIR / 'data' / 'gateway_cooldowns.json'
    if vision.VISION_CONFIG_PATH != _INITIAL_VIBE_SELLER_DIR / 'vision.json':
        return vision.VISION_CONFIG_PATH.parent / 'gateway_cooldowns.json'
    env_home = os.environ.get('VIBE_HOME', '').strip()
    if env_home and env_home != _INITIAL_VIBE_HOME_ENV:
        return Path(env_home) / 'data' / 'gateway_cooldowns.json'
    return config.VIBE_SELLER_DIR / 'data' / 'gateway_cooldowns.json'


def _parse_iso_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def load_cooldowns(
    path: Path, *, now: datetime | None = None
) -> dict[str, datetime]:
    """Load non-expired cooldown entries from *path* (fingerprints only)."""
    blob = read_json_object(path)
    raw_entries = blob.get('cooldowns')
    if not isinstance(raw_entries, dict):
        return {}
    current = now or datetime.now(UTC)
    restored: dict[str, datetime] = {}
    for key, raw_exp in raw_entries.items():
        if not is_key_identity(key):
            continue
        identity = key.strip().lower()
        exp = _parse_iso_utc(raw_exp)
        if exp is None or current >= exp:
            continue
        existing = restored.get(identity)
        if existing is None or exp > existing:
            restored[identity] = exp
    return restored


def save_cooldowns(path: Path, entries: Mapping[str, datetime]) -> None:
    """Atomically persist cooldown entries using short fingerprints only."""
    serialized = {
        k.strip().lower(): exp.astimezone(UTC).isoformat()
        for k, exp in sorted(entries.items())
        if is_key_identity(k)
    }
    if not serialized and not path.exists():
        return

    def _mutate(blob: dict) -> None:
        blob.clear()
        blob['version'] = 1
        blob['cooldowns'] = serialized

    update_json_file(path, _mutate)


def _validated_health_map(
    health_by_key: Mapping[str, Health] | None,
) -> dict[str, Health]:
    """Accept canonical short fingerprints only; reject raw keys in map."""
    if not health_by_key:
        return {}
    validated: dict[str, Health] = {}
    for ident, entry in health_by_key.items():
        if not is_key_identity(ident):
            raise ValueError(
                'health_by_key keys must be irreversible key fingerprints'
            )
        norm = ident.strip().lower()
        validated[norm] = replace(entry, identity=norm)
    return validated


def _require_fingerprint(identity: str) -> str:
    if not is_key_identity(identity):
        raise ValueError('identity must be an irreversible key fingerprint')
    return identity.strip().lower()


class GatewayKeyCoordinator:
    """Async-safe multi-key selector with inflight penalty and 24h cooldown."""

    def __init__(
        self,
        *,
        cooldown_path: Path | None = None,
        duration: timedelta = DEFAULT_COOLDOWN,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._explicit_path = cooldown_path
        self._duration = duration
        self._clock = clock
        self._lock = threading.Lock()
        self._inflight: dict[str, int] = {}
        self._cooldown = Cooldown(duration=duration, clock=clock)
        self._loaded_path: Path | None = None

    def _now(self) -> datetime:
        if callable(self._clock):
            return self._clock()
        return datetime.now(UTC)

    def _resolve_path(self) -> Path:
        return self._explicit_path or default_cooldown_path()

    def _ensure_loaded_locked(self) -> Path:
        target = self._resolve_path()
        if self._loaded_path != target:
            self._cooldown = Cooldown(duration=self._duration, clock=self._clock)
            self._cooldown.restore(load_cooldowns(target, now=self._now()))
            self._loaded_path = target
        return target

    def inflight_count(self, identity: str | None) -> int:
        if not identity:
            return 0
        fp = _require_fingerprint(identity)
        with self._lock:
            return self._inflight.get(fp, 0)

    def snapshot_inflight(self) -> dict[str, int]:
        with self._lock:
            return dict(self._inflight)

    def snapshot_cooldowns(self) -> dict[str, datetime]:
        with self._lock:
            self._ensure_loaded_locked()
            return self._cooldown.snapshot()

    def is_blocked(self, identity: str | None) -> bool:
        if not identity:
            return False
        fp = _require_fingerprint(identity)
        with self._lock:
            self._ensure_loaded_locked()
            return self._cooldown.blocked(fp)

    def order_keys(
        self,
        keys: Sequence[str],
        *,
        health_by_key: Mapping[str, Health] | None = None,
    ) -> list[str]:
        """Order non-cooled *keys* without mutating inflight counts."""
        key_list = list(keys)
        if not key_list:
            return []
        valid_health = _validated_health_map(health_by_key)
        with self._lock:
            self._ensure_loaded_locked()
            available = [
                (idx, k, key_identity(k))
                for idx, k in enumerate(key_list)
                if not (
                    key_identity(k)
                    and self._cooldown.blocked(key_identity(k))
                )
            ]
            if not available:
                return []
            has_health = bool(valid_health) and any(
                key_identity(k) in valid_health for k in key_list
            )
            if not has_health:
                return [k for _, k, _ in available]
            return [
                k
                for _, k, _ in sorted(
                    available,
                    key=lambda item: self._sort_key_locked(
                        item[0], item[2], valid_health
                    ),
                )
            ]

    def _sort_key_locked(
        self,
        idx: int,
        fp: str,
        valid_health: Mapping[str, Health],
    ) -> tuple[int, str, int]:
        base = valid_health.get(fp) or Health(identity=fp)
        eff = effective_health(base, active_inflight=self._inflight.get(fp, 0))
        norm_id = (eff.identity or fp).strip().lower()
        return (-score_account(eff), norm_id, idx)

    def acquire_key(
        self,
        keys: Sequence[str],
        *,
        health_by_key: Mapping[str, Health] | None = None,
        excluded_identities: set[str] | None = None,
    ) -> tuple[str, str] | None:
        """Select the best non-cooled key and atomically increment inflight.

        Returns ``None`` when no non-cooled, untried key remains.
        """
        key_list = list(keys)
        if not key_list:
            return None
        excluded = {
            _require_fingerprint(ident)
            for ident in (excluded_identities or set())
            if ident
        }
        valid_health = _validated_health_map(health_by_key)
        with self._lock:
            self._ensure_loaded_locked()
            candidates_all = [
                (idx, k, key_identity(k))
                for idx, k in enumerate(key_list)
                if key_identity(k) not in excluded
            ]
            available = [
                (idx, k, fp)
                for idx, k, fp in candidates_all
                if not (fp and self._cooldown.blocked(fp))
            ]
            if not available:
                return None

            has_health = bool(valid_health) and any(
                fp in valid_health for _, _, fp in candidates_all
            )
            if not has_health:
                _, chosen_key, chosen_fp = available[0]
            else:
                _, chosen_key, chosen_fp = min(
                    available,
                    key=lambda item: self._sort_key_locked(
                        item[0], item[2], valid_health
                    ),
                )
            if chosen_fp:
                self._inflight[chosen_fp] = self._inflight.get(chosen_fp, 0) + 1
            return chosen_key, chosen_fp

    def release_key(self, identity: str) -> None:
        """Decrement inflight count for *identity* (safe on repeat/zero)."""
        if not identity:
            return
        fp = _require_fingerprint(identity)
        with self._lock:
            current = self._inflight.get(fp, 0)
            if current <= 1:
                self._inflight.pop(fp, None)
            else:
                self._inflight[fp] = current - 1

    def note_error(
        self, identity: str, exc: Exception
    ) -> tuple[bool, Path | None]:
        """Record a 24h cooldown when *exc* is an explicit upload-quota error."""
        if not identity:
            return False, None
        fp = _require_fingerprint(identity)
        upstream = upstream_error_from_exception(exc)
        if not is_upload_quota(upstream):
            return False, None
        with self._lock:
            target = self._ensure_loaded_locked()
            noted = self._cooldown.note(fp, upstream)
        return noted, (target if noted else None)

    def clear_cooldown(self, identity: str) -> tuple[bool, Path | None]:
        """Clear an active 24h cooldown entry for fingerprint *identity*."""
        if not identity:
            return False, None
        fp = _require_fingerprint(identity)
        with self._lock:
            target = self._ensure_loaded_locked()
            removed = self._cooldown.clear(fp)
        return removed, (target if removed else None)

    def persist_cooldowns(self, path: Path | None = None) -> None:
        """Write current non-expired cooldowns to user data storage."""
        with self._lock:
            target = path or self._ensure_loaded_locked()
            snap = self._cooldown.snapshot()
        save_cooldowns(target, snap)

    def reset(self) -> None:
        """Clear in-memory coordinator state (used in tests)."""
        with self._lock:
            self._inflight.clear()
            self._cooldown = Cooldown(duration=self._duration, clock=self._clock)
            self._loaded_path = None


_COORDINATOR_LOCK = threading.Lock()
_DEFAULT_COORDINATOR: GatewayKeyCoordinator | None = None


def get_default_coordinator() -> GatewayKeyCoordinator:
    """Return the process-wide :class:`GatewayKeyCoordinator`."""
    global _DEFAULT_COORDINATOR
    with _COORDINATOR_LOCK:
        if _DEFAULT_COORDINATOR is None:
            _DEFAULT_COORDINATOR = GatewayKeyCoordinator()
        return _DEFAULT_COORDINATOR


def reset_default_coordinator() -> None:
    """Drop in-memory coordinator state so the next call reloads from disk."""
    global _DEFAULT_COORDINATOR
    with _COORDINATOR_LOCK:
        _DEFAULT_COORDINATOR = None
