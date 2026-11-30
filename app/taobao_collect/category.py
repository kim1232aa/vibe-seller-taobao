"""Read the item's leaf category from the seller's own publish edit page.

The 2026-11 item page's ICE ``res`` no longer carries ``categoryId``: the only
category field in the visible payload is ``pcTrade.pcBuyParams.rootCatId`` (a
**root** category). The leaf category a publish needs lives on the seller's own
edit page, in ``window.Json.models.formValues.category.categorySelect`` --
verified live on a real store:

    {id: 202030601, name: "美妆蛋/扑/海绵",
     path: ["彩妆/香水/美妆工具", "美容工具", "美妆蛋/扑/海绵"]}

This module only opens that page and reads the value. It never clicks, never
edits and never submits.
"""

from __future__ import annotations

import re
from typing import Any

from app.taobao_collect import regexes

PUBLISH_EDIT_URL = (
    'https://item.upload.taobao.com/sell/v2/publish.htm?itemId={item_id}'
)
_DIGITS_RE = re.compile(r'\d{1,40}\Z')

# Returns the leaf category, or a ``status`` naming why it is unavailable.
# ``window.Json.models.formValues`` is the same model the edit page itself
# renders, so no selector and no DOM guess is involved.
CATEGORY_JS = """
(itemId) => {
  let url;
  try {
    url = new URL(window.location.href);
  } catch (error) {
    return {status: 'url'};
  }
  if (url.pathname !== '/sell/v2/publish.htm') return {status: 'url'};
  if (url.searchParams.get('itemId') !== itemId) return {status: 'url'};
  let form;
  try {
    form = window.Json.models.formValues;
  } catch (error) {
    return {status: 'unavailable'};
  }
  if (!form || typeof form !== 'object') return {status: 'unavailable'};
  const leaf = (form.category || {}).categorySelect || {};
  const id = leaf.id === undefined || leaf.id === null ? '' : String(leaf.id);
  const name = typeof leaf.name === 'string' ? leaf.name : '';
  const path = Array.isArray(leaf.path)
    ? leaf.path.slice(0, 12).map((part) => String(part).slice(0, 120))
    : [];
  let size = 0;
  const measure = (value) => {
    size += 1;
    if (size > 400000) throw new Error('too large');
    if (typeof value === 'string') size += value.length;
    else if (Array.isArray(value)) value.forEach(measure);
    else if (value && typeof value === 'object') {
      Object.values(value).forEach(measure);
    }
  };
  try {
    measure({id, name, path});
  } catch (error) {
    return {status: 'too_large'};
  }
  return {status: 'ok', category: {id, name, path}};
}
"""


def _clean_category(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cat_id = regexes.clean_text(raw.get('id'))
    if cat_id is None or not _DIGITS_RE.fullmatch(cat_id):
        return None
    out: dict[str, Any] = {'id': cat_id}
    name = regexes.clean_text(raw.get('name'))
    if name is not None:
        out['name'] = name
    path = raw.get('path')
    if isinstance(path, list):
        parts = [
            text
            for text in (regexes.clean_text(p) for p in path[:12])
            if text is not None
        ]
        if parts:
            out['path'] = parts
    return out


async def read_publish_category(
    page: Any, item_id: str | int, *, timeout_ms: int = 25_000
) -> dict[str, Any] | None:
    """Open the seller edit page read-only and return its leaf category.

    Returns ``None`` when the page cannot be opened, the form model is absent,
    or the value is not a plain numeric category id -- a publish needs the
    leaf id, so a guess is never substituted.
    """
    text = regexes.clean_text(item_id)
    if text is None or not _DIGITS_RE.fullmatch(text):
        return None
    evaluate = getattr(page, 'evaluate', None)
    goto = getattr(page, 'goto', None)
    if not callable(evaluate) or not callable(goto):
        return None
    target = PUBLISH_EDIT_URL.format(item_id=text)
    try:
        current = getattr(page, 'url', None)
        if not isinstance(current, str) or 'itemId=' + text not in current:
            await goto(target, wait_until='domcontentloaded')
        raw = evaluate(CATEGORY_JS, text)
        if hasattr(raw, '__await__'):
            raw = await raw
    except Exception:
        return None
    if not isinstance(raw, dict) or raw.get('status') != 'ok':
        return None
    return _clean_category(raw.get('category'))


async def enrich_category(
    page: Any, item_id: str | int, data: dict[str, Any]
) -> dict[str, Any]:
    """Fill a missing leaf ``category_id``/``category_name`` in place.

    Only runs when the collected detail has no leaf category. A root id that
    ICE exposed is kept in ``root_category_id``; the leaf id is what a publish
    needs, so nothing is copied from root to leaf.
    """
    if data.get('category_id'):
        return data
    found = await read_publish_category(page, item_id)
    if not found:
        return data
    data['category_id'] = found['id']
    if found.get('name'):
        data['category_name'] = found['name']
    if found.get('path'):
        data['category_path'] = list(found['path'])
    data['category_source'] = 'publish_edit_page'
    return data


def root_category_from_ice(res: Any) -> str | None:
    """Root category id from ICE ``pcTrade.pcBuyParams.rootCatId``.

    This is the **root** id the live page exposes (verified: ``50010788``);
    it is recorded as ``root_category_id`` and never used as the leaf id.
    """
    root = regexes.as_map(res)
    pc_trade = regexes.as_map(root.get('pcTrade'))
    buy = regexes.as_map(pc_trade.get('pcBuyParams'))
    return regexes.clean_text(buy.get('rootCatId'))


__all__ = [
    'CATEGORY_JS',
    'PUBLISH_EDIT_URL',
    'enrich_category',
    'read_publish_category',
    'root_category_from_ice',
]
