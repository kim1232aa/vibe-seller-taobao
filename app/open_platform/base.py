"""Types shared by the three official open-platform adapters.

The adapters speak only to the vendors' own gateways (Taobao TOP,
Pinduoduo, Douyin/Doudian).  Every platform quirk stays in its own
module; this one holds the vocabulary the publish UI will use.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable


def mask(value: str | None) -> str:
    """Render a credential as ``abcd…wxyz``; short values stay hidden."""
    if not value:
        return ''
    if len(value) <= 8:
        return '***'
    return f'{value[:4]}…{value[-4:]}'


class GatewayError(Exception):
    """A gateway answered with a non-zero error, kept verbatim."""

    def __init__(
        self,
        platform: str,
        message: str,
        *,
        code: str | None = None,
        sub_code: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        self.platform = platform
        self.message = message
        self.code = code
        self.sub_code = sub_code
        self.payload = dict(payload or {})
        label = '/'.join(part for part in (code, sub_code) if part)
        text = f'{platform} {label}: {message}' if label else message
        super().__init__(text)


@dataclass(frozen=True)
class Credentials:
    """App credentials for one channel, resolved outside the client.

    ``session`` is TOP's seller session; ``access_token`` is what PDD
    and Douyin hand out over OAuth.  Neither is ever logged.
    """

    app_key: str
    app_secret: str = field(repr=False)
    session: str | None = field(default=None, repr=False)
    access_token: str | None = field(default=None, repr=False)
    extra: Mapping[str, str] = field(default_factory=dict, repr=False)

    def masked(self) -> dict[str, str]:
        """Return every field with its secret replaced by a mask."""
        out = {'app_key': mask(self.app_key)}
        if self.session:
            out['session'] = mask(self.session)
        if self.access_token:
            out['access_token'] = mask(self.access_token)
        out['app_secret'] = mask(self.app_secret)
        return out

    def __repr__(self) -> str:
        sep = ', '
        body = sep.join(f'{k}={v}' for k, v in self.masked().items())
        return f'Credentials({body})'


@dataclass(frozen=True)
class CategoryNode:
    """One node of a platform's category tree."""

    cat_id: str
    name: str
    parent_id: str = '0'
    is_leaf: bool = False


@dataclass(frozen=True)
class PropOption:
    """A category property (``vid`` unset) or one of its values."""

    pid: str
    name: str = ''
    vid: str | None = None
    value: str | None = None
    is_sale: bool = False
    is_required: bool = False


@dataclass(frozen=True)
class PropValue:
    """A chosen ``pid:vid`` pair plus the label the seller picked."""

    pid: str
    vid: str
    name: str | None = None


@dataclass(frozen=True)
class Sku:
    """One sellable variant of the normalised payload."""

    props: Sequence[PropValue] = ()
    price: str | None = None
    stock: int | None = None
    outer_id: str | None = None
    image: str | None = None
    barcode: str | None = None


@dataclass(frozen=True)
class PublishPayload:
    """Platform-neutral product, the input every ``publish`` takes."""

    title: str
    category_id: str
    price: str
    stock: int
    desc: str = ''
    props: Sequence[PropValue] = ()
    skus: Sequence[Sku] = ()
    images: Sequence[str] = ()
    location_state: str | None = None
    location_city: str | None = None
    approve_status: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PublishResult:
    """What a publish attempt produced, including what it could not do.

    ``unsupported`` lists payload fields this platform's documented API
    has no home for; nothing is guessed to fill them.  ``warnings``
    marks a shape that is documented but not yet confirmed live.
    """

    platform: str
    item_id: str
    request: Mapping[str, Any] = field(default_factory=dict)
    response: Mapping[str, Any] = field(default_factory=dict)
    unsupported: Sequence[str] = ()
    warnings: Sequence[str] = ()


@runtime_checkable
class Response(Protocol):
    """The slice of ``httpx.Response`` the adapters read."""

    status_code: int
    text: str

    def json(self) -> Any: ...


@runtime_checkable
class Transport(Protocol):
    """``httpx.AsyncClient``-shaped seam, injected so tests never dial out."""

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
        json: Any = None,
        files: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> Response: ...


def price_to_cents(price: str | Decimal) -> int:
    """Turn a yuan string into the integer cents PDD and Douyin expect."""
    amount = price if isinstance(price, Decimal) else Decimal(str(price))
    cents = amount * 100
    if cents != cents.to_integral_value():
        raise ValueError(f'价格最多两位小数: {price}')
    value = int(cents)
    if value < 0:
        raise ValueError(f'价格不能为负: {price}')
    return value
