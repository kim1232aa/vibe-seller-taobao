"""Best-effort local logs at the gateway request boundary."""

import asyncio
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
import re
import time
from urllib.parse import urlsplit

import httpx

from app import request_log_repository
from app.models.request_log import RequestLog

logger = logging.getLogger(__name__)

_MAX_PENDING = 256
_MAX_SUMMARY_CHARS = 1000
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}\Z')
_SECRET_SHAPE = re.compile(
    r'(?:^|[/.:])(?:sk-|vst_|AIza|gh[pousr]_|eyJ)', re.IGNORECASE
)
_SIZE = re.compile(r'(?:auto|[1-9]\d{0,4}[x:][1-9]\d{0,4}|[124][Kk])\Z')
_GATEWAY_ID: ContextVar[str] = ContextVar('request_log_gateway', default='')
_HTTP_ERRORS = {
    400: 'bad_request',
    401: 'authentication',
    402: 'quota',
    403: 'authentication',
    404: 'unsupported',
    408: 'timeout',
    413: 'payload_too_large',
    415: 'unsupported',
    422: 'bad_request',
    429: 'rate_limited',
    504: 'timeout',
}


@dataclass
class _Writer:
    pending: deque[RequestLog] = field(default_factory=deque)
    task: asyncio.Task[None] | None = None
    warned: bool = False


_writers: dict[asyncio.AbstractEventLoop, _Writer] = {}
_account_event_loop: asyncio.AbstractEventLoop | None = None


async def _write_rows(
    loop: asyncio.AbstractEventLoop, writer: _Writer
) -> None:
    try:
        while writer.pending:
            row = writer.pending.popleft()
            try:
                # app.database imports app.ai, which reaches back into the
                # modules that log gateway calls, the MCP server among them.
                from app import database  # noqa: PLC0415

                async with database.async_session() as db:
                    await request_log_repository.add_call(db, row)
            except Exception:
                logger.warning('Could not write gateway request log')
    finally:
        _writers.pop(loop, None)


def _enqueue(row: RequestLog) -> None:
    loop = asyncio.get_running_loop()
    writer = _writers.get(loop)
    if writer is not None:
        if len(writer.pending) >= _MAX_PENDING:
            if not writer.warned:
                logger.warning('Gateway request log queue is full')
                writer.warned = True
            return
        writer.pending.append(row)
        return
    writer = _Writer(deque([row]))
    _writers[loop] = writer
    work = _write_rows(loop, writer)
    try:
        writer.task = loop.create_task(work)
    except Exception:
        work.close()
        _writers.pop(loop, None)
        raise


async def drain_pending_calls() -> None:
    await asyncio.sleep(0)
    writer = _writers.get(asyncio.get_running_loop())
    if writer is not None and writer.task is not None:
        await writer.task


@contextmanager
def account_writer_scope() -> Generator[None, None, None]:
    global _account_event_loop
    previous = _account_event_loop
    _account_event_loop = asyncio.get_running_loop()
    try:
        yield
    finally:
        _account_event_loop = previous


@contextmanager
def gateway_scope(gateway_id: str) -> Generator[None, None, None]:
    token = _GATEWAY_ID.set(gateway_id)
    try:
        yield
    finally:
        _GATEWAY_ID.reset(token)


def _enqueue_account(row: RequestLog) -> None:
    try:
        _enqueue(row)
    except Exception:
        logger.warning('Could not prepare account request log')


def _masked_email(value: str) -> str:
    local, separator, domain = value.strip().partition('@')
    if (
        not separator or not local or not domain or '@' in domain
        or not local[0].isalnum() or not domain[0].isalnum()
    ):
        return '[redacted]' if value else ''
    _, dot, suffix = domain.rpartition('.')
    tld = f'.{suffix}' if dot and suffix in {'com', 'cn', 'net', 'org'} else ''
    return f'{local[0]}***@{domain[0]}***{tld}'


def record_account_event(
    *, account_id: str, email: str, account_type: str, account_status: str,
    quota: int | None, operation: str, failed: bool = False,
    error_summary: str | None = None,
    loop: asyncio.AbstractEventLoop | None = None,
) -> None:
    try:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        target = current_loop or _account_event_loop or loop
        if target is None or not target.is_running():
            return
        row = RequestLog(
            kind='account', started_at_ms=time.time_ns() // 1_000_000,
            duration_ms=0, gateway='chatgpt-pool', model='',
            operation=operation, status='failed' if failed else 'success',
            http_status=None, error_summary=error_summary,
            request_summary={
                'account_id': account_id,
                'account_email': _masked_email(email),
                'account_type': account_type if account_type in {
                    'free', 'Plus', 'Pro', 'ProLite', 'Team', 'Enterprise',
                } else 'other',
                'account_status': account_status if account_status in {
                    '正常', '限流', '异常', '禁用', '待刷新',
                } else 'other',
                'quota': max(0, quota) if quota is not None else None,
            },
        )
        if current_loop is target:
            _enqueue_account(row)
        else:
            target.call_soon_threadsafe(_enqueue_account, row)
    except Exception:
        logger.warning('Could not prepare account request log')


def _safe_identifier(value: str, credential: str | None) -> str:
    if (
        (credential and credential.casefold() in value.casefold())
        or not _IDENTIFIER.fullmatch(value)
        or _SECRET_SHAPE.search(value)
    ):
        return '[redacted]'
    return value


def _gateway_name(base_url: str, credential: str | None) -> str:
    name = _GATEWAY_ID.get()
    if not name:
        # A URL may contain credentials outside its host as well.
        url = urlsplit(base_url)
        name = url.hostname or ''
        if url.port is not None:
            name = f'{name}:{url.port}'
    return _safe_identifier(name, credential)


def _error_code(status: int | None, error: BaseException | None) -> str:
    if isinstance(error, asyncio.CancelledError):
        return 'cancelled'
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return 'timeout'
    if isinstance(error, httpx.RequestError):
        return 'network'
    if status in _HTTP_ERRORS:
        return _HTTP_ERRORS[status]
    if status is not None and status >= 400:
        return 'upstream_http'
    return 'invalid_response' if status is not None else 'call_failed'


@dataclass
class _Call:
    http_status: int | None = None
    failed: bool = False

    def observe(self, response: object) -> None:
        status = getattr(response, 'status_code', None)
        if type(status) is int and 100 <= status <= 599:
            self.http_status = status


@contextmanager
def track_call(
    *, base_url: str, model: str, operation: str, credential: str | None,
    prompt: str = '', reference_count: int = 0, size: str | None = None,
) -> Generator[_Call, None, None]:
    call = _Call()
    started_ns = time.time_ns()
    timer_ns = time.perf_counter_ns()
    error = None
    try:
        yield call
    except (Exception, asyncio.CancelledError) as exc:
        error = exc
        raise
    finally:
        try:
            length = len(prompt)
            http_status = call.http_status
            failed = (
                call.failed or error is not None
                or (http_status is not None and http_status >= 400)
            )
            _enqueue(RequestLog(
                kind='call',
                started_at_ms=started_ns // 1_000_000,
                duration_ms=(time.perf_counter_ns() - timer_ns) // 1_000_000,
                gateway=_gateway_name(base_url, credential),
                model=_safe_identifier(model, credential),
                operation=operation,
                status='failed' if failed else 'success',
                http_status=http_status,
                error_summary=_error_code(http_status, error) if failed else None,
                request_summary={
                    'prompt_chars': min(length, _MAX_SUMMARY_CHARS),
                    'prompt_truncated': length > _MAX_SUMMARY_CHARS,
                    'reference_count': reference_count,
                    'size': (
                        _safe_identifier(size, credential)
                        if size and _SIZE.fullmatch(size) else None
                    ),
                },
            ))
        except Exception:
            logger.warning('Could not prepare gateway request log')
