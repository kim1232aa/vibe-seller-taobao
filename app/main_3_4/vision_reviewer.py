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
from app.main_3_4.concurrency import make_loop_semaphore
from app.main_3_4.review import (
    VISION_CHECK_KEYS,
    AIReviewVerdict,
    VisionReviewInput,
    VisionReviewOutcome,
    parse_vision_response,
)

# 2026-11-24 magpie /v1/chat/completions on a real 3:4 main image:
# blind auto/deepseek-v4.1-flash prompt_tokens=127; real vision
# auto/grok-4.6=2678 and auto/gemini-4-hydrogen=9378. Below this
# threshold the image was not ingested.
IMAGE_INGEST_MIN_PROMPT_TOKENS = 500
KNOWN_NON_VISION_MODELS = frozenset({
    'auto/glm-5.3',
    'auto/deepseek-v4.1-flash',
    # 2026-11-26 probe on a real pair: replied "我是一个仅支持文本的模型"
    'auto/gpt-6.1-sol',
    'auto/gpt-6.1-terra',
})
# Reviewer ids that passed a 3-pair probe on 2026-11-26 (kept product
# passed, dropped selling point rejected, mismatched pair rejected). The
# first entry is the default.
VERIFIED_REVIEW_MODEL_IDS: tuple[str, ...] = (
    'auto/gemini-4-hydrogen',
    'auto/gpt-6-astra',
    'auto/gpt-6-luna',
    'auto/grok-4.7',
    'auto/qwen4-max',
    'auto/gemini-3.8-flash',
    'auto/kimi-k3.1-pro',
    'auto/deepseek-v4-pro',
    'auto/minimax-m3.1-flash',
    'auto/doubao-seed-2.1-pro',
    'auto/step-5-preview',
)
DEFAULT_REVIEW_MODEL = VERIFIED_REVIEW_MODEL_IDS[0]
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
# Wall-clock ceiling for one candidate's review call, for the same reason
# as AI_SLOT_DEADLINE_S: _REQUEST_TIMEOUT_S is per phase, not a total. A
# timed-out review yields NEEDS_HUMAN (the image was never judged), never
# PASS. Real two-image reviews took 5-50s on 2026-11-26.
REVIEW_DEADLINE_S = 150.0
DEFAULT_REVIEW_CONCURRENCY = 8
REVIEW_CONCURRENCY_ENV = 'VIBE_MAIN_3_4_REVIEW_CONCURRENCY'
get_review_semaphore = make_loop_semaphore(
    REVIEW_CONCURRENCY_ENV, DEFAULT_REVIEW_CONCURRENCY
)

_JSON_SCHEMA_PROMPT = (
    'Reply with one JSON object only — no markdown, no code fences, no prose. '
    'Keys: verdict (pass|reject|needs_human), '
    'original_subject (the product(s) you see in image 1: what, how many, '
    'style, colour, pattern; empty only if there is no reference image), '
    'candidate_subject (the product(s) you see in the last image), '
    'subject_same (boolean: the candidate product is the same as the '
    'original in kind, count, style, colour and pattern), '
    'original_text (every readable text string in the original), '
    'candidate_text (every readable text string in the candidate), '
    'text_same (boolean: every original string is still present and intact '
    'in the candidate), '
    'added_elements (string array of text, badges, stickers, or items ADDED '
    'in the candidate that did not exist in the original; [] if none), '
    'corrupted_original_text (string array of original text distorted, '
    'garbled, or damaged in the candidate; [] if none), reasons (string '
    'array), checks (booleans for '
    + ', '.join(VISION_CHECK_KEYS)
    + '). If you cannot see the image(s), do not invent contents.'
)

# Consistency with the original comes first. A candidate that lost or
# changed the product, or dropped a selling point, is rejected outright;
# layout polish, seams and watermarks are secondary.
_PAIR_COMPARE_PROMPT = (
    '图 1 是原图（1:1 原主图），图 2 是根据图 1 生成的 3:4 候选图。'
    '审核第一要务是候选图与原图的一致性，按以下顺序判断：'
    '1）商品主体一致：候选图里的商品必须还是原图那一件/那几件，数量、款式、颜色、'
    '图案、形状都相同。主体缺失、被替换、数量变化、款式或颜色改变，判 reject。'
    '2）卖点一致：原图上的文字、标签、角标是商品卖点，必须全部保留且没有被改坏、'
    '缺笔或变成乱码。原图文字缺失或被改坏，判 reject。'
    '3）没有新增：候选图不得出现原图没有的文字、价格、促销语、品牌或物体；'
    '有新增判 reject。'
    '原图本来就有的文字、水印和角标不算新增，不得因此判 reject。'
    '画幅从 1:1 变成 3:4、背景延展、商品位置和留白变化都正常，不算差异。'
    '先分别写出两张图各自的商品主体和全部文字，再逐项比对，最后给结论。'
    '原图文字保留完整、商品一致、无新增的，判 pass。'
    '确实看不清图片或无法判断的，判 needs_human，不要猜。'
)

_SINGLE_IMAGE_PROMPT = (
    'You are given one generated 3:4 product main image, with no original to '
    'compare it against. Judge what you can actually see in it: is the '
    'product fully in frame, undistorted, not obviously a partial view, and '
    'free of garbled or broken text? You cannot verify consistency with the '
    'original, so say so and never claim it. Do not invent a verdict on '
    'anything you cannot observe.'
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
    reference_count: int = 1,
) -> str:
    """Assemble the single authoritative review prompt for extend & AI slots."""
    target_aspect = (review_input.target_aspect or '3:4').strip()
    if not has_reference_image:
        lead = _SINGLE_IMAGE_PROMPT
    elif reference_count > 1 or target_aspect == '1:1':
        ref_desc = (
            f'前 {reference_count} 张图是原商品的 1:1 参考主图，最后一张（第 {reference_count + 1} 张）'
            if reference_count > 1
            else '图 1 是原图（1:1 原主图），图 2 '
        )
        lead = (
            f'{ref_desc}是根据参考图新生成的 {target_aspect} 候选图。'
            '审核第一要务是候选图与原参考图商品的一致性，按以下顺序判断：'
            '1）商品主体一致：候选图里的商品必须还是参考图那一款商品，'
            '款式、颜色、材质、图案、核心特征一致；改用互补新角度/构图属于正常，'
            '但主体缺失、被替换、款式或颜色改变，判 reject。'
            '2）文字与卖点一致：保留的原有文字、标签、角标必须清晰无乱码；'
            '出现缺笔、畸变或乱码，判 reject。'
            '3）没有新增：候选图不得出现参考图没有的促销语、价格、品牌或无关物体；'
            '有新增判 reject。'
            '先分别写出参考图和候选图各自的商品主体与文字，再比对给结论。'
            '一致且无新增、无乱码判 pass；确实看不清判 needs_human。'
        )
    else:
        lead = _PAIR_COMPARE_PROMPT
    is_strict = bool(review_input.strict_text_check) or (
        (review_input.generation_method or '').strip().lower() == 'ai'
    )
    parts = [lead, _JSON_SCHEMA_PROMPT]
    if is_strict:
        parts.append(_AI_STRICT_QC_ADDENDUM)
    if review_input.slot_index is not None:
        parts.append(f'Slot: #{review_input.slot_index} ({target_aspect}).')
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
    for key in (
        'product',
        'product_description',
        'description',
        'original_subject',
        'candidate_subject',
    ):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return True
    for key in ('original_text', 'candidate_text'):
        if _observation_text(parsed.get(key)):
            return True
    return False


# A model that described a difference but still said PASS contradicts
# itself. These keys describe consistency with the original, so a false
# value is a rejection on its own.
_CONSISTENCY_FALSE_REASONS: tuple[tuple[str, str], ...] = (
    ('subject_same', 'subject_changed'),
    ('text_same', 'original_text_missing_or_damaged'),
)


def _consistency_violations(parsed: Mapping[str, Any]) -> tuple[str, ...]:
    """Keys the model set to false that rule out a PASS."""
    out: list[str] = []
    for key, reason in _CONSISTENCY_FALSE_REASONS:
        if parsed.get(key) is False:
            out.append(reason)
    return tuple(out)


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


async def _resolve_reference_image_urls(
    reference_images: Sequence[str],
) -> list[str]:
    resolved: list[str] = []
    for ref in reference_images:
        if not isinstance(ref, str) or not ref.strip():
            continue
        url = await _as_image_url(ref)
        if url:
            resolved.append(url)
    return resolved


async def _resolve_reference_image_url(
    reference_images: Sequence[str],
) -> str | None:
    urls = await _resolve_reference_image_urls(reference_images)
    return urls[0] if urls else None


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
        ref_urls = await _resolve_reference_image_urls(
            review_input.reference_images
        )
        if not ref_urls and review_input.reference_images:
            # References were named but none could be read (unreachable CDN,
            # http://, missing file). That is the silent downgrade this guard
            # exists for: a review with no original cannot judge consistency,
            # so it goes to a person with the reason instead of comparing
            # against nothing. A caller that passes NO reference has chosen
            # the single-image path deliberately and keeps it.
            return _needs_human('reference_image_unavailable', model=model)
        prompt_text = build_review_prompt(
            review_input,
            has_reference_image=bool(ref_urls),
            reference_count=len(ref_urls),
        )
        # Fixed image order: Images 1..N = original 1:1 reference(s), last = candidate.
        content_parts: list[dict[str, Any]] = [
            {'type': 'text', 'text': prompt_text}
        ]
        for ref_url in ref_urls:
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
            async with get_review_semaphore():
                resp = await asyncio.wait_for(
                    self._post(f'{base}/v1/chat/completions', headers, body),
                    timeout=REVIEW_DEADLINE_S,
                )
        except TimeoutError:
            # wait_for's own deadline: httpx's per-phase timeout resets on
            # every byte, so a trickling gateway could otherwise hold the
            # slot in "ai_reviewing" indefinitely.
            return _needs_human('timeout', model=model)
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
        # What the model described beats what it concluded: a product or
        # selling point it reported as changed is a rejection even when it
        # still wrote PASS, and never a deferral to a human.
        violations = _consistency_violations(parsed)
        if violations and parsed_out.verdict is not AIReviewVerdict.REJECT:
            return VisionReviewOutcome(
                verdict=AIReviewVerdict.REJECT,
                reasons=violations + parsed_out.reasons,
                checks=parsed_out.checks,
                added_elements=parsed_out.added_elements,
                corrupted_original_text=parsed_out.corrupted_original_text,
                model=parsed_out.model or model,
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
