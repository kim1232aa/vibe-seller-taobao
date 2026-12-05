"""Pace image uploads the way the shipping publishers do.

Reference builds do not fight the H5 risk control on every upload. They space
uploads out (``速度设置: %d线程, 任务间隔: %.2f``) and, when a slider shows up,
they stop for a while (``出现滑块，暂停%d分钟``) instead of retrying. This gate is
that policy in one place: a minimum gap between uploads plus a cooldown after a
challenge, so a punished endpoint is left alone long enough to recover.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import os
import time
from typing import Any

DEFAULT_MIN_INTERVAL_S = 5.0
DEFAULT_CHALLENGE_COOLDOWN_S = 15 * 60.0
DEFAULT_FAILURE_COOLDOWN_S = 60.0

MIN_INTERVAL_ENV = 'UPLOAD_MIN_INTERVAL_S'
CHALLENGE_COOLDOWN_ENV = 'UPLOAD_CHALLENGE_COOLDOWN_S'
FAILURE_COOLDOWN_ENV = 'UPLOAD_FAILURE_COOLDOWN_S'


class UploadCooldown(RuntimeError):
    """Uploads are paused after a risk challenge."""

    def __init__(self, remaining_s: float) -> None:
        self.remaining_s = remaining_s
        super().__init__(
            f'Upload paused for {remaining_s:.0f}s after a risk challenge'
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


class UploadGate:
    """Serialise uploads and keep a cooldown after a challenge."""

    def __init__(
        self,
        *,
        min_interval_s: float | None = None,
        challenge_cooldown_s: float | None = None,
        failure_cooldown_s: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._min_interval_s = (
            _env_float(MIN_INTERVAL_ENV, DEFAULT_MIN_INTERVAL_S)
            if min_interval_s is None
            else min_interval_s
        )
        self._challenge_cooldown_s = (
            _env_float(CHALLENGE_COOLDOWN_ENV, DEFAULT_CHALLENGE_COOLDOWN_S)
            if challenge_cooldown_s is None
            else challenge_cooldown_s
        )
        self._failure_cooldown_s = (
            _env_float(FAILURE_COOLDOWN_ENV, DEFAULT_FAILURE_COOLDOWN_S)
            if failure_cooldown_s is None
            else failure_cooldown_s
        )
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_start = float('-inf')
        self._cooldown_until = float('-inf')

    @property
    def min_interval_s(self) -> float:
        return self._min_interval_s

    async def begin(self) -> None:
        """Wait for the pacing gap, or refuse while a cooldown is active."""
        async with self._lock:
            now = self._clock()
            remaining = self._cooldown_until - now
            if remaining > 0:
                raise UploadCooldown(remaining)
            gap = self._last_start + self._min_interval_s - now
            if gap > 0:
                await self._sleep(gap)
                now = self._clock()
            self._last_start = now

    def record_success(self) -> None:
        """A stored image proves the endpoint is healthy again."""
        self.clear_cooldown()

    def clear_cooldown(self) -> None:
        self._cooldown_until = float('-inf')

    def record_challenge(self) -> None:
        """A punish page means: stop touching this endpoint for a while."""
        self._cooldown_until = self._clock() + self._challenge_cooldown_s

    def record_failure(self) -> None:
        """A plain failure only earns a short pause."""
        self._cooldown_until = self._clock() + self._failure_cooldown_s

    def snapshot(self) -> dict[str, float]:
        now = self._clock()
        return {
            'min_interval_s': self._min_interval_s,
            'cooldown_remaining_s': max(0.0, self._cooldown_until - now),
            'challenge_cooldown_s': self._challenge_cooldown_s,
            'failure_cooldown_s': self._failure_cooldown_s,
        }


upload_gate = UploadGate()
