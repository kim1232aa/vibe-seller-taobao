"""Refuse vision models that cannot see the image they are sent.

Some gateway routes accept ``image_url`` parts and still answer from text
alone. On 2026-12-03 Magpie's ``auto/qwen4-max`` named a solid red square
"White" and wrote briefs for a tote bag and a hoodie when shown a nose-strip
box, so the generated main image showed an unrelated product. A one-off
probe with a solid red square catches this before any paid generation or
review verdict depends on the model.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import re
import time

import httpx
from PIL import Image

from app import vision

PROBE_PROMPT = (
    'What single colour fills this image? Answer with one English word.'
)
PROBE_TIMEOUT_S = 60.0
CACHE_TTL_S = 6 * 3600.0

_RED_WORD = re.compile(r'\bred\b', re.IGNORECASE)
_OTHER_COLOURS = re.compile(
    r'\b(white|black|grey|gray|blue|green|yellow|orange|pink|purple|'
    r'brown|beige|transparent|none)\b|白|黑|灰|蓝|绿|黄|橙|粉|紫|棕',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SightResult:
    sees: bool | None
    answer: str = ''


_cache: dict[tuple[str, str], tuple[float, SightResult]] = {}
_probe_png: str | None = None


def clear_cache() -> None:
    _cache.clear()


def names_red(answer: str) -> bool:
    text = (answer or '').strip()
    if not text:
        return False
    said_red = bool(_RED_WORD.search(text)) or '红' in text
    return said_red and not _OTHER_COLOURS.search(text)


def _probe_url() -> str:
    global _probe_png
    if _probe_png is None:
        buf = io.BytesIO()
        Image.new('RGB', (256, 256), (220, 20, 20)).save(buf, format='PNG')
        _probe_png = 'data:image/png;base64,' + base64.b64encode(
            buf.getvalue()
        ).decode()
    return _probe_png


def _answer_text(resp: httpx.Response) -> str | None:
    try:
        content = resp.json()['choices'][0]['message']['content']
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    if isinstance(content, list):
        content = ''.join(
            p.get('text', '') for p in content if isinstance(p, dict)
        )
    return str(content or '')


async def check_model_sees(
    model: str,
    *,
    base: str,
    keys: list[str],
    gateway_model: str,
    client: httpx.AsyncClient | None = None,
) -> SightResult:
    """``sees`` is True/False from a real answer, None when unknown.

    Only real answers are cached: a timeout or 5xx says nothing about
    whether the model can see, so the next call probes again.
    """
    cache_key = (base.rstrip('/'), model)
    hit = _cache.get(cache_key)
    if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
        return hit[1]
    body = {
        'model': gateway_model,
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'text', 'text': PROBE_PROMPT},
                {'type': 'image_url', 'image_url': {'url': _probe_url()}},
            ],
        }],
    }
    headers = {'User-Agent': vision.MAGPIE_USER_AGENT}
    if keys:
        headers['Authorization'] = f'Bearer {keys[0]}'
    url = f'{base.rstrip("/")}/v1/chat/completions'
    try:
        if client is not None:
            resp = await client.post(url, headers=headers, json=body)
        else:
            async with httpx.AsyncClient(
                timeout=PROBE_TIMEOUT_S,
                trust_env=not vision.magpie_is_loopback(base),
            ) as own:
                resp = await own.post(url, headers=headers, json=body)
    except (httpx.HTTPError, TimeoutError):
        return SightResult(sees=None)
    if resp.status_code != 200:
        return SightResult(sees=None)
    answer = _answer_text(resp)
    if answer is None:
        return SightResult(sees=None)
    result = SightResult(sees=names_red(answer), answer=answer.strip()[:80])
    _cache[cache_key] = (time.monotonic(), result)
    return result


def blind_model_message(model: str, answer: str) -> str:
    return (
        f'模型 {model} 看不到图片（看图自检：纯红色测试图被答成 '
        f'“{answer}”），已停止，避免按错误描述生图或给出假审核结论。'
        '请在工作台换一个审核/看图模型，例如 auto/gemini-3.8-flash。'
    )
