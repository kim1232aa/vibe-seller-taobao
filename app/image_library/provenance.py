from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.url_redact import mask_url

_URL = re.compile(r'https?://[^\s<>"\'，。；]+', re.I)
_SECRET = re.compile(
    r'(?i)\b(?:bearer\s+[\w.\-]+|(?:api[_ -]?key|authorization|cookie|'
    r'password|secret|(?:access[_ -]?|refresh[_ -]?)?token)\s*[:=]\s*'
    r'(?:(?:"[^"\r\n]*"|\'[^\'\r\n]*\')|[^\s,;]+)|'
    r'(?:sk-|vst_)[\w\-]{8,})'
)
_REVIEW_FIELDS = frozenset({
    'decision',
    'verdict',
    'outcome',
    'note',
    'reason',
    'reasons',
    'score',
    'checks',
    'findings',
    'passed',
    'reviewed_at',
    'status',
    'risk',
    'model',
    'name',
    'label',
    'message',
    'category',
    'code',
})


def public_reference(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() in ('http', 'https') and parsed.hostname:
            masked = urlsplit(mask_url(value))
            return masked._replace(
                netloc=masked.netloc.removeprefix('****@'),
                query='',
                fragment='',
            ).geturl()
        if (
            not parsed.netloc
            and not parsed.scheme
            and re.fullmatch(
                r'/api/(?:buyershow/assets|image-library/images|free-studio/(?:images|references))/[\w%:/.-]+',
                parsed.path,
            )
            and not any(part in ('.', '..') for part in parsed.path.split('/'))
        ):
            return parsed.path
    except ValueError:
        pass
    return ''


def public_text(text: str) -> str:
    return _SECRET.sub(
        '[已隐藏]',
        _URL.sub(lambda m: public_reference(m[0]) or '[已隐藏]', text),
    )


def public_review(value):
    if isinstance(value, dict):
        return {
            key: public_review(item)
            for key, item in value.items()
            if key in _REVIEW_FIELDS
        }
    if isinstance(value, list):
        return [public_review(item) for item in value]
    if isinstance(value, str):
        return public_text(value)
    return value


def source_options(snapshot: dict) -> dict:
    result = {}
    slots = snapshot.get('reference_slots')
    if (
        isinstance(slots, list)
        and len(slots) <= 32
        and slots
        and all(type(slot) is int and slot > 0 for slot in slots)
    ):
        result['reference_slots'] = slots
    slot = snapshot.get('borrow_source_slot')
    if type(slot) is int and slot > 0:
        result['borrow_source_slot'] = slot
    for key in ('review_model', 'preset_slot_id', 'output_size'):
        value = snapshot.get(key)
        if isinstance(value, str) and re.fullmatch(r'[\w./:-]{1,120}', value):
            result[key] = public_text(value)
    for key, allowed in (
        ('mode', ('single', 'triptych', 'edit', 'generate')),
        ('engine_mode', ('gateway', 'chatgpt_same_conv')),
        ('draw_count', ('1', '2', 'random')),
        ('aspect_ratio', ('1:1', '3:4', '9:16', '16:9')),
        ('text_mode', ('none', 'overlay')),
    ):
        if snapshot.get(key) in allowed:
            result[key] = snapshot[key]
    fission = snapshot.get('enable_fission')
    if type(fission) is bool:
        result['enable_fission'] = fission
    blocks = snapshot.get('text_blocks')
    if (
        isinstance(blocks, list)
        and 0 < len(blocks) <= 3
        and all(
            isinstance(block, dict)
            and block.get('type') in ('title', 'subtitle', 'tags')
            and isinstance(block.get('text'), str)
            and len(block['text']) <= 500
            for block in blocks
        )
    ):
        result['text_mode'] = 'overlay'
        result['text_blocks'] = [
            {'type': block['type'], 'text': public_text(block['text'])}
            for block in blocks
        ]
    return result
