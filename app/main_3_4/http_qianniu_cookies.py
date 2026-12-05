"""Cookie extraction, mtop-token renewal, and the HTTP writeback contract factory."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import logging
import time
from typing import Any

from app.main_3_4.http_mtop import (
    SESSION_NAMES,
    MtopErrorKind,
)
from app.main_3_4.http_qianniu_transport import HttpQianniuWritebackTransport
from app.main_3_4.http_qianniu_types import QianniuHttpError
from app.main_3_4.writeback import WritebackContract

# Keep the pre-split logger name so ops filters on
# app.main_3_4.http_qianniu keep matching these cookie/contract logs.
logger = logging.getLogger('app.main_3_4.http_qianniu')


def _extract_http_cookies(
    records: Iterable[Mapping[str, Any]], *, now: float | None = None
) -> dict[str, str]:
    current = time.time() if now is None else now
    jar: dict[str, str] = {}
    for record in records:
        domain = str(record.get('domain') or '').lower()
        name = record.get('name')
        value = record.get('value')
        expires = record.get('expires', -1)
        partition = record.get('partitionKey')
        # A partitioned cookie (Chrome's ``partitionKey`` origin string) still
        # authenticates the request that carries it; only an *opaque* partition
        # is unusable outside the browser. Taobao's ``_m_h5_tk`` mtop token
        # ships partitioned, so filtering on any partitionKey at all silently
        # dropped the token this channel needs.
        if isinstance(partition, dict) and record.get('partitionKeyOpaque'):
            continue
        if (
            domain not in ('.taobao.com', 'taobao.com')
            or record.get('path') != '/'
            or not isinstance(name, str)
            or not name
            or not isinstance(value, str)
            or not value
            or (
                isinstance(expires, (int, float))
                and expires > 0
                and expires <= current
            )
        ):
            continue
        jar[name] = value
    return jar


def _has_required_http_cookies(jar: Mapping[str, str]) -> bool:
    return all(bool(jar.get(name)) for name in SESSION_NAMES)


def _with_expired_mtop_tokens(
    jar: dict[str, str], records: Iterable[Mapping[str, Any]]
) -> dict[str, str]:
    if jar.get('cookie2') and not _has_required_http_cookies(jar):
        retained = _extract_http_cookies(records, now=0)
        for name in ('_m_h5_tk', '_m_h5_tk_enc'):
            if retained.get(name):
                jar.setdefault(name, retained[name])
    return jar


def http_contract(store: Any, platform: str, manager: Any) -> WritebackContract:
    source_fn = getattr(manager, 'active_session_source', None)

    def managed_context() -> Any:
        if not callable(source_fn) or source_fn(store.id) != 'managed':
            return None
        get_context = getattr(manager, 'get_context', None)
        context = get_context(store.id) if callable(get_context) else None
        if context is not None:
            return context
        get_browser = getattr(manager, 'get_browser', None)
        browser = get_browser(store.id) if callable(get_browser) else None
        contexts = getattr(browser, 'contexts', None) or ()
        return contexts[0] if contexts else None

    async def live_cookies(context: Any) -> list[dict[str, Any]]:
        try:
            return await context.cookies() if context is not None else []
        except Exception:
            return []

    async def cookies() -> Mapping[str, str]:
        # Resolve the bootstrap through the facade so tests can monkeypatch it
        # at its original ``http_qianniu`` namespace.
        from app.browser import cookie_vault, taobao_auth  # noqa: PLC0415
        from app.browser.chrome import PROFILES_DIR  # noqa: PLC0415
        from app.browser.wrapper import store_slug  # noqa: PLC0415
        from app.main_3_4 import http_qianniu as _qn  # noqa: PLC0415

        external = getattr(manager, 'is_external_session', None)
        if (
            getattr(store, 'external_cdp_port', None)
            or (callable(external) and external(store.id))
            or (callable(source_fn) and source_fn(store.id) == 'external')
        ):
            return {}
        spec = taobao_auth.platform_of(platform, 'seller')
        if spec is None:
            return {}
        vault = cookie_vault.CookieVault(PROFILES_DIR)
        profile = PROFILES_DIR / store_slug(store.name, store.id)
        vault_errors = (ValueError, cookie_vault.VaultUnavailableError)

        async def from_live() -> dict[str, str]:
            context = managed_context()
            records = await live_cookies(context)
            jar = _extract_http_cookies(records)
            if not jar.get('cookie2'):
                page = await page_for_upload()
                records = await live_cookies(getattr(page, 'context', None))
                refreshed = _extract_http_cookies(records)
                if not refreshed.get('cookie2'):
                    return jar
                jar = refreshed
            if _has_required_http_cookies(jar):
                try:
                    await vault.save(profile, spec, records)
                except vault_errors:
                    pass
            return _with_expired_mtop_tokens(jar, records)

        live = await from_live()
        if _has_required_http_cookies(live):
            return live
        try:
            records = await vault.load(profile, spec)
        except vault_errors:
            records = []
        backup = _with_expired_mtop_tokens(
            _extract_http_cookies(records), records
        )
        jar = live if live.get('cookie2') else backup
        if live.get('cookie2') and live.get('cookie2') == backup.get('cookie2'):
            for name in ('_m_h5_tk', '_m_h5_tk_enc'):
                if backup.get(name):
                    jar.setdefault(name, backup[name])
        if jar.get('cookie2') and not _has_required_http_cookies(jar):
            probe = await _qn.bootstrap_mtop_tokens(jar)
            if (
                probe is not None
                and probe.error_kind is MtopErrorKind.HUMAN_REQUIRED
            ):
                raise QianniuHttpError(
                    probe.error, probe.error_kind, punish_url=probe.punish_url
                )
        return jar

    async def page_for_upload() -> Any:
        """Return a logged-in page whose JS context carries the browser fingerprint.

        The raw-HTTPS upload is answered with ``RGV587`` (``FAIL_SYS_USER_VALIDATE``)
        because a bare HTTP client has no fingerprint, TLS profile, or page
        origin. Issuing the identical multipart POST from the bound page's own
        context is accepted, so the transport uploads there when a managed
        browser is live and falls back to ``upload_image`` otherwise.
        """
        context = managed_context()
        if context is None:
            logger.info(
                'HTTP upload falls back: managed browser has no context'
            )
            return None
        pages = list(getattr(context, 'pages', None) or ())
        # Prefer a seller-center tab: the upload must run on a taobao.com
        # origin so the request carries that origin's cookies and fingerprint.
        # Never navigate an existing tab the user may be working in; when no
        # Taobao/Tmall tab is open, open a fresh one on the Qianniu home page.
        for page in pages:
            url = str(getattr(page, 'url', '') or '')
            if 'myseller.taobao.com' in url or 'qn.taobao.com' in url:
                return page
        for page in pages:
            url = str(getattr(page, 'url', '') or '')
            if '.taobao.com' in url or '.tmall.com' in url:
                return page
        try:
            page = await context.new_page()
            await page.goto(
                'https://myseller.taobao.com/home.htm',
                wait_until='domcontentloaded',
                timeout=45000,
            )
            return page
        except Exception:
            logger.info(
                'HTTP upload falls back: no taobao tab and a fresh one could '
                'not be opened'
            )
            return None

    return WritebackContract(
        channel='http',
        http_transport=HttpQianniuWritebackTransport(
            cookies, page_provider=page_for_upload
        ),
    )
