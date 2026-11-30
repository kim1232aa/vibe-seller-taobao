"""Playwright CDP page driver for Qianniu ``all_sucai`` scan and writeback.

Playwright is imported lazily inside :func:`_import_async_playwright` so
importing this module never imports ``playwright`` at module load time.
Every operation fails loudly with :class:`CdpDriverError` carrying action
and selector context instead of silently returning empty values.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import json
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from app.config import LOCALHOST
from app.main_3_4.qianniu_spec import ALL_SUCAI_ROUTE_SPEC
from app.main_3_4.scanner import EXPECTED_TD_COUNT
from app.main_3_4.sucai_steps import DEFAULT_DIALOG_TIMEOUT_MS

DEFAULT_CDP_TIMEOUT_MS = DEFAULT_DIALOG_TIMEOUT_MS
DEFAULT_SETTLE_TIMEOUT_MS = 5_000
DEFAULT_POLL_INTERVAL_S = 0.1
_INDEX_TAG_RE = re.compile(r'\b(td|th|tr)\[(\d+)\]')
_SETTLE_EVIDENCE_JS = rf"""(() => {{
  const href = window.location.href || '';
  const body = document.body?.innerText || '';
  const login = href.includes('login.taobao.com')
    || href.includes('loginmyseller.taobao.com')
    || href.includes('login.m.taobao.com')
    || !!document.querySelector('#login, #login-box, .login-box, '
      + '#baxia-dialog-content, #nc_1_wrapper')
    || body.includes('亲，请登录')
    || body.includes('密码登录')
    || body.includes('扫码登录');
  const node = document.querySelector('#icestarkNode');
  if (login || !node) return {{ready: login, login, has_icestark: !!node}};

  const loading = [...node.querySelectorAll('.next-loading-tip')].some(el =>
    el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility === 'visible');
  const totalPattern = /共\s*(\d+)\s*件商品/;
  let pag = null;
  for (const el of node.querySelectorAll(
    '.next-pagination, [class*="pagination"], [class*="total"]')) {{
    pag = (el.innerText || '').match(totalPattern);
    if (pag) break;
  }}
  pag ||= (node.innerText || '').match(totalPattern);
  const params = new URL(href).searchParams;
  const page = Number(params.get('current') || 1);
  const size = Number(params.get('pageSize') || 20);
  const total = pag ? Number(pag[1]) : null;
  const validPage = Number.isSafeInteger(page) && page > 0 &&
    Number.isSafeInteger(size) && size > 0;
  const expected = total !== null && validPage
    ? Math.max(0, Math.min(size, total - (page - 1) * size)) : null;

  const active = [...node.querySelectorAll(
    '.next-pagination-item.next-current, .next-pagination-item[aria-current="page"]'
  )].map(el => Number((el.innerText || '').trim())).find(n => n > 0) || null;
  const rows = [...node.querySelectorAll('table tbody tr')]
    .map(tr => tr.querySelectorAll("td")).filter(tds => tds.length > 0);
  const placeholder = rows.length === 1 && rows[0].length === 1;
  const wrongWidth = rows.some(cells => cells.length !== {EXPECTED_TD_COUNT});
  const ids = new Set();
  for (const cells of rows) {{
    if (cells.length !== {EXPECTED_TD_COUNT}) continue;
    const text = cells[{ALL_SUCAI_ROUTE_SPEC.item_cell_index}].innerText || '';
    const id = text.match(/ID[:：]\s*([A-Za-z0-9_-]+)/);
    if (id) ids.add(id[1]);
  }}
  const empty = total === 0 && rows.length === 0;
  const complete = expected > 0 && rows.length === expected &&
    ids.size === expected;
  return {{
    ready: !loading && validPage && (empty || complete),
    wrong_shape: !loading && total !== null && wrongWidth && !placeholder,
    page, active_page: active, id_signature: [...ids].sort().join(','), placeholder,
    has_icestark: true,
    rows: rows.length,
    cells: rows[0]?.length || 0,
    product_rows: ids.size,
    expected_rows: expected,
    pagination: pag ? pag[0] : '',
    loading,
  }};
}})()"""


def _settle_condition(page: int, previous_signature: str) -> str:
    return f"""() => {{
      const state = {_SETTLE_EVIDENCE_JS};
      const target = state.page === {page} &&
        (state.active_page === null || state.active_page === {page});
      const changed = !{json.dumps(previous_signature)} ||
        state.id_signature !== {json.dumps(previous_signature)};
      return state.login || (target && (state.wrong_shape || (changed && state.ready)));
    }}"""


def _import_async_playwright() -> Any:
    """Lazy-import Playwright so module import stays dependency-light."""
    from playwright.async_api import async_playwright  # noqa: PLC0415

    return async_playwright


def _normalize_selector(selector: str) -> str:
    """Translate 0-based ``td[N]`` spec shorthand to CSS ``:nth-child(N+1)``."""
    return _INDEX_TAG_RE.sub(
        lambda m: f'{m.group(1)}:nth-child({int(m.group(2)) + 1})',
        selector,
    )


def _script_preview(script: str, limit: int = 80) -> str:
    compact = ' '.join(script.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + '...'


class CdpDriverError(RuntimeError):
    """Raised when a CDP browser action fails, preserving selector context."""

    def __init__(
        self,
        action: str,
        selector: str,
        message: str,
        *,
        url: str | None = None,
        scope: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.action = action
        self.selector = selector
        self.url = url
        self.scope = scope
        self.cause = cause
        parts = [f'action={action}', f'selector={selector!r}']
        if scope:
            parts.append(f'scope={scope}')
        if url:
            parts.append(f'url={url}')
        super().__init__(f'[{" ".join(parts)}] {message}')


async def _safe_close_call(awaitable_or_fn: Any) -> None:
    if not callable(awaitable_or_fn):
        return
    try:
        await awaitable_or_fn()
    except Exception:
        pass


class CdpSucaiDriver:
    """Playwright-backed CDP driver satisfying ``SucaiPageDriver`` & ``CdpScanDriver``."""

    def __init__(
        self,
        page: Any,
        *,
        browser: Any = None,
        playwright: Any = None,
        owns_browser: bool = False,
        owns_page: bool = False,
        timeout_ms: int = DEFAULT_CDP_TIMEOUT_MS,
        settle_timeout_ms: int = DEFAULT_SETTLE_TIMEOUT_MS,
        row_selector: str = ALL_SUCAI_ROUTE_SPEC.row_selector,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    ) -> None:
        if page is None:
            raise ValueError(
                'A Playwright Page-compatible instance is required'
            )
        if isinstance(timeout_ms, bool) or timeout_ms <= 0:
            raise ValueError(f'timeout_ms must be > 0; got {timeout_ms!r}')
        if isinstance(poll_interval_s, bool) or poll_interval_s <= 0:
            raise ValueError(
                f'poll_interval_s must be > 0; got {poll_interval_s!r}'
            )
        self._page = page
        self._browser = browser
        self._playwright = playwright
        self._owns_browser = owns_browser
        self._owns_page = owns_page
        self._timeout_ms = int(timeout_ms)
        self._settle_timeout_ms = max(0, int(settle_timeout_ms))
        self._row_selector = row_selector
        self._poll_interval_s = float(poll_interval_s)
        self._closed = False
        self._settled_page: int | None = None
        self._settled_signature = ''

    @property
    def page(self) -> Any:
        return self._page

    @classmethod
    async def connect(
        cls,
        cdp_port: int | None = None,
        *,
        host: str = LOCALHOST,
        cdp_url: str | None = None,
        timeout_ms: int = DEFAULT_CDP_TIMEOUT_MS,
        settle_timeout_ms: int = DEFAULT_SETTLE_TIMEOUT_MS,
        row_selector: str = ALL_SUCAI_ROUTE_SPEC.row_selector,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        playwright_factory: Callable[[], Any] | None = None,
    ) -> CdpSucaiDriver:
        """Connect to a running browser over CDP and open an isolated tab."""
        if cdp_url is not None:
            endpoint = str(cdp_url).strip()
            if not endpoint:
                raise CdpDriverError(
                    'connect', repr(cdp_url), 'CDP endpoint URL cannot be blank'
                )
        else:
            if (
                isinstance(cdp_port, bool)
                or not isinstance(cdp_port, int)
                or not 1 <= cdp_port <= 65535
            ):
                raise CdpDriverError(
                    'connect',
                    f'cdp_port={cdp_port!r}',
                    f'Invalid CDP port: {cdp_port!r}',
                )
            endpoint = f'http://{host}:{cdp_port}'

        factory = playwright_factory or _import_async_playwright()
        pw = None
        browser = None
        page = None
        try:
            pw = await factory().start()
            browser = await pw.chromium.connect_over_cdp(
                endpoint, timeout=timeout_ms
            )
            contexts = list(getattr(browser, 'contexts', None) or ())
            context = contexts[0] if contexts else await browser.new_context()
            page = await context.new_page()
        except Exception as exc:
            if page is not None:
                await _safe_close_call(getattr(page, 'close', None))
            if browser is not None:
                await _safe_close_call(getattr(browser, 'close', None))
            if pw is not None:
                await _safe_close_call(getattr(pw, 'stop', None))
            raise CdpDriverError(
                'connect',
                endpoint,
                f'Failed connecting over CDP to {endpoint}: {exc}',
                cause=exc,
            ) from exc

        return cls(
            page,
            browser=browser,
            playwright=pw,
            owns_browser=True,
            owns_page=True,
            timeout_ms=timeout_ms,
            settle_timeout_ms=settle_timeout_ms,
            row_selector=row_selector,
            poll_interval_s=poll_interval_s,
        )

    async def __aenter__(self) -> CdpSucaiDriver:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the opened tab (when safe) and disconnect CDP client."""
        if self._closed:
            return
        self._closed = True
        if self._owns_page and self._page is not None:
            ctx = getattr(self._page, 'context', None)
            pages = getattr(ctx, 'pages', None)
            # Keep the last tab alive so anti-detect clients (e.g. Ziniao)
            # do not tear down the whole store window on tab close.
            only_remaining_tab = (
                isinstance(pages, (list, tuple))
                and len(pages) == 1
                and pages[0] is self._page
            )
            if not only_remaining_tab:
                await _safe_close_call(getattr(self._page, 'close', None))
        if self._owns_browser and self._browser is not None:
            await _safe_close_call(getattr(self._browser, 'close', None))
        if self._playwright is not None:
            await _safe_close_call(getattr(self._playwright, 'stop', None))

    def _safe_page_url(self) -> str:
        try:
            return str(getattr(self._page, 'url', '') or '')
        except Exception:
            return ''

    def _scope_label(self, scope: Any) -> str:
        if scope is None:
            return 'page'
        url = getattr(scope, 'url', None)
        if isinstance(url, str) and url:
            return f'frame({url})'
        return type(scope).__name__

    def _resolve_scope(self, scope: Any, *, action: str, selector: str) -> Any:
        target = self._page if scope is None else scope
        if not hasattr(target, 'locator') and not hasattr(target, 'evaluate'):
            raise CdpDriverError(
                action,
                selector,
                f'Unsupported scope {type(target).__name__}',
                url=self._safe_page_url(),
            )
        return target

    async def _probe_settle_evidence(self) -> dict[str, Any]:
        try:
            raw = await self._page.evaluate(_SETTLE_EVIDENCE_JS)
        except Exception:
            return {}
        return raw if isinstance(raw, dict) else {}

    @staticmethod
    def _format_settle_evidence(raw: dict[str, Any]) -> str:
        return (
            f'rows={raw.get("rows", 0)} cells={raw.get("cells", 0)} '
            f'has_icestark={raw.get("has_icestark", False)} '
            f'pagination={raw.get("pagination", "")!r} '
            f'loading={raw.get("loading")} '
            f'product_rows={raw.get("product_rows")} '
            f'expected_rows={raw.get("expected_rows")} '
            f'active_page={raw.get("active_page")} '
            f'placeholder={raw.get("placeholder")}'
        )

    async def _settle_if_all_sucai(self, url: str) -> None:
        if self._settle_timeout_ms <= 0 or 'all_sucai' not in url:
            return
        wait_fn = getattr(self._page, 'wait_for_function', None)
        if not callable(wait_fn):
            return
        raw_page = parse_qs(urlsplit(url).query).get('current', ['1'])[0]
        page = int(raw_page) if raw_page.isascii() and raw_page.isdigit() else 1
        previous = self._settled_signature if page != self._settled_page else ''
        try:
            await wait_fn(
                _settle_condition(page, previous),
                timeout=self._settle_timeout_ms,
            )
        except Exception as exc:
            evidence = self._format_settle_evidence(
                await self._probe_settle_evidence()
            )
            raise CdpDriverError(
                'settle_all_sucai',
                ALL_SUCAI_ROUTE_SPEC.row_selector,
                f'all_sucai page {page} did not settle within '
                f'{self._settle_timeout_ms}ms ({evidence}): {exc}',
                url=self._safe_page_url(),
                cause=exc,
            ) from exc
        state = await self._probe_settle_evidence()
        if state.get('wrong_shape'):
            evidence = self._format_settle_evidence(state)
            raise CdpDriverError(
                'settle_all_sucai',
                ALL_SUCAI_ROUTE_SPEC.row_selector,
                f'all_sucai page {page} has an unexpected table ({evidence})',
                url=self._safe_page_url(),
            )
        if state.get('ready') and not state.get('login'):
            self._settled_page = page
            self._settled_signature = state.get('id_signature') or ''

    async def current_url(self) -> str:
        """Return the active page URL, probing ``location.href`` if blank."""
        url = self._safe_page_url()
        if url and url != 'about:blank':
            return url
        try:
            evaluated = await self._page.evaluate(
                '(() => window.location.href || "")()'
            )
            if isinstance(evaluated, str) and evaluated.strip():
                return evaluated.strip()
        except Exception:
            pass
        return url

    async def get_cookies(self) -> list[dict[str, Any]] | None:
        """Read browser context cookies if exposed, else return ``None``."""
        context = getattr(self._page, 'context', None)
        cookies_fn = getattr(context, 'cookies', None)
        if not callable(cookies_fn):
            return None
        try:
            cookies = await cookies_fn()
            return [dict(c) for c in cookies] if cookies is not None else []
        except Exception:
            return None

    async def open_page(self, url: str) -> None:
        """Navigate the page to *url* and wait for DOM content."""
        if not isinstance(url, str) or not url.strip():
            raise CdpDriverError(
                'open_page',
                repr(url),
                'Navigation URL must be a non-empty string',
            )
        try:
            resp = await self._page.goto(
                url,
                wait_until='domcontentloaded',
                timeout=self._timeout_ms,
            )
        except Exception as exc:
            raise CdpDriverError(
                'open_page',
                url,
                f'Failed navigating to {url}: {exc}',
                url=self._safe_page_url(),
                cause=exc,
            ) from exc

        status = getattr(resp, 'status', None) if resp is not None else None
        if isinstance(status, int) and status >= 400:
            raise CdpDriverError(
                'open_page',
                url,
                f'HTTP {status} navigating to {url}',
                url=self._safe_page_url(),
            )
        await self._settle_if_all_sucai(url)

    async def wait(self, target: str | int = '#icestarkNode') -> None:
        """Wait for a CSS selector to become visible or sleep *target* ms."""
        if isinstance(target, bool) or not isinstance(
            target, (str, int, float)
        ):
            raise CdpDriverError(
                'wait',
                repr(target),
                f'Unsupported wait target {target!r}',
                url=self._safe_page_url(),
            )
        if isinstance(target, (int, float)):
            if target < 0:
                raise CdpDriverError(
                    'wait',
                    str(target),
                    f'Wait duration must be >= 0; got {target}',
                    url=self._safe_page_url(),
                )
            await asyncio.sleep(float(target) / 1000.0)
            return

        selector = target.strip()
        if not selector:
            raise CdpDriverError(
                'wait',
                repr(target),
                'Wait selector must not be empty',
                url=self._safe_page_url(),
            )
        norm = _normalize_selector(selector)
        try:
            await self._page.wait_for_selector(
                norm,
                state='visible',
                timeout=self._timeout_ms,
            )
        except Exception as exc:
            raise CdpDriverError(
                'wait',
                selector,
                f'Timed out waiting for selector {selector!r}: {exc}',
                url=self._safe_page_url(),
                cause=exc,
            ) from exc

    async def find_row_by_item_id(self, item_id: str) -> Any:
        """Locate the unique ``all_sucai`` table row containing ``ID:<item_id>``."""
        clean_id = item_id.strip() if isinstance(item_id, str) else ''
        if not clean_id:
            raise CdpDriverError(
                'find_row_by_item_id',
                self._row_selector,
                'item_id must be a non-empty string',
                url=self._safe_page_url(),
            )
        selector_ctx = f'{self._row_selector} [ID:{clean_id}]'
        pattern = re.compile(
            rf'ID[:：]\s*{re.escape(clean_id)}(?![A-Za-z0-9_-])'
        )
        try:
            rows = self._page.locator(self._row_selector, has_text=pattern)
            count = await rows.count()
            if count == 0:
                raise CdpDriverError(
                    'find_row_by_item_id',
                    selector_ctx,
                    f'No row found matching ID:{clean_id}',
                    url=self._safe_page_url(),
                )
            if count > 1:
                raise CdpDriverError(
                    'find_row_by_item_id',
                    selector_ctx,
                    f'Expected 1 row for ID:{clean_id}, matched {count}',
                    url=self._safe_page_url(),
                )
            return rows.nth(0)
        except CdpDriverError:
            raise
        except Exception as exc:
            raise CdpDriverError(
                'find_row_by_item_id',
                selector_ctx,
                f'Failed locating row for ID:{clean_id}: {exc}',
                url=self._safe_page_url(),
                cause=exc,
            ) from exc

    async def click(
        self, selector: str, *, scope: Any = None, index: int = 0
    ) -> bool:
        """Click the ``index``-th visible element matching *selector*."""
        if not isinstance(selector, str) or not selector.strip():
            raise CdpDriverError(
                'click',
                repr(selector),
                'Click selector must be a non-empty string',
                url=self._safe_page_url(),
            )
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise CdpDriverError(
                'click',
                selector,
                f'Click index must be >= 0; got {index!r}',
                url=self._safe_page_url(),
            )

        scope_label = self._scope_label(scope)
        target = self._resolve_scope(scope, action='click', selector=selector)
        norm = _normalize_selector(selector)
        locator = target.locator(norm)
        element = locator.nth(index)
        try:
            await element.wait_for(state='visible', timeout=self._timeout_ms)
            count = await locator.count()
            if count <= index:
                raise CdpDriverError(
                    'click',
                    selector,
                    f'Matched {count} element(s); index={index} out of range',
                    scope=scope_label,
                    url=self._safe_page_url(),
                )
            await element.click(timeout=self._timeout_ms)
            return True
        except CdpDriverError:
            raise
        except Exception as exc:
            matched = await _safe_locator_count(locator)
            raise CdpDriverError(
                'click',
                selector,
                f'Click failed at index={index} (matched={matched}): {exc}',
                scope=scope_label,
                url=self._safe_page_url(),
                cause=exc,
            ) from exc

    async def frame_by_url_substring(self, url_substring: str) -> Any:
        """Wait for and return the first frame whose URL contains *url_substring*."""
        if not isinstance(url_substring, str) or not url_substring.strip():
            raise CdpDriverError(
                'frame_by_url_substring',
                repr(url_substring),
                'url_substring must be a non-empty string',
                url=self._safe_page_url(),
            )
        selector_ctx = f'iframe[src*="{url_substring}"]'
        deadline = time.monotonic() + (self._timeout_ms / 1000.0)
        while True:
            try:
                frames = list(getattr(self._page, 'frames', None) or ())
            except Exception as exc:
                raise CdpDriverError(
                    'frame_by_url_substring',
                    selector_ctx,
                    f'Failed reading page frames: {exc}',
                    url=self._safe_page_url(),
                    cause=exc,
                ) from exc
            for frame in frames:
                if url_substring in str(getattr(frame, 'url', '') or ''):
                    return frame
            if time.monotonic() >= deadline:
                observed = [str(getattr(f, 'url', '') or '') for f in frames]
                raise CdpDriverError(
                    'frame_by_url_substring',
                    selector_ctx,
                    f'No frame matching {url_substring!r} within '
                    f'{self._timeout_ms}ms (frames={observed!r})',
                    url=self._safe_page_url(),
                )
            await asyncio.sleep(self._poll_interval_s)

    async def set_file_chooser_files(
        self,
        trigger_selector: str,
        files: Sequence[str],
        *,
        scope: Any = None,
    ) -> bool:
        """Trigger the file chooser via *trigger_selector* and attach *files*."""
        if (
            not isinstance(trigger_selector, str)
            or not trigger_selector.strip()
        ):
            raise CdpDriverError(
                'set_file_chooser_files',
                repr(trigger_selector),
                'trigger_selector must be a non-empty string',
                url=self._safe_page_url(),
            )
        if isinstance(files, (str, bytes)) or not files:
            raise CdpDriverError(
                'set_file_chooser_files',
                trigger_selector,
                'files must be a non-empty sequence of file paths',
                url=self._safe_page_url(),
            )
        clean_files: list[str] = []
        for raw in files:
            text = str(raw).strip() if raw is not None else ''
            if not text:
                raise CdpDriverError(
                    'set_file_chooser_files',
                    trigger_selector,
                    f'Blank file path in files={files!r}',
                    url=self._safe_page_url(),
                )
            clean_files.append(text)

        scope_label = self._scope_label(scope)
        target = self._resolve_scope(
            scope, action='set_file_chooser_files', selector=trigger_selector
        )
        norm = _normalize_selector(trigger_selector)
        locator = target.locator(norm)
        trigger = locator.nth(0)
        try:
            await trigger.wait_for(state='visible', timeout=self._timeout_ms)
            count = await locator.count()
            if count <= 0:
                raise CdpDriverError(
                    'set_file_chooser_files',
                    trigger_selector,
                    f'Upload trigger {trigger_selector!r} matched 0 elements',
                    scope=scope_label,
                    url=self._safe_page_url(),
                )
            async with self._page.expect_file_chooser(
                timeout=self._timeout_ms
            ) as fc_info:
                await trigger.click(timeout=self._timeout_ms)
            chooser = await fc_info.value
            await chooser.set_files(clean_files)
            return True
        except CdpDriverError:
            raise
        except Exception as exc:
            raise CdpDriverError(
                'set_file_chooser_files',
                trigger_selector,
                f'File chooser attachment failed for {clean_files!r}: {exc}',
                scope=scope_label,
                url=self._safe_page_url(),
                cause=exc,
            ) from exc

    async def wait_for_text(
        self,
        text: str,
        *,
        scope: Any = None,
        timeout_ms: int = DEFAULT_DIALOG_TIMEOUT_MS,
    ) -> bool:
        """Wait until *text* becomes visible within *scope*."""
        selector_ctx = f'text={text}'
        if not isinstance(text, str) or not text.strip():
            raise CdpDriverError(
                'wait_for_text',
                selector_ctx,
                'Expected text must be a non-empty string',
                url=self._safe_page_url(),
            )
        if isinstance(timeout_ms, bool) or timeout_ms <= 0:
            raise CdpDriverError(
                'wait_for_text',
                selector_ctx,
                f'timeout_ms must be > 0; got {timeout_ms!r}',
                url=self._safe_page_url(),
            )
        scope_label = self._scope_label(scope)
        target = self._resolve_scope(
            scope, action='wait_for_text', selector=selector_ctx
        )
        try:
            get_by_text = getattr(target, 'get_by_text', None)
            if callable(get_by_text):
                loc = get_by_text(text).first
            else:
                loc = target.locator(f'text={text}').first
            await loc.wait_for(state='visible', timeout=timeout_ms)
            return True
        except CdpDriverError:
            raise
        except Exception as exc:
            raise CdpDriverError(
                'wait_for_text',
                selector_ctx,
                f'Text {text!r} did not appear within {timeout_ms}ms: {exc}',
                scope=scope_label,
                url=self._safe_page_url(),
                cause=exc,
            ) from exc

    async def reload(self) -> None:
        """Reload the current page and wait for DOM content."""
        try:
            resp = await self._page.reload(
                wait_until='domcontentloaded',
                timeout=self._timeout_ms,
            )
        except Exception as exc:
            raise CdpDriverError(
                'reload',
                'page.reload',
                f'Page reload failed: {exc}',
                url=self._safe_page_url(),
                cause=exc,
            ) from exc
        status = getattr(resp, 'status', None) if resp is not None else None
        if isinstance(status, int) and status >= 400:
            raise CdpDriverError(
                'reload',
                'page.reload',
                f'HTTP {status} reloading page',
                url=self._safe_page_url(),
            )
        await self._settle_if_all_sucai(self._safe_page_url())

    async def evaluate(self, script: str, *, scope: Any = None) -> Any:
        """Evaluate JavaScript *script* in *scope* (or page) and return result."""
        if not isinstance(script, str) or not script.strip():
            raise CdpDriverError(
                'evaluate',
                '<empty>',
                'JavaScript expression must be a non-empty string',
                url=self._safe_page_url(),
            )
        preview = _script_preview(script)
        scope_label = self._scope_label(scope)
        target = self._resolve_scope(scope, action='evaluate', selector=preview)
        try:
            return await target.evaluate(script)
        except CdpDriverError:
            raise
        except Exception as exc:
            raise CdpDriverError(
                'evaluate',
                preview,
                f'JavaScript evaluation failed: {exc}',
                scope=scope_label,
                url=self._safe_page_url(),
                cause=exc,
            ) from exc


async def _safe_locator_count(locator: Any) -> int | None:
    try:
        return int(await locator.count())
    except Exception:
        return None
