"""Bound independent slot work while keeping persistence in the caller."""

from __future__ import annotations

import asyncio
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Generator,
    Iterable,
    Sequence,
)
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
import os
from typing import Any, TypeVar
from weakref import WeakKeyDictionary

logger = logging.getLogger(__name__)

SLOT_CONCURRENCY = 5
# Reviews commit each verdict before the next window starts, so a crash
# mid-review keeps every finished slot; cross-item batches keep the
# vision pool busy instead.
REVIEW_SLOT_CONCURRENCY = 2

Slot = TypeVar('Slot')
Result = TypeVar('Result')
ProgressCallback = Callable[[str, int], Awaitable[None] | None]


@dataclass(frozen=True)
class SlotDispatchTurn:
    """Coordinate ordered dispatch into an async call without serializing it."""

    preceding: tuple[asyncio.Event, ...]
    entered: asyncio.Event

    async def wait(self) -> None:
        for event in self.preceding:
            await event.wait()

    def release(self) -> None:
        self.entered.set()


_ACTIVE_SLOT_TURN: ContextVar[SlotDispatchTurn | None] = ContextVar(
    'main_3_4_slot_turn', default=None
)
_ACTIVE_GEN_PROGRESS: ContextVar[ProgressCallback | None] = ContextVar(
    'main_3_4_gen_progress', default=None
)


@asynccontextmanager
async def slot_dispatch_guard(
    semaphore: asyncio.Semaphore,
) -> AsyncGenerator[None, None]:
    turn = _ACTIVE_SLOT_TURN.get()
    if turn is not None:
        await turn.wait()
    async with semaphore:
        if turn is not None:
            turn.release()
        yield


@contextmanager
def bind_generation_progress(
    callback: ProgressCallback | None,
) -> Generator[None, None, None]:
    token = _ACTIVE_GEN_PROGRESS.set(callback)
    try:
        yield
    finally:
        _ACTIVE_GEN_PROGRESS.reset(token)


def current_generation_progress() -> ProgressCallback | None:
    return _ACTIVE_GEN_PROGRESS.get()


async def emit_progress(
    callback: ProgressCallback | None, event: str, value: int
) -> None:
    if callback is None:
        return
    try:
        maybe = callback(event, value)
        if maybe is not None:
            await maybe
    except Exception:
        logger.debug('3:4 progress callback failed', exc_info=True)


def _read_concurrency_limit(env_var: str, default: int) -> int:
    raw = os.environ.get(env_var, '').strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        return default
    return parsed if parsed >= 1 else default


def make_loop_semaphore(
    env_var: str, default: int
) -> Callable[[], asyncio.Semaphore]:
    """Return a getter yielding a Semaphore scoped to the running event loop."""
    cache: WeakKeyDictionary[
        asyncio.AbstractEventLoop, tuple[int, asyncio.Semaphore]
    ] = WeakKeyDictionary()

    def _get() -> asyncio.Semaphore:
        limit = _read_concurrency_limit(env_var, default)
        loop = asyncio.get_running_loop()
        entry = cache.get(loop)
        if entry is None or entry[0] != limit:
            sem = asyncio.Semaphore(limit)
            cache[loop] = (limit, sem)
            return sem
        return entry[1]

    return _get


@asynccontextmanager
async def ordered_slot_results(
    slots: Iterable[Slot],
    process: Callable[[Slot], Coroutine[Any, Any, Result]],
    *,
    ordered_dispatch: bool = False,
) -> AsyncGenerator[AsyncIterator[tuple[Slot, Result]], None]:
    slot_list = list(slots)
    events = [asyncio.Event() for _ in slot_list]

    async def _run_with_turn(idx: int, slot: Slot) -> Result:
        turn = SlotDispatchTurn(
            preceding=tuple(events[:idx]), entered=events[idx]
        )
        token = _ACTIVE_SLOT_TURN.set(turn)
        try:
            return await process(slot)
        finally:
            turn.release()
            _ACTIVE_SLOT_TURN.reset(token)

    tasks = {
        slot: asyncio.create_task(
            _run_with_turn(idx, slot) if ordered_dispatch else process(slot)
        )
        for idx, slot in enumerate(slot_list)
    }

    async def results() -> AsyncIterator[tuple[Slot, Result]]:
        for slot, task in tasks.items():
            yield slot, await asyncio.shield(task)

    try:
        yield results()
    finally:
        for task in tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)


def take_slot_window(
    remaining: Sequence[int], reusable: Collection[int], budget: int
) -> list[int]:
    window: list[int] = []
    for slot in remaining:
        if slot not in reusable:
            if budget == 0:
                break
            budget -= 1
        window.append(slot)
        if len(window) == SLOT_CONCURRENCY:
            break
    return window
