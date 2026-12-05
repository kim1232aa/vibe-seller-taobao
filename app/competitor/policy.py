"""Strong, configurable pacing for read-only competitor shop scans.

The reference builds space their shop reads out and stop when a slider shows
up instead of fighting it (群英会 ``OperationInterval`` / 一刻 ``速度设置``).
Reading a competitor shop is a sensitive action on Taobao, so the defaults here
are deliberately slow: at least 30s between two scans of the same shop, at most
3 pages per scan, and a challenge **pauses the shop until a human confirms the
browser is clean again**. Nothing in this module bypasses a challenge.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import os
import time
from typing import Any

MIN_INTERVAL_ENV = 'COMPETITOR_SCAN_MIN_INTERVAL_S'
MAX_PAGES_ENV = 'COMPETITOR_SCAN_MAX_PAGES'
PAGE_GAP_ENV = 'COMPETITOR_SCAN_PAGE_GAP_S'
CHALLENGE_COOLDOWN_ENV = 'COMPETITOR_SCAN_CHALLENGE_COOLDOWN_S'

DEFAULT_MIN_INTERVAL_S = 30.0
DEFAULT_MAX_PAGES = 3
DEFAULT_PAGE_GAP_S = 10.0
DEFAULT_CHALLENGE_COOLDOWN_S = 30 * 60.0
# 硬下限：配置只能把频率调得更慢，不能调得更快。
MIN_INTERVAL_FLOOR_S = 30.0
PAGE_GAP_FLOOR_S = 5.0
MAX_PAGES_CAP = 10


class ScanCooldown(RuntimeError):
    """This shop was scanned too recently; wait out the gap."""

    def __init__(self, remaining_s: float) -> None:
        self.remaining_s = remaining_s
        super().__init__(
            f'同行店铺扫描间隔未到，还需等待 {remaining_s:.0f}s'
        )


class ScanPaused(RuntimeError):
    """A challenge paused this shop; only a human may resume it."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            f'同行店铺扫描已暂停，需要人工处理：{reason}'
        )


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class ScanPolicy:
    """Per-shop scan limits; every value is clamped to the safe side."""

    min_interval_s: float = DEFAULT_MIN_INTERVAL_S
    max_pages: int = DEFAULT_MAX_PAGES
    page_gap_s: float = DEFAULT_PAGE_GAP_S
    challenge_cooldown_s: float = DEFAULT_CHALLENGE_COOLDOWN_S

    @classmethod
    def from_env(cls) -> ScanPolicy:
        """Read the four ``COMPETITOR_SCAN_*`` variables, then clamp."""
        return cls(
            min_interval_s=_env_float(
                MIN_INTERVAL_ENV, DEFAULT_MIN_INTERVAL_S
            ),
            max_pages=_env_int(MAX_PAGES_ENV, DEFAULT_MAX_PAGES),
            page_gap_s=_env_float(PAGE_GAP_ENV, DEFAULT_PAGE_GAP_S),
            challenge_cooldown_s=_env_float(
                CHALLENGE_COOLDOWN_ENV, DEFAULT_CHALLENGE_COOLDOWN_S
            ),
        ).clamped()

    @classmethod
    def from_mapping(cls, raw: Any) -> tuple[ScanPolicy, list[str]]:
        """Build from a request body, reporting every clamped field."""
        base = cls.from_env()
        if not isinstance(raw, dict):
            return base, []
        notes: list[str] = []
        vals: dict[str, Any] = {}
        for key in (
            'min_interval_s', 'max_pages', 'page_gap_s',
            'challenge_cooldown_s',
        ):
            if key not in raw or raw[key] is None:
                continue
            try:
                vals[key] = (
                    int(raw[key]) if key == 'max_pages' else float(raw[key])
                )
            except (TypeError, ValueError):
                notes.append(f'{key} 不是数字，已忽略')
        merged = replace(base, **vals).clamped()
        for key, val in vals.items():
            if getattr(merged, key) != val:
                notes.append(
                    f'{key}={val} 超出安全范围，已调整为 '
                    f'{getattr(merged, key)}'
                )
        return merged, notes

    def clamped(self) -> ScanPolicy:
        """Raise limits that are too fast; never lower a safety floor."""
        return replace(
            self,
            min_interval_s=max(float(self.min_interval_s),
                               MIN_INTERVAL_FLOOR_S),
            max_pages=min(max(int(self.max_pages), 1), MAX_PAGES_CAP),
            page_gap_s=max(float(self.page_gap_s), PAGE_GAP_FLOOR_S),
            challenge_cooldown_s=max(
                float(self.challenge_cooldown_s), 60.0
            ),
        )

    def as_dict(self) -> dict[str, Any]:
        """Serialize with the floors, so the UI can explain the limits."""
        return {
            'min_interval_s': self.min_interval_s,
            'max_pages': self.max_pages,
            'page_gap_s': self.page_gap_s,
            'challenge_cooldown_s': self.challenge_cooldown_s,
            'min_interval_floor_s': MIN_INTERVAL_FLOOR_S,
            'max_pages_cap': MAX_PAGES_CAP,
            'page_gap_floor_s': PAGE_GAP_FLOOR_S,
        }


def seconds_since_iso(iso_text: str | None, *, now: datetime | None = None) -> float:
    """Seconds elapsed since an ISO timestamp; ``inf`` when unknown."""
    if not iso_text:
        return float('inf')
    try:
        stamp = datetime.fromisoformat(iso_text)
    except ValueError:
        return float('inf')
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    ref = now or datetime.now(UTC)
    return max(0.0, (ref - stamp).total_seconds())


class ShopPacer:
    """In-process per-shop gap + challenge pause (durable pause lives in store)."""

    def __init__(
        self,
        policy: ScanPolicy | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.policy = (policy or ScanPolicy.from_env()).clamped()
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_start: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}
        self._paused: dict[str, str] = {}

    def set_policy(self, policy: ScanPolicy) -> None:
        """Swap the policy; existing pauses are kept."""
        self.policy = policy.clamped()

    async def begin(self, shop_key: str) -> None:
        """Wait out the per-shop gap, or refuse while paused/cooling."""
        async with self._lock:
            if reason := self._paused.get(shop_key):
                raise ScanPaused(reason)
            now = self._clock()
            remaining = self._cooldown_until.get(shop_key, 0.0) - now
            if remaining > 0:
                raise ScanCooldown(remaining)
            gap = (
                self._last_start.get(shop_key, float('-inf'))
                + self.policy.min_interval_s
                - now
            )
            if gap > 0:
                await self._sleep(gap)
                now = self._clock()
            self._last_start[shop_key] = now

    def record_success(self, shop_key: str) -> None:
        """A clean scan clears the cooldown but never a human pause."""
        self._cooldown_until.pop(shop_key, None)

    def record_challenge(self, shop_key: str, reason: str) -> None:
        """A slider/punish page pauses the shop until a human resumes it."""
        self._paused[shop_key] = reason
        self._cooldown_until[shop_key] = (
            self._clock() + self.policy.challenge_cooldown_s
        )

    def record_failure(self, shop_key: str) -> None:
        """A plain failure only earns a short pause, not a human gate."""
        self._cooldown_until[shop_key] = self._clock() + 60.0

    def resume(self, shop_key: str) -> None:
        """Human confirmed the browser is clean: lift the pause."""
        self._paused.pop(shop_key, None)
        self._cooldown_until.pop(shop_key, None)

    def pause_reason(self, shop_key: str) -> str | None:
        """Return the active human-pause reason, if any."""
        return self._paused.get(shop_key)

    def snapshot(self, shop_key: str) -> dict[str, Any]:
        """Expose the pacing state so the UI can show why a scan is blocked."""
        now = self._clock()
        last = self._last_start.get(shop_key)
        return {
            'paused': shop_key in self._paused,
            'pause_reason': self._paused.get(shop_key),
            'cooldown_remaining_s': max(
                0.0, self._cooldown_until.get(shop_key, 0.0) - now
            ),
            'next_scan_in_s': max(
                0.0,
                (last + self.policy.min_interval_s - now)
                if last is not None
                else 0.0,
            ),
            'policy': self.policy.as_dict(),
        }
