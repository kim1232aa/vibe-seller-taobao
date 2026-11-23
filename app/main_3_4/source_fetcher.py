"""SSRF-safe HTTP source image fetcher for the 3:4 workbench."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import ipaddress
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.main_3_4.qianniu_spec import VERIFIED_MODAL_MAX_BYTES
from app.vision_magpie import MAGPIE_USER_AGENT

DEFAULT_FETCH_TIMEOUT_S = 20.0
DEFAULT_MAX_FETCH_BYTES = VERIFIED_MODAL_MAX_BYTES
DEFAULT_MAX_REDIRECTS = 5
_ALLOWED_SCHEMES = frozenset({'http', 'https'})
_BLOCKED_HOSTNAMES = frozenset({'localhost', 'ip6-localhost', 'ip6-loopback'})
_BLOCKED_CONTENT_PREFIXES = ('text/', 'application/json', 'application/xml')

HostResolver = Callable[[str], Awaitable[list[str]]]


class UnsafeSourceUrlError(ValueError):
    """Raised when a source URL violates SSRF or protocol guards."""


class SourceFetchError(RuntimeError):
    """Raised when downloading a validated source image URL fails."""


def _is_unsafe_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(ip, 'ipv4_mapped', None)
    if mapped is not None and _is_unsafe_ip(mapped):
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _check_hostname_lexical(
    host: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    lowered = host.rstrip('.').lower()
    if (
        not lowered
        or lowered in _BLOCKED_HOSTNAMES
        or lowered.endswith(('.localhost', '.local', '.internal'))
    ):
        raise UnsafeSourceUrlError(f'Blocked local/internal host: {host!r}')
    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        return None
    if _is_unsafe_ip(ip):
        raise UnsafeSourceUrlError(
            f'Blocked private/non-public IP address: {host!r}'
        )
    return ip


def _resolve_ips_sync(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ips.append(str(sockaddr[0]).split('%', 1)[0])
    return ips


async def _default_resolver(host: str) -> list[str]:
    return await asyncio.to_thread(_resolve_ips_sync, host)


async def validate_source_image_url(
    url: str,
    *,
    resolver: HostResolver | None = None,
) -> str:
    """Validate *url* as public HTTP(S) and reject SSRF targets."""
    raw = (url or '').strip()
    if not raw:
        raise UnsafeSourceUrlError('Source image URL cannot be blank')
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        raise UnsafeSourceUrlError('Invalid characters in source image URL')

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise UnsafeSourceUrlError(
            f'Unsupported source URL scheme {parts.scheme!r}; '
            'only http/https are allowed'
        )
    host = parts.hostname or ''
    if not host or not parts.netloc:
        raise UnsafeSourceUrlError('Source image URL missing host')

    literal_ip = _check_hostname_lexical(host)
    if literal_ip is not None:
        return raw

    resolve_fn = resolver or _default_resolver
    try:
        ips = await resolve_fn(host)
    except OSError as exc:
        raise UnsafeSourceUrlError(
            f'Failed to resolve source host {host!r}: {exc}'
        ) from exc
    if not ips:
        raise UnsafeSourceUrlError(f'No DNS addresses for source host {host!r}')
    for ip_str in ips:
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError as exc:
            raise UnsafeSourceUrlError(
                f'Invalid resolved IP {ip_str!r} for host {host!r}'
            ) from exc
        if _is_unsafe_ip(ip_obj):
            raise UnsafeSourceUrlError(
                f'Source host {host!r} resolved to blocked IP {ip_str!r}'
            )
    return raw


class HttpSourceImageFetcher:
    """Lazy-client ``httpx`` source fetcher enforcing SSRF, timeout, and cap."""

    def __init__(
        self,
        *,
        timeout_s: float = DEFAULT_FETCH_TIMEOUT_S,
        max_bytes: int = DEFAULT_MAX_FETCH_BYTES,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        user_agent: str = MAGPIE_USER_AGENT,
        client_factory: Callable[..., Any] | None = None,
        resolver: HostResolver | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError(f'timeout_s must be > 0; got {timeout_s}')
        if max_bytes <= 0:
            raise ValueError(f'max_bytes must be > 0; got {max_bytes}')
        if max_redirects < 0:
            raise ValueError(f'max_redirects must be >= 0; got {max_redirects}')
        self.timeout_s = timeout_s
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.user_agent = user_agent
        self._client_factory = client_factory
        self._resolver = resolver

    def _build_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory(
                timeout=self.timeout_s,
                follow_redirects=False,
            )
        return httpx.AsyncClient(
            timeout=self.timeout_s,
            follow_redirects=False,
        )

    def _validate_headers(self, headers: Any) -> None:
        raw_len = headers.get('content-length')
        if raw_len is not None:
            try:
                if int(raw_len) > self.max_bytes:
                    raise SourceFetchError(
                        f'Source image exceeds {self.max_bytes} byte limit'
                    )
            except ValueError:
                pass
        ctype = (headers.get('content-type') or '').split(';', 1)[0].strip()
        if ctype and ctype.lower().startswith(_BLOCKED_CONTENT_PREFIXES):
            raise SourceFetchError(
                f'Unexpected non-image Content-Type: {ctype!r}'
            )

    async def _read_bounded_stream(self, resp: Any) -> bytes:
        buf = bytearray()
        async for chunk in resp.aiter_bytes():
            buf.extend(chunk)
            if len(buf) > self.max_bytes:
                raise SourceFetchError(
                    f'Source image exceeded {self.max_bytes} byte limit'
                )
        data = bytes(buf)
        if not data:
            raise SourceFetchError('Source image response body is empty')
        return data

    async def _fetch_once(
        self, client: Any, url: str
    ) -> tuple[str | None, bytes]:
        headers = {'User-Agent': self.user_agent}
        if hasattr(client, 'stream') and callable(client.stream):
            async with client.stream('GET', url, headers=headers) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get('location')
                    if not loc:
                        raise SourceFetchError(
                            f'Redirect {resp.status_code} missing Location'
                        )
                    return urljoin(url, loc), b''
                if resp.status_code != 200:
                    raise SourceFetchError(
                        f'Source image HTTP {resp.status_code}'
                    )
                self._validate_headers(resp.headers)
                return None, await self._read_bounded_stream(resp)

        resp = await client.get(url, headers=headers)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get('location')
            if not loc:
                raise SourceFetchError(
                    f'Redirect {resp.status_code} missing Location'
                )
            return urljoin(url, loc), b''
        if resp.status_code != 200:
            raise SourceFetchError(f'Source image HTTP {resp.status_code}')
        self._validate_headers(resp.headers)
        data = bytes(resp.content)
        if len(data) > self.max_bytes:
            raise SourceFetchError(
                f'Source image exceeds {self.max_bytes} byte limit'
            )
        if not data:
            raise SourceFetchError('Source image response body is empty')
        return None, data

    async def fetch(self, url: str) -> bytes:
        """Download image bytes from a validated public HTTP(S) *url*."""
        current = await validate_source_image_url(url, resolver=self._resolver)
        async with self._build_client() as client:
            for _ in range(self.max_redirects + 1):
                redirect_url, data = await self._fetch_once(client, current)
                if redirect_url is None:
                    return data
                current = await validate_source_image_url(
                    redirect_url, resolver=self._resolver
                )
        raise SourceFetchError(
            f'Exceeded max redirects ({self.max_redirects}) fetching image'
        )
