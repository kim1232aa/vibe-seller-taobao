"""Read seller category options without trusting an unknown permission shape."""

from collections.abc import Mapping
from typing import Any

from app.main_3_4.http_mtop import BASE_URL as MTOP_BASE_URL
from app.taobao_publish import submit_endpoints as endpoints
from app.taobao_publish.category_fallback import (
    parse_grant_brands_result,
    parse_grant_categories_result,
)
from app.taobao_publish.private_status import endpoint_status

_READ_JSON_JS = """
async (url) => {
  const response = await fetch(url, {
    credentials: 'include', mode: 'same-origin', redirect: 'error',
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) return null;
  try { return await response.json(); } catch (error) { return null; }
}
"""


async def _get(page: Any, url: str) -> Any:
    if not endpoints.same_origin(page.url.split('#', 1)[0], url):
        return None
    try:
        return await page.evaluate(_READ_JSON_JS, url)
    except Exception:
        return None


def _options(raw: Any, *, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(raw, Mapping):
        for key in keys:
            if key in raw and (found := _options(raw[key], keys=keys)):
                return found
        return []
    if not isinstance(raw, list):
        return []
    return [dict(row) for row in raw if isinstance(row, Mapping)]


async def target_property_model(
    page: Any,
    platform: str,
    category: str | int | None,
    model: Mapping[str, Any],
) -> dict[str, Any]:
    result = dict(model)
    if platform != 'tmall' or category is None:
        return result
    if result.get('saleProps') and result.get('itemProps'):
        return result
    data = await _get(page, endpoints.tmall_select_prop_url(category))
    for slot, key in (('saleProps', 'saleProp'), ('itemProps', 'catProp')):
        if result.get(slot):
            continue
        scope = data
        for _ in range(3):
            if not isinstance(scope, Mapping):
                break
            if key in scope:
                result[slot] = _options(scope[key], keys=('dataSource',))
                break
            scope = scope.get('data')
    return result


async def category_children(
    page: Any,
    platform: str,
    parent_id: str | int | None = None,
) -> list[dict[str, Any]]:
    data = await _get(
        page, endpoints.category_children_url(platform, parent_id)
    )
    rows = _options(data, keys=('data', 'dataSource'))
    result = []
    for row in rows:
        item_id = row.get('value', row.get('id'))
        label = row.get('text', row.get('name'))
        if (
            isinstance(item_id, (str, int))
            and not isinstance(item_id, bool)
            and str(item_id).isdigit()
            and isinstance(label, str)
            and label.strip()
        ):
            leaf = row.get('leaf')
            result.append({
                'id': str(item_id),
                'name': label,
                'leaf': leaf if isinstance(leaf, bool) else None,
            })
    return result


_GRANT_ENDPOINTS = ('grantcat.list', 'grantbrand.list')


def _grants_not_called(reason: str) -> dict[str, Any]:
    return endpoint_status(
        'grant_permissions', 'not_called', fallback_reason=reason,
        verified=False, reason=reason,
        categories=endpoint_status(_GRANT_ENDPOINTS[0], 'not_called',
                                   fallback_reason=reason),
        brands=endpoint_status(_GRANT_ENDPOINTS[1], 'not_called',
                               fallback_reason=reason),
    )


async def _read_grant(fetch, parse, endpoint, jar):
    try:
        response = await fetch(jar)
    except Exception as exc:
        return False, endpoint_status(
            endpoint, 'request_failed', called=True,
            fallback_reason=f'grant_request_failed:{type(exc).__name__}',
        )
    if not response.ok:
        kind = str(getattr(response, 'error_kind', None) or 'grant_request_failed')
        return False, endpoint_status(
            endpoint,
            'unverified_shape' if kind == 'parse_error' else 'request_failed',
            called=kind != 'missing_session_cookie',
            fallback_reason=kind,
        )
    return True, parse(getattr(response, 'data', None), called=True,
                       redactions=jar)


async def read_grant_status(page: Any) -> dict[str, Any]:
    """Query both lists. The legacy verified field reports MTOP transport success."""
    ctx = getattr(page, 'context', None)
    cookies_fn = getattr(ctx, 'cookies', None)
    if not callable(cookies_fn):
        return _grants_not_called('missing_browser_session')
    try:
        rows = await cookies_fn([MTOP_BASE_URL])
    except Exception as exc:
        return _grants_not_called(
            f'grant_session_unavailable:{type(exc).__name__}',
        )
    jar = {
        str(c['name']): str(c['value'])
        for c in rows or ()
        if isinstance(c, Mapping) and c.get('name') and c.get('value')
    }
    if '_m_h5_tk' not in jar:
        return _grants_not_called('missing_mtop_session')
    cats_ok, cats = await _read_grant(
        endpoints.fetch_grant_categories, parse_grant_categories_result,
        _GRANT_ENDPOINTS[0], jar,
    )
    brands_ok, brands = await _read_grant(
        endpoints.fetch_grant_brands, parse_grant_brands_result,
        _GRANT_ENDPOINTS[1], jar,
    )
    failure = next(
        (result for result in (cats, brands) if result['unverified']), None,
    )
    reason = failure['fallback_reason'] if failure else None
    return endpoint_status(
        'grant_permissions', failure['status'] if failure else 'parsed',
        called=cats['called'] or brands['called'], fallback_reason=reason,
        verified=cats_ok and brands_ok,
        grant_categories_ok=cats_ok, grant_brands_ok=brands_ok,
        error=reason, categories=cats, brands=brands,
    )
