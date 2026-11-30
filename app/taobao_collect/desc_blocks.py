"""Description payload parsing for ``mtop.taobao.detail.getdesc``.

Split out of ``desc_decrypt`` to hold the file under the repository's 800-line
ceiling. Every field name here comes from the reverse notes and a live capture
of the real answers:

* 6.0 -- ``pcDescContent`` (richest PC HTML), ``priceDescImg``,
  ``itemProperties`` (``[{name, value}]``), ``anchors``, ``sellerId``.
* 7.0 -- ``components.componentData`` / ``components.layout``: each block's
  ``model`` carries the image (``picUrl`` / ``imgUrl`` / ``imageUrl`` / ``url``)
  and ``styles.size`` its source width/height — the same ``{url,width,height}``
  shape the channel-2 notes call ``picMeta``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_V7_URL_KEYS = ('picUrl', 'imgUrl', 'imageUrl', 'url', 'img', 'image')
_MAX_DEPTH = 24


def _url_of(node: Mapping[str, Any]) -> str | None:
    for key in _V7_URL_KEYS:
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def block_size(node: Mapping[str, Any]) -> tuple[int, int]:
    """``(width, height)`` from a 7.0 block's ``styles.size``, else ``(0, 0)``."""
    styles = node.get('styles')
    size = styles.get('size') if isinstance(styles, Mapping) else None
    if not isinstance(size, Mapping):
        return 0, 0
    try:
        return int(float(size.get('width') or 0)), int(
            float(size.get('height') or 0)
        )
    except (TypeError, ValueError):
        return 0, 0


def walk_blocks(
    node: Any,
    add_image: Any,
    *,
    depth: int = 0,
) -> None:
    """Visit every image URL in a 7.0 block tree, in document order."""
    if depth > _MAX_DEPTH:
        return
    if isinstance(node, Mapping):
        url = _url_of(node)
        if url:
            add_image(url, *block_size(node))
        for value in node.values():
            walk_blocks(value, add_image, depth=depth + 1)
    elif isinstance(node, (list, tuple)):
        for value in node:
            walk_blocks(value, add_image, depth=depth + 1)


def collect_component_images(
    payload: Mapping[str, Any], add_image: Any
) -> None:
    """Collect every image the 6.0/7.0 description answer carries."""
    for key in ('picUrl', 'priceDescImg'):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            add_image(value.strip(), 0, 0)
    components = payload.get('components')
    if not isinstance(components, Mapping):
        return
    data = components.get('componentData')
    if isinstance(data, Mapping):
        walk_blocks(data, add_image)
    for block in components.get('layout') or ():
        walk_blocks(block, add_image)


def collect_item_properties(
    payload: Mapping[str, Any], texts: list[str]
) -> None:
    """Keep 6.0/7.0 ``itemProperties`` as ``名称: 值`` description text."""
    props = payload.get('itemProperties')
    if not isinstance(props, (list, tuple)):
        return
    for entry in props:
        if not isinstance(entry, Mapping):
            continue
        name = entry.get('name') or entry.get('title')
        value = entry.get('value')
        parts = [str(p).strip() for p in (name, value) if p is not None]
        line = ': '.join(part for part in parts if part)
        if line and line not in texts:
            texts.append(line)


__all__ = [
    'block_size',
    'collect_component_images',
    'collect_item_properties',
    'walk_blocks',
]
