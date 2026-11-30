"""Stable outcome vocabulary over the single-attempt MTOP client.

Collection code should not import the MTOP protocol types just to ask
"did it work, and if not, what happened". ``parse_error``,
``missing_session_cookie`` and ``session_expired`` have no separate
recovery on the collection side, so they collapse into ``API_ERROR``;
callers that need the distinction must read the transport layer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.main_3_4.http_mtop import MtopErrorKind, call_mtop

OK = 'ok'
TOKEN_EXPIRED = 'token_expired'
HUMAN_REQUIRED = 'human_required'
NETWORK_ERROR = 'network_error'
API_ERROR = 'api_error'

# Everything not listed maps to API_ERROR, including the MtopErrorKind
# members that only matter to the transport.
_KIND_BY_ERROR = {
    MtopErrorKind.TOKEN_EXPIRED: TOKEN_EXPIRED,
    MtopErrorKind.HUMAN_REQUIRED: HUMAN_REQUIRED,
    MtopErrorKind.NETWORK_ERROR: NETWORK_ERROR,
}


@dataclass(frozen=True)
class MtopResult:
    ok: bool
    kind: str
    data: Any | None
    ret: tuple[str, ...]
    error: str | None


async def call(
    api: str,
    version: str,
    data: Mapping[str, Any],
    cookies: Mapping[str, str],
    *,
    client: httpx.AsyncClient | None = None,
) -> MtopResult:
    """Run one MTOP request and collapse its outcome to a stable kind."""
    try:
        response = await call_mtop(api, version, data, cookies, client=client)
    except Exception as exc:
        # Only the type name: exception text can carry session material.
        return MtopResult(
            ok=False,
            kind=API_ERROR,
            data=None,
            ret=(),
            error=f'MTOP client failure ({type(exc).__name__})',
        )
    if response.ok:
        return MtopResult(
            ok=True,
            kind=OK,
            data=response.data,
            ret=response.ret,
            error=None,
        )
    return MtopResult(
        ok=False,
        kind=_KIND_BY_ERROR.get(response.error_kind, API_ERROR),
        data=None,
        ret=response.ret,
        error=response.error or None,
    )
