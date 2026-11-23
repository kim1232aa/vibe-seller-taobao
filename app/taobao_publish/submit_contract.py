"""Typed submit gates and the two-phase publish contract; no wire payloads."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Generic, Protocol, TypeVar

from app.taobao_publish.upload import ImageStage

Draft = TypeVar('Draft')

ERR_SUBMIT_LIMIT = 'ErrSubmitLimit'
ERR_GET_HEADER = 'ErrGetHeader'


class SubmitChannel(StrEnum):
    TAOBAO_PLUGIN = 'taobao_plugin'
    TAOBAO_CLOUD = 'taobao_cloud'


@dataclass(frozen=True)
class SubmitHeaders:
    """A caller-acquired submit header set; M7 never parses or generates it."""

    channel: SubmitChannel
    values: Mapping[str, str] = field(default_factory=dict, repr=False)


class SubmitHeadersLike(Protocol):
    """Structural ledger view; M7 never imports M6 at runtime."""

    channel: SubmitChannel
    values: Mapping[str, str]


@dataclass(frozen=True)
class SubmitHeadersHandle(SubmitHeaders):
    """Adapter for a structurally identical caller-owned header set."""

    def __new__(cls, headers: SubmitHeadersLike | SubmitHeaders):
        if isinstance(headers, SubmitHeaders):
            return headers
        if not (
            isinstance(getattr(headers, 'channel', None), SubmitChannel)
            and isinstance(getattr(headers, 'values', None), Mapping)
        ):
            raise TypeError('Provide a SubmitHeaders-like header set')
        return SubmitHeaders(headers.channel, dict(headers.values))


class X5TokenState(StrEnum):
    REQUIRED = 'required'
    ACKNOWLEDGED = 'acknowledged'
    FRESH = 'fresh'


class GateCode(StrEnum):
    HEADER_UNAVAILABLE = 'header_unavailable'
    RATE_LIMITED = 'rate_limited'
    X5_REQUIRED = 'x5_required'
    SLIDER_REQUIRED = 'slider_required'


class SubmitPhase(StrEnum):
    GOODS_ADD = 'goods_add'
    DESC_BACKFILL = 'desc_backfill'
    GOODS_EDIT = 'goods_edit'


class GateResolution(StrEnum):
    RESOLVED = 'resolved'
    HUMAN_REQUIRED = 'human_required'
    DEFERRED = 'deferred'


@dataclass(frozen=True)
class RecoverableGate(Generic[Draft]):
    """Raise nothing: a gate is data the caller acts on, or None to proceed."""

    code: GateCode
    detail: str | None = field(default=None, repr=False)
    page_html: str | None = field(default=None, repr=False)
    phase: SubmitPhase | None = None
    draft: Draft | None = field(default=None, repr=False)


class HeaderAcquisition(Protocol[Draft]):
    """Fill SubmitHeaders from the seller's own logged-in page state."""

    def __call__(
        self,
        phase: SubmitPhase,
        draft: Draft,
    ) -> Awaitable[SubmitHeaders | None]: ...


@dataclass(frozen=True)
class HeaderGatePolicy:
    on_missing_header: GateResolution


SliderResolver = Callable[[], Awaitable[bool]]
GateHandler = Callable[[RecoverableGate], Awaitable[GateResolution]]


class LedgerLike(Protocol):
    """The structural M6 ledger surface, confirmed stable by its worker."""

    @property
    def state(self) -> Any: ...

    @property
    def item_new_id(self) -> str | None: ...

    def precheck(self, draft: Draft) -> Any: ...

    def record_item_created(self, item_new_id: str) -> None: ...

    def plan_descriptions(self, request: Any) -> Any: ...

    def mark_desc_backfill_needed(self) -> None: ...

    def mark_published(self) -> None: ...


def header_unavailable(
    draft: Draft, phase: SubmitPhase
) -> RecoverableGate[Draft]:
    return RecoverableGate(
        GateCode.HEADER_UNAVAILABLE, ERR_GET_HEADER, None, phase, draft
    )


def rate_limited(page_html: str) -> RecoverableGate[None]:
    return RecoverableGate(
        GateCode.RATE_LIMITED, ERR_SUBMIT_LIMIT, page_html, None, None
    )


def check_is_publish_page_limit(
    page_html: str,
    *,
    limited_marker: str = ERR_SUBMIT_LIMIT,
) -> bool:
    """The caller supplies the marker to look for; nothing here scrapes HTML."""
    return bool(limited_marker) and limited_marker in page_html


@dataclass(frozen=True)
class SubmitGateContract(Generic[Draft]):
    """Injected authorized transports; nothing here talks to the network."""

    channel: SubmitChannel
    acquire_headers: HeaderAcquisition[Draft]
    resolve_slider_callable: SliderResolver | None = None
    header_gate_policy: HeaderGatePolicy = HeaderGatePolicy(
        GateResolution.DEFERRED
    )

    async def headers_for(
        self,
        phase: SubmitPhase,
        draft: Draft,
    ) -> SubmitHeaders | RecoverableGate[Draft]:
        headers = await self.acquire_headers(phase, draft)
        if headers is None:
            return header_unavailable(draft, phase)
        return SubmitHeadersHandle(headers)

    async def resolve_slider(
        self,
        gate: RecoverableGate[Draft],
    ) -> tuple[GateResolution, RecoverableGate[Draft]]:
        """The resolver must await; M7 never automates or fabricates the pass."""
        if gate.code != GateCode.SLIDER_REQUIRED:
            raise ValueError('resolve_slider requires a slider gate')
        if self.resolve_slider_callable is None:
            return GateResolution.HUMAN_REQUIRED, gate
        confirmed = bool(await self.resolve_slider_callable())
        return (
            GateResolution.RESOLVED
            if confirmed
            else GateResolution.HUMAN_REQUIRED,
            gate,
        )


class LiteralishState(StrEnum):
    DRAFT = 'DRAFT'
    PRECHECK_OK = 'PRECHECK_OK'
    ITEM_CREATED = 'ITEM_CREATED'
    DESC_REWRITTEN = 'DESC_REWRITTEN'
    PUBLISHED = 'PUBLISHED'
    NEEDS_DESC_BACKFILL = 'NEEDS_DESC_BACKFILL'


@dataclass(frozen=True)
class SubmitOutcome(Generic[Draft]):
    state: LiteralishState
    item_new_id: str | None = None
    gates: tuple[RecoverableGate[Draft], ...] = ()
    image_stages: tuple[ImageStage, ...] = ()


class SubmitAdapter(Protocol[Draft]):
    """The caller's authorized submit transports, bound to its own cookie jar."""

    async def goods_add(
        self,
        draft: Draft,
        headers: SubmitHeaders,
    ) -> str | RecoverableGate[Draft]:
        """Return the created item id exactly as the authorized response gave it."""
        ...

    async def upload_descriptions(
        self,
        item_new_id: str,
        desc_request: Any,
    ) -> Any | RecoverableGate[Draft]:
        """Return the desc request completed with the uploaded-URL maps."""
        ...

    async def goods_edit(
        self,
        draft: Draft,
        item_new_id: str,
        headers: SubmitHeaders,
        plan: Any,
    ) -> None | RecoverableGate[Draft]: ...


def _gate_or_none(value: Any) -> RecoverableGate | None:
    return value if isinstance(value, RecoverableGate) else None


async def submit_draft(
    draft: Draft,
    *,
    ledger: LedgerLike,
    contract: SubmitGateContract[Draft],
    adapter: SubmitAdapter[Draft],
    desc_request: Any,
    on_gate: GateHandler | None = None,
) -> SubmitOutcome[Draft]:
    """Phase 1 creates the item, phase 2 backfills and edits, ledger-guarded.

    Each authorized submit transport is awaited at most once per run: an
    unconfirmed outcome is never re-sent automatically (duplicate listings).
    """
    validation = ledger.precheck(draft)
    if not getattr(validation, 'ok', False):
        raise ValueError('Draft failed publish validation')
    headers = await contract.headers_for(SubmitPhase.GOODS_ADD, draft)
    if isinstance(headers, RecoverableGate):
        return await _defer_gate(headers, ledger, on_gate)
    result = await adapter.goods_add(draft, headers)
    gate = _gate_or_none(result)
    if gate is not None:
        return await _defer_gate(gate, ledger, on_gate)
    item_new_id = str(result)
    ledger.record_item_created(item_new_id)
    return await _backfill(
        draft,
        item_new_id,
        ledger,
        contract,
        adapter,
        desc_request,
        on_gate,
    )


async def _backfill(
    draft: Draft,
    item_new_id: str,
    ledger: LedgerLike,
    contract: SubmitGateContract[Draft],
    adapter: SubmitAdapter[Draft],
    desc_request: Any,
    on_gate: GateHandler | None,
) -> SubmitOutcome[Draft]:
    headers = await contract.headers_for(SubmitPhase.DESC_BACKFILL, draft)
    if isinstance(headers, RecoverableGate):
        ledger.mark_desc_backfill_needed()
        return await _defer_gate(headers, ledger, on_gate)
    completed = await adapter.upload_descriptions(item_new_id, desc_request)
    gate = _gate_or_none(completed)
    if gate is not None:
        ledger.mark_desc_backfill_needed()
        return await _defer_gate(gate, ledger, on_gate)
    plan = ledger.plan_descriptions(completed)
    if getattr(plan, 'state', None) != 'DESC_REWRITTEN':
        return SubmitOutcome(
            LiteralishState.NEEDS_DESC_BACKFILL,
            item_new_id,
        )
    edit_headers = await contract.headers_for(SubmitPhase.GOODS_EDIT, draft)
    if isinstance(edit_headers, RecoverableGate):
        ledger.mark_desc_backfill_needed()
        return await _defer_gate(edit_headers, ledger, on_gate)
    edited = await adapter.goods_edit(draft, item_new_id, edit_headers, plan)
    gate = _gate_or_none(edited)
    if gate is not None:
        ledger.mark_desc_backfill_needed()
        return await _defer_gate(gate, ledger, on_gate)
    ledger.mark_published()
    return SubmitOutcome(LiteralishState.PUBLISHED, item_new_id)


async def _defer_gate(
    gate: RecoverableGate,
    ledger: LedgerLike,
    on_gate: GateHandler | None,
) -> SubmitOutcome:
    """Surface the gate with the ledger's own state; the caller retries."""
    if on_gate is not None:
        await on_gate(gate)
    return SubmitOutcome(
        LiteralishState(ledger.state), ledger.item_new_id, gates=(gate,)
    )


def x5_token_state(headers: SubmitHeaders | None = None) -> X5TokenState:
    """The X5 token lives in the caller's authorized browser state."""
    return (
        X5TokenState.REQUIRED if headers is None else X5TokenState.ACKNOWLEDGED
    )
