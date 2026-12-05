"""Resolve Free Studio canvas DAG upstream links and ``@node`` mentions."""

from __future__ import annotations

import re
from typing import Any

from app.free_studio.reference_control import (
    DEFAULT_REFERENCE_STRENGTHS,
    normalize_reference_strengths,
    normalize_reference_usage,
)
from app.vision_magpie import MAX_CARD_REFERENCES

_KIND_DEFAULT_USAGE: dict[str, str] = {
    'character': 'person',
    'scene': 'composition',
    'prop': 'product',
    'reference': 'general',
    'image': 'general',
}

_KIND_LABEL: dict[str, str] = {
    'character': '角色设定',
    'scene': '场景设定',
    'prop': '道具/商品',
    'reference': '参考素材',
    'image': '前置画面',
}

_MENTION_RE = re.compile(r'@([A-Za-z0-9_\-\u4e00-\u9fa5]{1,40})')


def default_usage_for_node(node: dict[str, Any]) -> str:
    kind = str(node.get('kind') or 'reference').lower()
    raw_usage = str(node.get('usage') or '').strip().lower()
    if raw_usage:
        return normalize_reference_usage(raw_usage)
    return _KIND_DEFAULT_USAGE.get(kind, 'general')


def resolve_canvas_node_inputs(
    *,
    canvas: dict[str, Any],
    target_node_id: str,
    resolve_node_ref_id: Any,
) -> dict[str, Any]:
    """Build composed prompt, reference inputs, and strengths for a target node.

    ``resolve_node_ref_id(node) -> str | None`` materializes a ``ref_id`` when a
    node holds either an uploaded/edited ``ref_id`` or a generated ``turn_id`` +
    ``image_id`` output that needs cloning into ``refs/``.
    """
    nodes = list(canvas.get('nodes') or [])
    edges = list(canvas.get('edges') or [])
    by_id = {
        str(n.get('id')): n
        for n in nodes
        if isinstance(n, dict) and n.get('id')
    }
    target = by_id.get(target_node_id)
    if target is None:
        raise KeyError(target_node_id)

    raw_prompt = str(target.get('prompt') or '').strip()
    incoming_edges = [
        e
        for e in edges
        if isinstance(e, dict) and str(e.get('target')) == target_node_id
    ]

    ordered_sources: list[tuple[dict[str, Any], str]] = []
    seen_node_ids: set[str] = {target_node_id}

    for edge in incoming_edges:
        sid = str(edge.get('source') or '')
        src = by_id.get(sid)
        if src is None or sid in seen_node_ids:
            continue
        seen_node_ids.add(sid)
        edge_usage = str(edge.get('usage') or '').strip().lower()
        usage = (
            normalize_reference_usage(edge_usage)
            if edge_usage and edge_usage != 'auto'
            else default_usage_for_node(src)
        )
        ordered_sources.append((src, usage))

    # Also resolve @title mentions inside prompt so mentioned nodes become inputs.
    title_index = {
        str(n.get('title') or '').strip().lower(): n
        for n in nodes
        if isinstance(n, dict) and str(n.get('title') or '').strip()
    }
    for token in _MENTION_RE.findall(raw_prompt):
        matched = title_index.get(token.strip().lower())
        if matched is None:
            continue
        mid = str(matched.get('id') or '')
        if mid and mid not in seen_node_ids:
            seen_node_ids.add(mid)
            ordered_sources.append((matched, default_usage_for_node(matched)))

    context_lines: list[str] = []
    references: list[dict[str, Any]] = []
    seen_ref_ids: set[str] = set()

    # Optional mask attached directly on target node metadata
    meta = (
        target.get('metadata')
        if isinstance(target.get('metadata'), dict)
        else {}
    )
    mask_ref_id = str(meta.get('mask_ref_id') or '').strip()

    # Only attach target's own explicit ref_id (not its own previous generated
    # turn_id output, which would turn a pure regeneration into self-edit).
    self_ref_id = resolve_node_ref_id(target, allow_turn_output=False)
    if self_ref_id:
        seen_ref_ids.add(self_ref_id)
        references.append({
            'ref_id': self_ref_id,
            'usage': default_usage_for_node(target),
            'name': str(target.get('title') or 'source.png'),
        })

    for src, usage in ordered_sources:
        kind = str(src.get('kind') or 'reference')
        title = str(src.get('title') or kind).strip()
        desc = str(src.get('description') or '').strip()
        if not desc and kind == 'image':
            desc = str(src.get('prompt') or '').strip()
        label = _KIND_LABEL.get(kind, '参考节点')
        if desc:
            context_lines.append(f'[{label} @{title}] {desc}')
        elif title:
            context_lines.append(f'[{label} @{title}]')

        ref_id = resolve_node_ref_id(src, allow_turn_output=True)
        if (
            ref_id
            and ref_id not in seen_ref_ids
            and len(references) < MAX_CARD_REFERENCES
        ):
            seen_ref_ids.add(ref_id)
            references.append({
                'ref_id': ref_id,
                'usage': usage,
                'name': title or f'{kind}.png',
            })

    if (
        mask_ref_id
        and mask_ref_id not in seen_ref_ids
        and len(references) < MAX_CARD_REFERENCES
    ):
        seen_ref_ids.add(mask_ref_id)
        references.append({
            'ref_id': mask_ref_id,
            'usage': 'composition',
            'name': f'{target.get("title") or "mask"}_mask.png',
        })
        context_lines.append(
            '[局部蒙版编辑约束] 已附带蒙版参考图，请优先针对蒙版高亮区域进行局部修改，'
            '未遮罩区域请尽量保持原有构图、主体与细节不变。'
        )

    composed_parts: list[str] = []
    if context_lines:
        composed_parts.append(
            '[画布节点关联上下文]\n' + '\n'.join(context_lines)
        )
    if raw_prompt:
        composed_parts.append(raw_prompt)
    composed_prompt = '\n\n'.join(composed_parts).strip()

    strengths = normalize_reference_strengths(
        target.get('reference_strengths') or DEFAULT_REFERENCE_STRENGTHS
    )
    return {
        'composed_prompt': composed_prompt,
        'references': references,
        'reference_strengths': strengths,
        'mode': 'edit' if references else 'generate',
    }
