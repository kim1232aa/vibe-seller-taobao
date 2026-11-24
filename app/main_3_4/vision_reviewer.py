"""Magpie chat-completions reviewer for 3:4 main-image candidates.

Honesty rule: a model that cannot see the image, or whose output cannot
be parsed, must yield ``NEEDS_HUMAN`` and must never yield ``PASS``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import re
from typing import Any

import httpx

from app import vision
from app.main_3_4.review import (
    VISION_CHECK_KEYS,
    AIReviewVerdict,
    VisionReviewInput,
    VisionReviewOutcome,
    parse_vision_response,
)

DEFAULT_REVIEW_MODEL = 'auto/gemini-4-hydrogen'
# 2026-11-24 magpie /v1/chat/completions on a real 3:4 main image:
# blind auto/deepseek-v4.1-flash prompt_tokens=127; real vision
# auto/grok-4.6=2678 and auto/gemini-4-hydrogen=9378. Below this
# threshold the image was not ingested.
IMAGE_INGEST_MIN_PROMPT_TOKENS = 500
KNOWN_NON_VISION_MODELS = frozenset({
    'auto/glm-5.3',
    'auto/deepseek-v4.1-flash',
})
KNOWN_IDENTITY_PREFIXES: tuple[str, ...] = (
    'Gemini is developed by Google.',
    "I'm Gemini, developed by Google.",
    'I am Gemini, developed by Google.',
)
_IDENTITY_TRAILING_PUNCT = '.!?:。！？：'
_DEFAULT_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/120.0.0.0 Safari/537.36'
)
MAGPIE_USER_AGENT = getattr(vision, 'MAGPIE_USER_AGENT', _DEFAULT_UA)
_MIME = {
    'png': 'image/png',
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'webp': 'image/webp',
    'gif': 'image/gif',
}
_REQUEST_TIMEOUT_S = 120.0

_JSON_SCHEMA_PROMPT = (
    'Reply with one JSON object only — no markdown, no code fences, no prose. '
    'Keys: verdict (pass|reject|needs_human), text_seen (every readable text '
    'string in the candidate image; [] only if there is truly none), product '
    '(short description of the product you see; empty only if blank), '
    'added_elements (string array of text, badges, stickers, or items ADDED '
    'in the candidate that did not exist in the original; [] if none), '
    'corrupted_original_text (string array of original text distorted, '
    'garbled, or damaged in the candidate; [] if none), reasons (string '
    'array), checks (booleans for '
    + ', '.join(VISION_CHECK_KEYS)
    + '). If you cannot see the image(s), do not invent contents.'
)

_PAIR_COMPARE_PROMPT = (
    '图 1 是原图（1:1 原主图），图 2 是 3:4 候选图。请对照图 1 审核图 2：'
    '原图上本来就有的文字、卖点、水印、角标和元素不算违规，不得因此判 reject；'
    '只有候选图相对原图新增或改动的才算违规。'
    '输出中必须把「新增文字/元素」（added_elements，对应 checks.no_extra_items '
    '与 checks.no_prohibited_overlay）和「原有文字被改坏」'
    '（corrupted_original_text，对应 checks.text_matches_original）分开记录。'
)

_SINGLE_IMAGE_PROMPT = (
    'Inspect this generated 3:4 product main image. Separate any added '
    'text/elements (added_elements -> no_extra_items / no_prohibited_overlay) '
    'from damaged/garbled original text (corrupted_original_text -> '
    'text_matches_original).'
)

_AI_STRICT_QC_ADDENDUM = (
    ' 额外严格核对（AI 生成候选）：'
    '1）无乱码（对应 text_matches_original）：逐字核对图 1 原有中文/数字/英文是否被改坏、'
    '缺笔、扭曲或变成乱码，以及是否出现原图没有的文字；'
    '2）货对版与无变形（对应 same_product、appearance_consistent、subject_intact、'
    'no_artifacts）：商品本体是否被改形、变色、换款、拉伸或明显缩小；'
    '3）无新增元素（对应 no_extra_items、no_prohibited_overlay）：是否新增了原图不存在的'
    '卖点文案、角标、价格、促销语、品牌或物体；'
    '4）接缝与色差检查：若采用原图上下文字带贴回，中间 AI 区域与上下边带衔接处是否存在'
    '明显接缝、断层、色差或重影（如有问题请写入 reasons 文本，不要新增 check key）。'
)


def build_review_prompt(
    review_input: VisionReviewInput,
    *,
    has_reference_image: bool,
) -> str:
    """Assemble the single authoritative review prompt for extend & AI slots."""
    lead = _PAIR_COMPARE_PROMPT if has_reference_image else _SINGLE_IMAGE_PROMPT
    is_strict = bool(review_input.strict_text_check) or (
        (review_input.generation_method or '').strip().lower() == 'ai'
    )
    parts = [lead, _JSON_SCHEMA_PROMPT]
    if is_strict:
        parts.append(_AI_STRICT_QC_ADDENDUM)
    if review_input.slot_index is not None:
        parts.append(f'Slot: #{review_input.slot_index}.')
    parts.append(f'Title: {review_input.title}')
    return ' '.join(parts)


require_https_base_url = vision.validate_magpie_base_url


def _reject_non_vision(model_id: str) -> None:
    if model_id in KNOWN_NON_VISION_MODELS:
        raise vision.VisionConfigError(
            f'review model {model_id!r} is a known non-vision id and '
            'cannot inspect pixels'
        )


def _needs_human(
    *reasons: str,
    model: str | None = None,
    raw_output: str | None = None,
) -> VisionReviewOutcome:
    return VisionReviewOutcome(
        verdict=AIReviewVerdict.NEEDS_HUMAN,
        reasons=tuple(r for r in reasons if r),
        model=model,
        raw_output=raw_output,
    )


def _resolve_review_model(explicit: str | None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ.get('MAGPIE_REVIEW_MODEL', '').strip()
    if env:
        return env
    cfg = vision.load_vision_config().get('review_model')
    if isinstance(cfg, str) and cfg.strip():
        return cfg.strip()
    return DEFAULT_REVIEW_MODEL


def _observation_text(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return any(str(item).strip() for item in value)
    return False


def _has_positive_observation(parsed: Mapping[str, Any]) -> bool:
    """True when the model named readable text or a product it saw."""
    if _observation_text(parsed.get('text_seen')):
        return True
    for key in ('product', 'product_description', 'description'):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return True
    return False


def _has_rejection_evidence(parsed: Mapping[str, Any]) -> bool:
    """True for an explicit REJECT backed by non-empty reasons."""
    raw_verdict = parsed.get('verdict')
    if not isinstance(raw_verdict, str):
        return False
    if raw_verdict.strip().lower() != AIReviewVerdict.REJECT.value:
        return False
    return _observation_text(parsed.get('reasons'))


def _message_content(payload: Mapping[str, Any]) -> str | None:
    choices = payload.get('choices')
    if not isinstance(choices, Sequence) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, Mapping):
        return None
    message = first.get('message')
    if not isinstance(message, Mapping):
        return None
    content = message.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, Sequence) and not isinstance(content, str | bytes):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping) and isinstance(item.get('text'), str):
                parts.append(item['text'])
            elif isinstance(item, str):
                parts.append(item)
        return '\n'.join(parts) if parts else None
    return None


def _prompt_tokens(payload: Mapping[str, Any]) -> int | None:
    usage = payload.get('usage')
    if not isinstance(usage, Mapping):
        return None
    raw = usage.get('prompt_tokens')
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return int(raw)


def _fenced_json_body(raw: str) -> str | None:
    """Return the body of a ``` / ```json fence, or None.

    A short preamble before the opening fence is allowed. Anything
    after the closing fence besides whitespace is not: that is prose
    wrapping a quoted example, not a JSON-only reply.
    """
    lines = raw.strip().splitlines()
    open_idx = None
    for i, line in enumerate(lines):
        marker = line.strip()
        if not marker.startswith('```'):
            continue
        tag = marker[3:].strip().lower()
        if tag in ('', 'json'):
            open_idx = i
            break
    if open_idx is None:
        return None
    close_idx = None
    for j in range(open_idx + 1, len(lines)):
        if lines[j].strip() == '```':
            close_idx = j
            break
    if close_idx is None:
        return None
    after = '\n'.join(lines[close_idx + 1 :])
    if after.strip():
        return None
    return '\n'.join(lines[open_idx + 1 : close_idx]).strip() or None


def _build_identity_prefix_regex() -> re.Pattern[str]:
    patterns: list[str] = []
    for item in KNOWN_IDENTITY_PREFIXES:
        stem = item.strip().rstrip(_IDENTITY_TRAILING_PUNCT).strip()
        if not stem:
            continue
        words = r'[ \t]+'.join(
            re.escape(part).replace("'", "['’]") for part in stem.split()
        )
        patterns.append(words)
    joined = '|'.join(patterns)
    punct = re.escape(_IDENTITY_TRAILING_PUNCT)
    return re.compile(
        r'^(?:' + joined + r')[' + punct + r']?(?=\s|$|\{|```)',
        re.IGNORECASE,
    )


_IDENTITY_PREFIX_RE = _build_identity_prefix_regex()


def _strip_known_identity_prefix(raw: str) -> str | None:
    """Strip one standalone known model identity prefix before JSON/fence.

    Returns ``raw`` unchanged when no whitelisted identity declaration is
    present. Returns ``None`` when a declaration is followed by non-JSON /
    non-fenced prose so extra prose after the disclaimer cannot smuggle
    an embedded example through.
    """
    stripped = raw.lstrip()
    match = _IDENTITY_PREFIX_RE.match(stripped)
    if match is None:
        return raw
    rest = stripped[match.end() :].lstrip()
    if rest.startswith(('{', '```')):
        return rest
    return None


def _json_candidate(raw: str) -> str | None:
    """Accept a JSON-only reply, optionally wrapped in a markdown fence.

    A single standalone whitelisted model identity prefix is stripped
    first when followed directly by a JSON object or markdown fence.
    Embedded JSON inside a refusal or other prose is not a candidate:
    digging it out would turn "I cannot see the image" plus an example
    object into a fake PASS.
    """
    unprefixed = _strip_known_identity_prefix(raw)
    if unprefixed is None:
        return None
    stripped = unprefixed.strip()
    if not stripped:
        return None
    if stripped[0] in '{[':
        return stripped
    return _fenced_json_body(stripped)


def _loads_json_object(raw: str) -> Mapping[str, Any] | None:
    candidate = _json_candidate(raw)
    if not candidate:
        return None
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return None
    if isinstance(parsed, Mapping):
        return parsed
    return None


def _read_local_image(path: Path) -> bytes | None:
    try:
        if not path.is_file():
            return None
        return path.read_bytes()
    except OSError:
        return None


async def _as_image_url(candidate: str) -> str | None:
    raw = (candidate or '').strip()
    if not raw:
        return None
    if raw.startswith('//'):
        return f'https:{raw}'
    if raw.startswith(('https://', 'data:')):
        return raw
    if raw.startswith('http://'):
        return None
    path = Path(raw)
    data = await asyncio.to_thread(_read_local_image, path)
    if data is None:
        return None
    suffix = path.suffix.lstrip('.').lower() or 'png'
    mime = _MIME.get(suffix, 'image/png')
    b64 = base64.b64encode(data).decode('ascii')
    return f'data:{mime};base64,{b64}'


async def _resolve_reference_image_url(
    reference_images: Sequence[str],
) -> str | None:
    for ref in reference_images:
        if not isinstance(ref, str) or not ref.strip():
            continue
        url = await _as_image_url(ref)
        if url:
            return url
    return None


class MagpieVisionReviewer:
    """VisionReviewer that POSTs Magpie ``/v1/chat/completions``."""

    supports_image_input = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        client: Any = None,
        client_factory: Any = None,
        prompt_token_threshold: int = IMAGE_INGEST_MIN_PROMPT_TOKENS,
    ) -> None:
        if model:
            _reject_non_vision(model.strip())
        if base_url is not None:
            base_url = require_https_base_url(base_url)
        self._api_key = api_key
        self._base_url = base_url
        self._model = model.strip() if model else None
        self._client = client
        self._client_factory = client_factory
        self._threshold = prompt_token_threshold
        self.model = self._model or DEFAULT_REVIEW_MODEL

    def _key(self) -> str | None:
        if self._api_key is not None:
            return self._api_key.strip() or None
        return vision.get_magpie_api_key()

    def _base(self) -> str | None:
        if self._base_url is not None:
            return self._base_url
        return vision.get_magpie_base_url()

    async def _post(
        self, url: str, headers: dict[str, str], body: dict[str, Any]
    ) -> Any:
        if self._client is not None:
            return await self._client.post(url, headers=headers, json=body)
        factory = self._client_factory or httpx.AsyncClient
        async with factory(timeout=_REQUEST_TIMEOUT_S) as client:
            return await client.post(url, headers=headers, json=body)

    async def inspect(self, review_input: VisionReviewInput) -> Any:
        """POST original + candidate image; never map a blind reply to PASS."""
        model = _resolve_review_model(self._model)
        _reject_non_vision(model)
        self.model = model
        base = self._base()
        if base:
            base = require_https_base_url(base)
        key = self._key()
        if not key:
            return _needs_human('missing_api_key', model=model)
        if not base:
            return _needs_human('missing_base_url', model=model)
        image_url = await _as_image_url(review_input.candidate_image_path)
        if not image_url:
            return _needs_human('image_not_found', model=model)
        ref_url = await _resolve_reference_image_url(
            review_input.reference_images
        )
        prompt_text = build_review_prompt(
            review_input, has_reference_image=bool(ref_url)
        )
        # Fixed image order: Image 1 = original 1:1 reference, Image 2 = 3:4 candidate.
        content_parts: list[dict[str, Any]] = [
            {'type': 'text', 'text': prompt_text}
        ]
        if ref_url:
            content_parts.append({
                'type': 'image_url',
                'image_url': {'url': ref_url},
            })
        content_parts.append({
            'type': 'image_url',
            'image_url': {'url': image_url},
        })
        body = {
            'model': model,
            'messages': [
                {
                    'role': 'user',
                    'content': content_parts,
                }
            ],
        }
        headers = {
            'Authorization': f'Bearer {key}',
            'User-Agent': MAGPIE_USER_AGENT,
        }
        try:
            resp = await self._post(
                f'{base}/v1/chat/completions', headers, body
            )
        except httpx.TimeoutException:
            return _needs_human('timeout', model=model)
        except httpx.RequestError as exc:
            return _needs_human(f'http_error:{type(exc).__name__}', model=model)
        return self._outcome_from_response(resp, model=model)

    def _outcome_from_response(
        self, resp: Any, *, model: str
    ) -> VisionReviewOutcome:
        status = getattr(resp, 'status_code', None)
        if isinstance(status, int) and status != 200:
            return _needs_human(f'http_error:{status}', model=model)
        try:
            payload = resp.json()
        except ValueError:
            raw = getattr(resp, 'text', None)
            return _needs_human(
                'unparseable_vision_response',
                model=model,
                raw_output=raw if isinstance(raw, str) else None,
            )
        if not isinstance(payload, Mapping):
            return _needs_human('unparseable_vision_response', model=model)
        tokens = _prompt_tokens(payload)
        if tokens is None or tokens < self._threshold:
            return _needs_human('image_not_ingested', model=model)
        content = _message_content(payload)
        if content is None:
            return _needs_human('unparseable_vision_response', model=model)
        parsed = _loads_json_object(content)
        if parsed is None:
            return _needs_human(
                'unparseable_vision_response',
                model=model,
                raw_output=content,
            )
        # Asymmetry: PASS needs a positive observation. REJECT may
        # proceed on reasons alone once ingest tokens already cleared
        # the threshold. blind_empty_json is only for no usable signal.
        positive = _has_positive_observation(parsed)
        if not positive and not _has_rejection_evidence(parsed):
            return _needs_human(
                'blind_empty_json',
                model=model,
                raw_output=content,
            )
        parsed_out = parse_vision_response(parsed, model=model)
        if parsed_out.verdict is AIReviewVerdict.PASS and not positive:
            return _needs_human(
                'blind_empty_json',
                model=model,
                raw_output=content,
            )
        if parsed_out.verdict not in (
            AIReviewVerdict.PASS,
            AIReviewVerdict.REJECT,
        ):
            return VisionReviewOutcome(
                verdict=AIReviewVerdict.NEEDS_HUMAN,
                reasons=parsed_out.reasons or ('needs_human',),
                checks=parsed_out.checks,
                added_elements=parsed_out.added_elements,
                corrupted_original_text=parsed_out.corrupted_original_text,
                model=parsed_out.model or model,
                raw_output=content,
            )
        return VisionReviewOutcome(
            verdict=parsed_out.verdict,
            reasons=parsed_out.reasons,
            checks=parsed_out.checks,
            added_elements=parsed_out.added_elements,
            corrupted_original_text=parsed_out.corrupted_original_text,
            model=parsed_out.model or model,
            raw_output=content,
        )
