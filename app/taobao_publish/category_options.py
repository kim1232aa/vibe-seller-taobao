"""Read seller category options without trusting an unknown permission shape."""

from collections.abc import Mapping
from typing import Any

from app.main_3_4.http_mtop import BASE_URL as MTOP_BASE_URL
from app.taobao_publish import submit_endpoints as endpoints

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


async def read_grant_status(page: Any) -> dict[str, Any]:
    """Query grantcat/grantbrand MTOP lists when session cookies are present.

    The exact MTOP response schema is unverified in the reverse notes, so raw
    key names are never relied on for blocking publish decisions.
    """
    ctx = getattr(page, 'context', None)
    cookies_fn = getattr(ctx, 'cookies', None)
    if not callable(cookies_fn):
        return {
            'verified': False,
            'reason': '未提供浏览器 Cookie 上下文，未查询授权白名单',
        }
    try:
        rows = await cookies_fn([MTOP_BASE_URL])
    except Exception:
        return {
            'verified': False,
            'reason': '读取 MTOP Cookie 失败，未查询授权白名单',
        }
    jar = {
        str(c['name']): str(c['value'])
        for c in rows or ()
        if isinstance(c, Mapping) and c.get('name') and c.get('value')
    }
    if '_m_h5_tk' not in jar:
        return {
            'verified': False,
            'reason': '页面缺少 _m_h5_tk Cookie，未查询授权白名单',
        }
    cats = await endpoints.fetch_grant_categories(jar)
    brands = await endpoints.fetch_grant_brands(jar)
    return {
        'verified': bool(cats.ok and brands.ok),
        'grant_categories_ok': cats.ok,
        'grant_brands_ok': brands.ok,
        'error': cats.error or brands.error or None,
    }
