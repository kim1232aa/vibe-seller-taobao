"""Keep vision dispatch in slot order without serializing its responses."""

from __future__ import annotations

import asyncio
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Generator,
    Sequence,
)
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

from app.main_3_4.concurrency import (
    ProgressCallback,
    emit_progress,
    ordered_slot_results,
)
from app.main_3_4.review import (
    AIReviewResult,
    VisionReviewer,
    VisionReviewInput,
)

Slot = TypeVar('Slot')

_ACTIVE_REVIEW_PROGRESS: ContextVar[ProgressCallback | None] = ContextVar(
    'main_3_4_review_progress', default=None
)


@contextmanager
def bind_review_progress(
    callback: ProgressCallback | None,
) -> Generator[None, None, None]:
    token = _ACTIVE_REVIEW_PROGRESS.set(callback)
    try:
        yield
    finally:
        _ACTIVE_REVIEW_PROGRESS.reset(token)


class _OrderedReviewer:
    def __init__(
        self,
        reviewer: VisionReviewer,
        preceding: Sequence[asyncio.Event],
        entered: asyncio.Event,
    ) -> None:
        self._reviewer = reviewer
        self._preceding = preceding
        self._entered = entered
        self.model = getattr(reviewer, 'model', None)
        self.supports_image_input = getattr(
            reviewer, 'supports_image_input', False
        )

    async def inspect(self, review_input: VisionReviewInput) -> Any:
        for event in self._preceding:
            await event.wait()
        self._entered.set()
        return await self._reviewer.inspect(review_input)


@asynccontextmanager
async def review_slot_results(
    slots: Sequence[Slot],
    reviewer: VisionReviewer | None,
    review: Callable[[Slot, VisionReviewer | None], Awaitable[AIReviewResult]],
    *,
    on_progress: ProgressCallback | None = None,
) -> AsyncGenerator[AsyncIterator[tuple[Slot, AIReviewResult]], None]:
    events = [asyncio.Event() for _ in slots]
    progress_cb = on_progress or _ACTIVE_REVIEW_PROGRESS.get()
    await emit_progress(progress_cb, 'review_started', len(slots))

    async def run(index: int) -> AIReviewResult:
        event = events[index]
        try:
            ordered_reviewer = (
                _OrderedReviewer(reviewer, events[:index], event)
                if reviewer is not None
                else None
            )
            result = await review(slots[index], ordered_reviewer)
            await emit_progress(progress_cb, 'slot_reviewed', index + 1)
            return result
        finally:
            event.set()

    async with ordered_slot_results(range(len(slots)), run) as results:
        yield ((slots[index], result) async for index, result in results)
