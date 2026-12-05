"""Collect private-use code points and apply a session glyph mapping.

The mapping itself is built in the page by
:mod:`app.taobao_collect.font_decode`; this module only rewrites
already-collected text and never invents digits.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

PRIVATE_USE_MIN = 0xE000
PRIVATE_USE_MAX = 0xF8FF
UNKNOWN_MARK_PREFIX = '[?U+'


def private_use_codes(node: Any) -> list[str]:
    found: set[str] = set()

    def visit(value):
        if isinstance(value, str):
            found.update(
                f'U+{ord(c):04X}' for c in value if '\ue000' <= c <= '\uf8ff'
            )
        elif isinstance(value, Mapping):
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(node)
    return sorted(found)


def decode_private_use_text(text: str, mapping: Mapping[str, Any]) -> str:
    """Replace known private-use chars; unknown ones become ``[?U+XXXX]``."""
    out: list[str] = []
    for ch in str(text if text is not None else ''):
        cp = ord(ch)
        if not PRIVATE_USE_MIN <= cp <= PRIVATE_USE_MAX:
            out.append(ch)
            continue
        key = f'{cp:04X}'
        digit = mapping.get(key, mapping.get(f'U+{key}'))
        out.append(
            f'{UNKNOWN_MARK_PREFIX}{key}]' if digit is None else str(digit)
        )
    return ''.join(out)


def has_private_use(text: str) -> bool:
    return any('\ue000' <= c <= '\uf8ff' for c in text)


def contains_protected_text(value: Any) -> bool:
    if isinstance(value, str):
        return has_private_use(value) or UNKNOWN_MARK_PREFIX in value.upper()
    if isinstance(value, Mapping):
        return any(
            contains_protected_text(key) or contains_protected_text(item)
            for key, item in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        return any(contains_protected_text(item) for item in value)
    return False


def map_output_texts(root: Any, mapping: Mapping[str, Any]) -> int:
    """Rewrite string leaves in-place; return the number of changed leaves."""
    count = 0

    def visit(node: Any, depth: int = 0) -> None:
        nonlocal count
        if depth > 8 or node is None:
            return
        if isinstance(node, list):
            for i, item in enumerate(node):
                if isinstance(item, str):
                    nxt = decode_private_use_text(item, mapping)
                    if nxt != item:
                        node[i] = nxt
                        count += 1
                else:
                    visit(item, depth + 1)
            return
        if isinstance(node, Mapping):
            for k, item in list(node.items()):
                if isinstance(item, str):
                    nxt = decode_private_use_text(item, mapping)
                    if nxt != item:
                        node[k] = nxt
                        count += 1
                else:
                    visit(item, depth + 1)

    visit(root)
    return count
