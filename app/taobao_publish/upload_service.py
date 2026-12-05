"""Upload policy: pacing, challenge recovery, and exactly one retry.

The transport posts bytes; this service decides *whether* and *when* to post,
and what a failure means for the next upload. Keeping the policy here means the
page transport stays a pure wire adapter and the callers stay thin.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Generic, Protocol, TypeVar

from app.taobao_publish.upload_gate import (
    UploadCooldown,
    UploadGate,
    upload_gate,
)

T = TypeVar('T')
HUMAN_REQUIRED = 'human_required'


class UploadPaused(RuntimeError):
    """A previous challenge paused uploads; the message carries the wait."""

    def __init__(self, remaining_s: float) -> None:
        self.remaining_s = remaining_s
        super().__init__(
            f'Upload paused for {remaining_s:.0f}s after a risk challenge'
        )


class UploadFailure(RuntimeError):
    """The wire call failed; ``kind`` mirrors the caller's error taxonomy."""

    def __init__(
        self, detail: str, kind: str, *, punish_url: str | None = None
    ) -> None:
        self.kind = kind
        self.punish_url = punish_url
        super().__init__(detail)


class UploadTransport(Protocol):
    async def post(self) -> Mapping[str, Any]: ...


SolveChallenge = Callable[[], Awaitable[Mapping[str, Any]]]
ResponseChallenge = Callable[[Mapping[str, Any]], str | None]
ParseResult = Callable[[Mapping[str, Any]], T]


def _status(raw: Mapping[str, Any]) -> int:
    return int(raw.get('status') or 0)


def _needs_challenge(raw: Mapping[str, Any]) -> bool:
    return _status(raw) == 0 or _status(raw) >= 400 or bool(raw.get('error'))


def _fetch_failed(raw: Mapping[str, Any]) -> bool:
    return _status(raw) == 0 or bool(raw.get('error'))


class UploadService(Generic[T]):
    """Run one upload under the shared gate, optionally clearing a challenge."""

    def __init__(
        self,
        *,
        transport: UploadTransport,
        parse: ParseResult[T],
        gate: UploadGate | None = None,
        challenger: SolveChallenge | None = None,
        response_challenge: ResponseChallenge | None = None,
    ) -> None:
        self._transport = transport
        self._parse = parse
        self._gate = gate if gate is not None else upload_gate
        self._challenger = challenger
        self._response_challenge = response_challenge

    async def upload(self) -> T:
        try:
            await self._gate.begin()
        except UploadCooldown as exc:
            raise UploadPaused(exc.remaining_s) from exc

        try:
            raw = await self._transport.post()
            punish_url = self._punish_url(raw)
            if self._challenger is not None and (
                punish_url or _needs_challenge(raw)
            ):
                solved = await self._challenger()
                if (solved or {}).get('cleared'):
                    raw = await self._transport.post()
                    punish_url = self._punish_url(raw)
            if _fetch_failed(raw):
                if punish_url:
                    raise UploadFailure(
                        'Upload requires verification',
                        HUMAN_REQUIRED,
                        punish_url=punish_url,
                    )
                reason = raw.get('error') or 'status 0'
                raise UploadFailure(
                    f'Upload fetch failed inside the page context: {reason}',
                    'network_error',
                )
            value = self._parse(raw)
        except Exception as exc:
            kind = str(getattr(exc, 'kind', '') or '')
            if HUMAN_REQUIRED in kind:
                self._gate.record_challenge()
            else:
                self._gate.record_failure()
            raise
        self._gate.record_success()
        return value

    def _punish_url(self, raw: Mapping[str, Any]) -> str | None:
        return (
            self._response_challenge(raw) if self._response_challenge else None
        )
