"""Presigned video transfer and bounded polling; private codecs are injected."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
import hashlib
import math
from pathlib import Path
from typing import Literal, Protocol

import aiohttp
from aiohttp.typedefs import StrOrURL

from app.taobao_publish.upload import http_origin


class SlicePolicy(Protocol):
    """Structural view of M6's VideoUploadPolicy (no runtime import)."""

    @property
    def slice_size(self) -> int: ...

    @property
    def slice_num(self) -> int: ...

    @property
    def concurrent_slice_num(self) -> int: ...

    @property
    def slice_retry_count(self) -> int: ...

    @property
    def support_second_transfer(self) -> bool: ...

    @property
    def syn_compute_md5(self) -> bool: ...


@dataclass(frozen=True)
class VideoEndpointConfig:
    init_url: str | None = field(default=None, repr=False)
    second_upload_url: str | None = field(default=None, repr=False)
    query_url: str | None = field(default=None, repr=False)
    finalize_url: str | None = field(default=None, repr=False)
    slice_origins: frozenset[str] = frozenset()


@dataclass(frozen=True)
class VideoSource:
    name: str
    size: int


@dataclass(frozen=True)
class PresignedPart:
    part_number: int
    url: str = field(repr=False)


@dataclass(frozen=True)
class VideoInit:
    upload_id: str = field(repr=False)
    file_id: str
    public_key: str = field(repr=False)
    request_id: str
    upload_url_list: tuple[PresignedPart, ...]
    policy: SlicePolicy


@dataclass(frozen=True)
class SecondUpload:
    file_id: str
    second_upload: bool
    oss_url: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class VideoQuery:
    status: str | int | None
    play_url: str | None = field(default=None, repr=False)
    snapshot: str | None = field(default=None, repr=False)
    aspect_ratio: float | None = None
    has_music_risk: bool | None = None
    operate_security_status: str | int | None = None
    reason_of_untrans: str | None = field(default=None, repr=False)


class VideoState(StrEnum):
    AWAITING_FINALIZE = 'awaiting_finalize'
    SLICE_FAILED = 'slice_failed'
    ALREADY_UPLOADED = 'already_uploaded'
    PENDING = 'pending'
    PROCESSING = 'processing'
    READY = 'ready'
    FAILED = 'failed'
    REJECTED = 'rejected'
    UNKNOWN = 'unknown'
    POLL_LIMIT = 'poll_limit'


SecurityState = Literal['approved', 'pending', 'rejected', 'unknown']


@dataclass(frozen=True)
class VideoStatusMapping:
    """Only the supplied provider-code mappings determine query transitions."""

    transcode: Mapping[str | int, VideoState]
    security: Mapping[str | int, SecurityState]


class VideoQueryWire(Protocol):
    async def query(self, url: str, file_id: str) -> VideoQuery: ...


class VideoWire(VideoQueryWire, Protocol):
    async def init(self, url: str, source: VideoSource) -> VideoInit: ...

    async def second_upload(
        self,
        url: str,
        init: VideoInit,
        digest: asyncio.Future[str],
    ) -> SecondUpload:
        """Await digest before sending a lookup; the digest is not a signature."""
        ...


@dataclass(frozen=True)
class Slice:
    part_number: int
    url: str = field(repr=False)
    offset: int
    size: int


@dataclass(frozen=True)
class PutReceipt:
    status_code: int
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    already_uploaded: bool = False


@dataclass(frozen=True)
class SliceAttempt:
    part_number: int
    attempt: int
    status_code: int | None


@dataclass(frozen=True)
class UploadedPart:
    part_number: int
    receipt: PutReceipt


@dataclass(frozen=True)
class VideoPoll:
    state: VideoState
    query: VideoQuery


@dataclass(frozen=True)
class VideoUploadResult:
    state: VideoState
    file_id: str
    second_upload_hit: bool = False
    oss_url: str | None = field(default=None, repr=False)
    init: VideoInit | None = field(default=None, repr=False)
    parts: tuple[UploadedPart, ...] = ()
    attempts: tuple[SliceAttempt, ...] = ()
    polls: tuple[VideoPoll, ...] = ()

    @property
    def query(self) -> VideoQuery | None:
        return self.polls[-1].query if self.polls else None


Finalize = Callable[
    [str | None, VideoInit, tuple[UploadedPart, ...]], Awaitable[None]
]
SlicePut = Callable[[str, bytes], Awaitable[PutReceipt]]


class AiohttpSlicePut:
    """Use a separate stateless session; never send seller credentials to OSS.

    The caller supplies url_for_put to preserve the exact signed URL encoding
    supported by its transport, rather than reconstructing any query fields.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        url_for_put: Callable[[str], StrOrURL],
        is_already_uploaded: Callable[[aiohttp.ClientResponse], Awaitable[bool]]
        | None = None,
    ) -> None:
        if (
            not isinstance(session.cookie_jar, aiohttp.DummyCookieJar)
            or session.auth is not None
            or session.trust_env
            or {'authorization', 'cookie', 'proxy-authorization'}
            & {name.lower() for name in session.headers}
        ):
            raise ValueError(
                'Use a stateless aiohttp session for presigned PUTs'
            )
        self._session = session
        self._url_for_put = url_for_put
        self._is_already_uploaded = is_already_uploaded

    async def __call__(self, url: str, data: bytes) -> PutReceipt:
        async with self._session.put(
            self._url_for_put(url),
            data=data,
            allow_redirects=False,
            raise_for_status=False,
        ) as response:
            already = False
            if (
                self._is_already_uploaded is not None
                and not 200 <= response.status < 300
            ):
                already = await self._is_already_uploaded(response)
            return PutReceipt(
                response.status, tuple(response.headers.items()), already
            )


def plan_slices(size: int, init: VideoInit) -> tuple[Slice, ...]:
    """Use the policy size/count and require contiguous 0- or 1-based parts."""
    policy = init.policy
    if (
        size <= 0
        or policy.slice_size <= 0
        or policy.concurrent_slice_num <= 0
        or policy.slice_retry_count < 0
    ):
        raise ValueError('Invalid source size or video slice policy')
    count = (size + policy.slice_size - 1) // policy.slice_size
    if count != policy.slice_num or len(init.upload_url_list) != count:
        raise ValueError(
            'slice_num and presigned URL count must match source size'
        )
    if any(type(part.part_number) is not int for part in init.upload_url_list):
        raise ValueError('Presigned part numbers must be integers')
    ordered = sorted(init.upload_url_list, key=lambda part: part.part_number)
    base = ordered[0].part_number
    if base not in (0, 1) or any(
        part.part_number != base + index for index, part in enumerate(ordered)
    ):
        raise ValueError('Presigned part numbers must be unique and contiguous')
    return tuple(
        Slice(
            part.part_number,
            part.url,
            offset,
            min(policy.slice_size, size - offset),
        )
        for index, part in enumerate(ordered)
        for offset in (index * policy.slice_size,)
    )


def _read_slice(path: Path, part: Slice) -> bytes:
    with path.open('rb') as stream:
        stream.seek(part.offset)
        data = stream.read(part.size)
    if len(data) != part.size:
        raise OSError('Video source changed during upload')
    return data


def _md5(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(
            stream,
            lambda: hashlib.md5(usedforsecurity=False),
        ).hexdigest()


def _endpoint(url: str | None, field_name: str) -> str:
    if not url:
        raise ValueError(f'Configure {field_name} for video upload')
    http_origin(url)
    return url


async def _send_parts(
    path: Path,
    slices: tuple[Slice, ...],
    policy: SlicePolicy,
    put: SlicePut,
) -> tuple[VideoState, tuple[UploadedPart, ...], tuple[SliceAttempt, ...]]:
    remaining = iter(slices)
    completed: dict[int, UploadedPart] = {}
    attempts = []
    stopped = False
    already_uploaded = False

    async def worker() -> None:
        nonlocal stopped, already_uploaded
        while not stopped and (part := next(remaining, None)) is not None:
            try:
                data = await asyncio.to_thread(_read_slice, path, part)
            except OSError:
                stopped = True
                return
            for attempt in range(1, policy.slice_retry_count + 2):
                if stopped:
                    return
                receipt = None
                try:
                    receipt = await put(part.url, data)
                except (aiohttp.ClientError, OSError):
                    pass
                status = receipt.status_code if receipt is not None else None
                attempts.append(SliceAttempt(part.part_number, attempt, status))
                if receipt is not None and receipt.already_uploaded:
                    already_uploaded = stopped = True
                    return
                if status is not None and 200 <= status < 300:
                    completed[part.part_number] = UploadedPart(
                        part.part_number, receipt
                    )
                    break
            else:
                stopped = True
                return

    async with asyncio.TaskGroup() as tasks:
        for _ in range(min(len(slices), policy.concurrent_slice_num)):
            tasks.create_task(worker())
    if already_uploaded:
        state = VideoState.ALREADY_UPLOADED
    elif len(completed) != len(slices):
        state = VideoState.SLICE_FAILED
    else:
        state = VideoState.AWAITING_FINALIZE
    return (
        state,
        tuple(completed[n] for n in sorted(completed)),
        tuple(sorted(attempts, key=lambda a: (a.part_number, a.attempt))),
    )


def _poll_state(query: VideoQuery, mapping: VideoStatusMapping) -> VideoState:
    security = mapping.security.get(query.operate_security_status, 'unknown')
    if query.has_music_risk is True or security == 'rejected':
        return VideoState.REJECTED
    state = mapping.transcode.get(query.status, VideoState.UNKNOWN)
    if state in (VideoState.PENDING, VideoState.PROCESSING, VideoState.FAILED):
        return state
    if state == VideoState.READY:
        if security == 'pending':
            return VideoState.PROCESSING
        if (
            security == 'approved'
            and query.has_music_risk is False
            and query.play_url
        ):
            return VideoState.READY
    return VideoState.UNKNOWN


def _check_poll_budget(max_polls: int, interval: float) -> None:
    if max_polls <= 0 or not math.isfinite(interval) or interval < 0:
        raise ValueError(
            'Configure a positive max_polls and nonnegative interval'
        )


async def poll_video(
    file_id: str,
    *,
    endpoint: str,
    wire: VideoQueryWire,
    status_mapping: VideoStatusMapping,
    max_polls: int = 20,
    interval: float = 1,
    wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> VideoUploadResult:
    """Fail closed on unmapped codes; a completed transfer is not a ready video."""
    _check_poll_budget(max_polls, interval)
    _endpoint(endpoint, 'query_url')
    polls = []
    for index in range(max_polls):
        query = await wire.query(endpoint, file_id)
        state = _poll_state(query, status_mapping)
        polls.append(VideoPoll(state, query))
        if state not in (VideoState.PENDING, VideoState.PROCESSING):
            return VideoUploadResult(state, file_id, polls=tuple(polls))
        if index + 1 < max_polls:
            await wait(interval)
    return VideoUploadResult(VideoState.POLL_LIMIT, file_id, polls=tuple(polls))


async def _try_second_upload(
    path: Path,
    init: VideoInit,
    endpoint: str,
    wire: VideoWire,
) -> SecondUpload:
    # The exact flag semantics are unverified. This interprets "synchronous"
    # as a digest ready at adapter entry, not blocking the application loop.
    async with asyncio.TaskGroup() as tasks:
        digest = tasks.create_task(asyncio.to_thread(_md5, path))
        if init.policy.syn_compute_md5:
            await digest
        result = await wire.second_upload(endpoint, init, digest)
    return result


async def upload_video(
    path: Path,
    *,
    endpoints: VideoEndpointConfig,
    wire: VideoWire,
    put: SlicePut,
    status_mapping: VideoStatusMapping,
    finalize: Finalize | None = None,
    max_polls: int = 20,
    interval: float = 1,
    wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> VideoUploadResult:
    """Init, transfer (or dedupe), finalize only via an adapter, then poll.

    The report's reconstructed order is ambiguous and unverified; the MD5
    lookup here runs before PUT so a confirmed hit actually skips the bytes.
    A supplied finalizer may accept None if its verified flow has no endpoint.
    """
    init_url = _endpoint(endpoints.init_url, 'init_url')
    query_url = _endpoint(endpoints.query_url, 'query_url')
    _check_poll_budget(max_polls, interval)
    if endpoints.finalize_url is not None:
        _endpoint(endpoints.finalize_url, 'finalize_url')
    size = (await asyncio.to_thread(path.stat)).st_size
    if size <= 0:
        raise ValueError('Provide a nonempty video')
    init = await wire.init(init_url, VideoSource(path.name, size))
    if not init.upload_id or not init.file_id:
        raise ValueError('Video init must return upload_id and file_id')
    if init.policy.support_second_transfer:
        second_url = _endpoint(endpoints.second_upload_url, 'second_upload_url')
        second = await _try_second_upload(path, init, second_url, wire)
        if second.second_upload:
            if not second.file_id or not second.oss_url:
                raise ValueError(
                    'Second-upload hit must include file_id and oss_url'
                )
            settled = await poll_video(
                second.file_id,
                endpoint=query_url,
                wire=wire,
                status_mapping=status_mapping,
                max_polls=max_polls,
                interval=interval,
                wait=wait,
            )
            return replace(
                settled,
                second_upload_hit=True,
                oss_url=second.oss_url,
                init=init,
            )
    slices = plan_slices(size, init)
    if not endpoints.slice_origins:
        raise ValueError('Configure slice_origins for presigned PUTs')
    origins = {http_origin(url) for url in endpoints.slice_origins}
    if any(http_origin(part.url) not in origins for part in slices):
        raise ValueError(
            'Presigned URL is outside the configured slice origins'
        )
    state, parts, attempts = await _send_parts(path, slices, init.policy, put)
    if state != VideoState.AWAITING_FINALIZE or finalize is None:
        return VideoUploadResult(
            state, init.file_id, init=init, parts=parts, attempts=attempts
        )
    await finalize(endpoints.finalize_url, init, parts)
    settled = await poll_video(
        init.file_id,
        endpoint=query_url,
        wire=wire,
        status_mapping=status_mapping,
        max_polls=max_polls,
        interval=interval,
        wait=wait,
    )
    return replace(settled, init=init, parts=parts, attempts=attempts)
