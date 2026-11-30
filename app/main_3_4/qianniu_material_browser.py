"""Single-attempt material queries in the store's existing Qianniu session."""

from enum import StrEnum
import inspect
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from app.browser.external_cdp import assert_external_action_allowed
from app.main_3_4.cdp_driver import CdpDriverError
from app.main_3_4.http_mtop import APP_KEY, BASE_URL
from app.main_3_4.qianniu_spec import ALL_SUCAI_ROUTE_SPEC
from app.main_3_4.repository import store_platforms
from app.main_3_4.session_provider import resolve_session_for_store
from app.models.store import Store


class MaterialQuery(StrEnum):
    MATERIALS = 'materials'
    SLOTS = 'slots'
    FEEDS = 'feeds'
    TESTS = 'tests'


_MATERIAL_CODES = frozenset({
    'session_unavailable',
    'human_required',
    'sdk_unavailable',
    'network_error',
    'api_error',
    'parse_error',
})


class MaterialReadError(RuntimeError):
    """A material query failed.

    ``code`` is the only part that ever reaches the client. ``evidence``
    names the step and the *shape* of what was seen (field names, counts,
    a URL's host) so a server log can say why, without carrying titles,
    cookie values or other account data.
    """

    def __init__(self, code: str, evidence: str = ''):
        if code not in _MATERIAL_CODES:
            raise ValueError(f'unknown material read error code: {code!r}')
        self.code = code
        self.evidence = evidence.strip()
        super().__init__(
            code if not self.evidence else f'{code}: {self.evidence}'
        )


_YINHE_URL = 'https://sale.taobao.com/dpss/yinhe/list/query.do'
_SALE_HOST = 'sale.taobao.com'
_SELLER_HOSTS = ('qn.taobao.com', 'myseller.taobao.com')
_TRUSTED_HOSTS = (_SALE_HOST, *_SELLER_HOSTS)
_MTOP_APIS = {
    MaterialQuery.SLOTS: 'mtop.com.alibaba.yinhe.itemMainImage.render',
    MaterialQuery.FEEDS: 'mtop.taobao.feeds.material.item.list',
    MaterialQuery.TESTS: (
        'mtop.taobao.qn.copilot.framework.listmodel.data.search'
    ),
}
_MTOP_METHODS = {
    MaterialQuery.SLOTS: 'POST',
    MaterialQuery.FEEDS: 'GET',
    MaterialQuery.TESTS: 'GET',
}

_PROBE_FRAME_JS = r"""
() => {
  const origin = location.origin;
  const visibleChallenge = [...document.querySelectorAll(
    '#baxia-dialog-content, #nc_1_wrapper, iframe[src*="/punish"]'
  )].some(element => element.getClientRects().length > 0);
  if (/\b(?:punish|captcha|verify)\b|__x5sec/i.test(location.pathname)
      || visibleChallenge) {
    return {blocked: "human_required", hasMtop: false, hasTbToken: false};
  }
  const hasLoginForm = Boolean(document.querySelector(
    "#login, #login-box, .login-box"
  ));
  if (/^login(?:myseller)?\.taobao\.com$/i.test(location.hostname)
      || hasLoginForm) {
    return {blocked: "session_unavailable", hasMtop: false, hasTbToken: false};
  }
  const hasMtop = typeof window.lib?.mtop === "function";
  const hasCookieToken = /(?:^|;\s*)_tb_token_=([^;]+)/.test(
    document.cookie || ""
  );
  const hasDomToken = Boolean(
    window._tb_token_
    || window.__tb_token__
    || document.querySelector('input[name="_tb_token_"]')?.value
  );
  return {
    origin,
    blocked: null,
    hasMtop,
    hasTbToken: hasCookieToken || hasDomToken,
  };
}
"""

_PAGE_QUERY = r"""
async ({url, method, data, api, appKey, isMtop, includeTbToken}) => {
  const origin = location.origin;
  if (!["https://qn.taobao.com", "https://myseller.taobao.com",
        "https://sale.taobao.com"].includes(origin)) {
    return {error: "session_unavailable"};
  }
  const visibleChallenge = [...document.querySelectorAll(
    '#baxia-dialog-content, #nc_1_wrapper, iframe[src*="/punish"]'
  )].some(element => element.getClientRects().length > 0);
  if (/\b(?:punish|captcha|verify)\b|__x5sec/i.test(location.pathname)
      || visibleChallenge) {
    return {error: "human_required"};
  }
  const readTbToken = () => {
    const match = /(?:^|;\s*)_tb_token_=([^;]+)/.exec(document.cookie || "");
    if (match && match[1]) {
      try {
        return decodeURIComponent(match[1]);
      } catch {
        return match[1];
      }
    }
    const winToken = window._tb_token_ || window.__tb_token__;
    if (typeof winToken === "string" && winToken.trim()) return winToken.trim();
    const input = document.querySelector('input[name="_tb_token_"]');
    if (input && typeof input.value === "string" && input.value.trim()) {
      return input.value.trim();
    }
    return "";
  };
  let target = new URL(url);
  const upper = String(method || "GET").toUpperCase();
  const init = {
    method: upper,
    credentials: "include",
    redirect: "manual",
    cache: "no-store",
    headers: {Accept: "application/json"},
    signal: AbortSignal.timeout(15000),
  };
  try {
    if (!isMtop) {
      const search = new URLSearchParams();
      for (const [k, v] of Object.entries(data || {})) {
        if (v !== undefined && v !== null) search.set(k, String(v));
      }
      if (includeTbToken && !search.has("_tb_token_")) {
        const tbToken = readTbToken();
        if (tbToken) search.set("_tb_token_", tbToken);
      }
      target.search = search;
    } else {
      const mtop = window.lib?.mtop;
      if (typeof mtop !== "function") return {error: "sdk_unavailable"};
      const apiName = api || target.pathname.split("/")[2];
      const version = target.pathname.split("/")[3] || "1.0";
      const mtopType = upper === "GET" ? "get" : "post";
      const request = mtop({
        api: apiName, v: version, appKey, type: mtopType, dataType: "json",
        data: JSON.stringify(data), ttid: "11320@taobao_WEB_9.9.99",
      });
      if (typeof request?.__getTokenFromCookie !== "function" ||
          typeof request?.__processRequestUrl !== "function") {
        return {error: "sdk_unavailable"};
      }
      request.options = {
        H5Request: true,
        getJSON: upper === "GET",
        postJSON: upper === "POST",
        prefix: "h5api",
        subDomain: "m",
        mainDomain: "taobao.com",
      };
      await request.__getTokenFromCookie();
      request.__processRequestUrl(() => {});
      const {path, querystring, postdata} = request.options;
      if (!path) return {error: "sdk_unavailable"};
      const signed = new URL(path, origin);
      if (signed.href.toLowerCase() !== target.href.toLowerCase() ||
          !querystring?.sign || postdata?.data !== request.params.data) {
        return {error: "sdk_unavailable"};
      }
      const search = new URLSearchParams();
      for (const [k, v] of Object.entries(querystring)) {
        if (v !== undefined && v !== null) search.set(k, String(v));
      }
      if (upper === "GET") {
        search.set("data", postdata.data);
        signed.search = search;
      } else {
        signed.search = search;
        init.headers["Content-Type"] = "application/x-www-form-urlencoded";
        init.body = new URLSearchParams({data: postdata.data});
      }
      target = signed;
    }
    const response = await fetch(target, init);
    if (response.type === "opaqueredirect") return {status: 302, body: null};
    const text = await response.text();
    try {
      return {status: response.status, body: JSON.parse(text)};
    } catch {
      if (/baxia-dialog-content|nc_1_wrapper|FAIL_SYS_USER_VALIDATE/i.test(text)) {
        return {error: "human_required"};
      }
      if (/loginmyseller\.taobao\.com|login-box|扫码登录|密码登录/i.test(text)) {
        return {error: "session_unavailable"};
      }
      return {status: response.status, body: null};
    }
  } catch {
    return {error: "network_error"};
  }
}
"""


def _host(frame: Any) -> str:
    try:
        parts = urlsplit(str(getattr(frame, 'url', '') or ''))
    except ValueError:
        return ''
    if (
        parts.scheme != 'https'
        or parts.username is not None
        or parts.password is not None
    ):
        return ''
    try:
        if parts.port is not None:
            return ''
    except ValueError:
        return ''
    return (parts.hostname or '').rstrip('.').lower()


def _seller_home_url(store: Store) -> str:
    for platform in store_platforms(store):
        if platform == 'tmall':
            return 'https://myseller.taobao.com/home.htm'
        if platform == 'taobao':
            return 'https://qn.taobao.com/home.htm'
    return ALL_SUCAI_ROUTE_SPEC.page_url


def _collect_frames(driver: Any) -> list[Any]:
    seen: set[int] = set()
    frames: list[Any] = []

    def add(frame: Any) -> None:
        if frame is None or not callable(getattr(frame, 'evaluate', None)):
            return
        fid = id(frame)
        if fid not in seen:
            seen.add(fid)
            frames.append(frame)

    page = getattr(driver, 'page', None)
    context = getattr(page, 'context', None) if page is not None else None
    pages = (
        list(getattr(context, 'pages', None) or ())
        if context is not None
        else []
    )
    ordered = [p for p in pages if p is not page]
    if page is not None:
        ordered.append(page)
    for pg in ordered:
        pg_frames = getattr(pg, 'frames', None)
        if pg_frames:
            for frame in pg_frames:
                add(frame)
        else:
            add(pg)
    if not frames and page is None:
        add(driver)
    return frames


async def _pick_frame(
    frames: list[Any], *, query: MaterialQuery
) -> tuple[Any | None, str | None]:
    candidates: list[tuple[tuple[int, int, int], Any]] = []
    saw_login_wall = False
    saw_host_match = False

    for frame in frames:
        host = _host(frame)
        if host not in _TRUSTED_HOSTS:
            continue
        saw_host_match = True
        try:
            probe = await frame.evaluate(_PROBE_FRAME_JS)
        except (OSError, PlaywrightError):
            continue
        if not isinstance(probe, dict):
            continue
        blocked = probe.get('blocked')
        if blocked == 'human_required':
            return None, 'human_required'
        if blocked == 'session_unavailable':
            saw_login_wall = True
            continue
        has_mtop = bool(probe.get('hasMtop'))
        has_token = bool(probe.get('hasTbToken'))
        if query is MaterialQuery.MATERIALS:
            score = (
                1 if host == _SALE_HOST else 0,
                1 if has_mtop else 0,
                1 if has_token else 0,
            )
            candidates.append((score, frame))
        elif has_mtop:
            score = (
                1 if host in _SELLER_HOSTS else 0,
                1 if has_token else 0,
                0,
            )
            candidates.append((score, frame))

    if candidates:
        candidates.sort(key=lambda entry: entry[0], reverse=True)
        return candidates[0][1], None
    if (
        saw_host_match
        and not saw_login_wall
        and query is not MaterialQuery.MATERIALS
    ):
        return None, 'sdk_unavailable'
    return None, 'session_unavailable'


async def _safe_cleanup(cleanup: Any) -> None:
    if cleanup is None:
        return
    try:
        res = cleanup()
        if inspect.isawaitable(res):
            await res
    except (OSError, PlaywrightError):
        pass


async def fetch_material_query(
    store: Store,
    manager: Any,
    query: MaterialQuery,
    data: dict[str, Any],
) -> Any:
    is_mtop = query is not MaterialQuery.MATERIALS
    if not is_mtop:
        params: dict[str, Any] = {
            'url': _YINHE_URL,
            'method': 'GET',
            'data': data,
            'isMtop': False,
            'includeTbToken': True,
        }
    else:
        api = _MTOP_APIS[query]
        params = {
            'url': f'{BASE_URL}/{api}/1.0/',
            'method': _MTOP_METHODS[query],
            'data': data,
            'api': api,
            'appKey': APP_KEY,
            'isMtop': True,
            'includeTbToken': False,
        }

    opened, cleanup = await resolve_session_for_store(
        store,
        manager=manager,
        route_url=_seller_home_url(store),
    )
    if opened is None:
        raise MaterialReadError('session_unavailable')
    assert_external_action_allowed(opened.session, 'open_tab')

    try:
        frame, error = await _pick_frame(
            _collect_frames(opened.driver), query=query
        )
        if frame is None and error == 'sdk_unavailable' and is_mtop:
            open_page = getattr(opened.driver, 'open_page', None)
            if callable(open_page):
                try:
                    await open_page(ALL_SUCAI_ROUTE_SPEC.page_url)
                except CdpDriverError:
                    pass
                frame, error = await _pick_frame(
                    _collect_frames(opened.driver), query=query
                )
        if frame is None:
            raise MaterialReadError(error or 'session_unavailable')
        return await frame.evaluate(_PAGE_QUERY, params)
    except (OSError, PlaywrightError, CdpDriverError) as exc:
        raise MaterialReadError('network_error') from exc
    finally:
        await _safe_cleanup(cleanup)
