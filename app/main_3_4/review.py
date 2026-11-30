"""Two-layer AI review for 3:4 main-image candidates."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from app.main_3_4.image_decode import (
    PNG_SIGNATURE,
    CorruptImageError,
    ReviewFormat,
    decode_image_bytes,
)
from app.main_3_4.qianniu_spec import VERIFIED_MODAL_MAX_BYTES
from app.main_3_4.state import AIOutcome
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    ImageAspect,
    image_aspect,
)

MIN_WIDTH = 750
MIN_HEIGHT = 1000
CONSERVATIVE_MAX_BYTES = 3 * 1024 * 1024  # 3 MB legacy fallback when unhinted
# 2026-11 真店弹层实测上限为 20MB（「比例为3:4，图片大小不超过20MB」 /
# 「文件大小不超过20MB」），替代旧 3MB 保守假设，避免 1440x1920 高清 PNG 被误拒。
DEFAULT_MAX_BYTES = VERIFIED_MODAL_MAX_BYTES
SUPPORTED_IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg'})

# Text-bearing main images risk character distortion (e.g. garbled quantity or
# grade badges) and subject shrinkage when fed wholesale to image-edit models.
# First version uses zero-edit border extension; any AI edit must crop text
# bands first per upstream SOP.
TEXT_OVERLAY_POLICY = 'zero_edit_outpaint_first'

VISION_CHECK_KEYS: tuple[str, ...] = (
    'subject_intact',
    'same_product',
    'appearance_consistent',
    'text_matches_original',
    'no_extra_items',
    'no_prohibited_overlay',
    'no_artifacts',
)

AIReviewVerdict = AIOutcome


class DeterministicCheckResult(BaseModel):
    """Layer-1 deterministic inspection outcome."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    reasons: tuple[str, ...] = ()
    width: int | None = None
    height: int | None = None
    image_format: ReviewFormat | None = None
    size_bytes: int | None = None
    aspect: ImageAspect | None = None
    is_blank: bool | None = None


class VisionCheckItem(BaseModel):
    """One structured question from design §7.2."""

    model_config = ConfigDict(frozen=True)

    key: str
    passed: bool | None = None
    reason: str | None = None


class VisionReviewInput(BaseModel):
    """Inputs supplied to a vision-capable reviewer."""

    model_config = ConfigDict(frozen=True)

    item_id: str
    title: str
    candidate_image_path: str
    reference_images: tuple[str, ...] = ()
    slot_index: int | None = None
    generation_method: str | None = None
    strict_text_check: bool = False
    target_aspect: str = '3:4'


class VisionReviewOutcome(BaseModel):
    """Layer-2 vision review outcome; defaults safely to NEEDS_HUMAN."""

    model_config = ConfigDict(frozen=True)

    verdict: AIReviewVerdict
    reasons: tuple[str, ...] = ()
    checks: tuple[VisionCheckItem, ...] = ()
    added_elements: tuple[str, ...] = ()
    corrupted_original_text: tuple[str, ...] = ()
    model: str | None = None
    raw_output: str | None = None


class AIReviewResult(BaseModel):
    """Combined two-layer AI review verdict."""

    model_config = ConfigDict(frozen=True)

    verdict: AIReviewVerdict
    deterministic: DeterministicCheckResult
    vision: VisionReviewOutcome | None = None
    reasons: tuple[str, ...] = ()


class VisionReviewer(Protocol):
    """Pluggable vision model adapter for layer-2 image inspection."""

    supports_image_input: bool

    async def inspect(self, review_input: VisionReviewInput) -> Any: ...


def check_image_bytes(
    data: bytes,
    *,
    filename: str | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    solid_tolerance: int = 2,
    expected_aspect: ImageAspect = ImageAspect.PORTRAIT,
) -> DeterministicCheckResult:
    """Run layer-1 deterministic validation on raw image bytes."""
    size_bytes = len(data)
    if size_bytes == 0:
        return DeterministicCheckResult(
            ok=False,
            reasons=('empty_file',),
            size_bytes=0,
        )

    reasons: list[str] = []
    if size_bytes > max_bytes:
        reasons.append('file_too_large')

    if filename:
        suffix = Path(filename).suffix.lower()
        if suffix and suffix not in SUPPORTED_IMAGE_SUFFIXES:
            reasons.append('unsupported_format')

    detected_format: ReviewFormat | None = None
    if data.startswith(PNG_SIGNATURE):
        detected_format = ReviewFormat.PNG
    elif data.startswith(b'\xff\xd8\xff'):
        detected_format = ReviewFormat.JPEG
    elif 'unsupported_format' not in reasons:
        reasons.append('unsupported_format')
        return DeterministicCheckResult(
            ok=False,
            reasons=tuple(reasons),
            size_bytes=size_bytes,
        )

    try:
        decoded = decode_image_bytes(data, solid_tolerance=solid_tolerance)
        detected_format = decoded.image_format
    except CorruptImageError as exc:
        if 'Unsupported format' in str(exc):
            if 'unsupported_format' not in reasons:
                reasons.append('unsupported_format')
        else:
            reasons.append('undecodable_image')
        return DeterministicCheckResult(
            ok=False,
            reasons=tuple(reasons),
            image_format=detected_format,
            size_bytes=size_bytes,
        )

    aspect = image_aspect(decoded.width, decoded.height, tolerance)
    if expected_aspect == ImageAspect.SQUARE:
        if aspect != ImageAspect.SQUARE:
            reasons.append('wrong_aspect_ratio')
        min_w, min_h = MIN_WIDTH, MIN_WIDTH
    else:
        if aspect == ImageAspect.SQUARE:
            reasons.append('square_aspect_for_3_4_slot')
        elif aspect != ImageAspect.PORTRAIT:
            reasons.append('wrong_aspect_ratio')
        min_w, min_h = MIN_WIDTH, MIN_HEIGHT

    if decoded.width < min_w or decoded.height < min_h:
        reasons.append('undersized_image')

    if decoded.is_blank:
        reasons.append('blank_or_solid_image')

    return DeterministicCheckResult(
        ok=not reasons,
        reasons=tuple(reasons),
        width=decoded.width,
        height=decoded.height,
        image_format=detected_format,
        size_bytes=size_bytes,
        aspect=aspect,
        is_blank=decoded.is_blank,
    )


def check_image_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    solid_tolerance: int = 2,
    expected_aspect: ImageAspect = ImageAspect.PORTRAIT,
) -> DeterministicCheckResult:
    """Read *path* and run layer-1 deterministic image checks."""
    file_path = Path(path)
    try:
        if not file_path.is_file():
            return DeterministicCheckResult(
                ok=False, reasons=('image_not_found',)
            )
        data = file_path.read_bytes()
    except OSError:
        return DeterministicCheckResult(ok=False, reasons=('image_unreadable',))
    return check_image_bytes(
        data,
        filename=file_path.name,
        max_bytes=max_bytes,
        tolerance=tolerance,
        solid_tolerance=solid_tolerance,
        expected_aspect=expected_aspect,
    )


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith('```') and stripped.endswith('```'):
        lines = stripped.splitlines()
        if len(lines) >= 2:
            return '\n'.join(lines[1:-1]).strip()
    return stripped


def _parse_checks(raw_checks: Any) -> tuple[VisionCheckItem, ...]:
    items: list[VisionCheckItem] = []
    if isinstance(raw_checks, Mapping):
        for key, value in raw_checks.items():
            if isinstance(value, bool):
                items.append(VisionCheckItem(key=str(key), passed=value))
            elif isinstance(value, Mapping):
                passed = value.get('passed')
                items.append(
                    VisionCheckItem(
                        key=str(key),
                        passed=passed if isinstance(passed, bool) else None,
                        reason=(
                            str(value['reason'])
                            if value.get('reason') is not None
                            else None
                        ),
                    )
                )
    elif isinstance(raw_checks, Sequence) and not isinstance(
        raw_checks, str | bytes
    ):
        for entry in raw_checks:
            if isinstance(entry, VisionCheckItem):
                items.append(entry)
            elif isinstance(entry, Mapping) and entry.get('key'):
                passed = entry.get('passed')
                items.append(
                    VisionCheckItem(
                        key=str(entry['key']),
                        passed=passed if isinstance(passed, bool) else None,
                        reason=(
                            str(entry['reason'])
                            if entry.get('reason') is not None
                            else None
                        ),
                    )
                )
    return tuple(items)


def _parse_str_tuple(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        stripped = raw.strip()
        return (stripped,) if stripped else ()
    if isinstance(raw, Sequence) and not isinstance(raw, str | bytes):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return ()


def parse_vision_response(
    raw: Any,
    *,
    model: str | None = None,
) -> VisionReviewOutcome:
    """Strictly parse vision output; anything unparseable yields NEEDS_HUMAN."""
    if isinstance(raw, VisionReviewOutcome):
        if raw.verdict == AIReviewVerdict.PASS and any(
            c.passed is False for c in raw.checks
        ):
            return VisionReviewOutcome(
                verdict=AIReviewVerdict.NEEDS_HUMAN,
                reasons=('vision_verdict_contradicts_failed_checks',),
                checks=raw.checks,
                added_elements=raw.added_elements,
                corrupted_original_text=raw.corrupted_original_text,
                model=raw.model or model,
                raw_output=raw.raw_output,
            )
        return raw

    raw_text = raw if isinstance(raw, str) else None
    parsed: Any = raw
    if isinstance(raw, str):
        candidate = _strip_code_fence(raw)
        if not candidate:
            return VisionReviewOutcome(
                verdict=AIReviewVerdict.NEEDS_HUMAN,
                reasons=('empty_vision_response',),
                model=model,
                raw_output=raw_text,
            )
        try:
            parsed = json.loads(candidate)
        except ValueError:
            return VisionReviewOutcome(
                verdict=AIReviewVerdict.NEEDS_HUMAN,
                reasons=('unparseable_vision_response',),
                model=model,
                raw_output=raw_text,
            )

    if not isinstance(parsed, Mapping):
        return VisionReviewOutcome(
            verdict=AIReviewVerdict.NEEDS_HUMAN,
            reasons=('unparseable_vision_response',),
            model=model,
            raw_output=raw_text,
        )

    raw_verdict = parsed.get('verdict')
    if not isinstance(raw_verdict, str):
        return VisionReviewOutcome(
            verdict=AIReviewVerdict.NEEDS_HUMAN,
            reasons=('missing_vision_verdict',),
            model=model,
            raw_output=raw_text,
        )
    normalized = raw_verdict.strip().lower()
    if normalized not in (
        AIReviewVerdict.PASS.value,
        AIReviewVerdict.REJECT.value,
        AIReviewVerdict.NEEDS_HUMAN.value,
    ):
        return VisionReviewOutcome(
            verdict=AIReviewVerdict.NEEDS_HUMAN,
            reasons=('invalid_vision_verdict',),
            model=model,
            raw_output=raw_text,
        )

    verdict = AIReviewVerdict(normalized)
    checks = _parse_checks(parsed.get('checks'))
    added_elements = _parse_str_tuple(
        parsed.get('added_elements')
        if parsed.get('added_elements') is not None
        else parsed.get('new_text_or_elements')
    )
    corrupted_original_text = _parse_str_tuple(
        parsed.get('corrupted_original_text')
        if parsed.get('corrupted_original_text') is not None
        else parsed.get('original_text_damaged')
    )
    raw_reasons = parsed.get('reasons')
    reasons: list[str] = []
    if isinstance(raw_reasons, Sequence) and not isinstance(
        raw_reasons, str | bytes
    ):
        reasons.extend(str(r).strip() for r in raw_reasons if str(r).strip())
    single_reason = parsed.get('reason')
    if isinstance(single_reason, str) and single_reason.strip():
        reasons.append(single_reason.strip())

    if verdict == AIReviewVerdict.PASS and any(
        c.passed is False for c in checks
    ):
        return VisionReviewOutcome(
            verdict=AIReviewVerdict.NEEDS_HUMAN,
            reasons=('vision_verdict_contradicts_failed_checks',),
            checks=checks,
            added_elements=added_elements,
            corrupted_original_text=corrupted_original_text,
            model=str(parsed.get('model') or model or '') or None,
            raw_output=raw_text,
        )

    if verdict == AIReviewVerdict.REJECT and not reasons:
        if added_elements:
            reasons.append(f'added_elements: {", ".join(added_elements)}')
        if corrupted_original_text:
            reasons.append(
                'corrupted_original_text: ' + ', '.join(corrupted_original_text)
            )
        if not reasons:
            failed_reasons = [
                c.reason or f'failed:{c.key}'
                for c in checks
                if c.passed is False
            ]
            reasons.extend(failed_reasons or ['vision_rejected'])

    return VisionReviewOutcome(
        verdict=verdict,
        reasons=tuple(reasons),
        checks=checks,
        added_elements=added_elements,
        corrupted_original_text=corrupted_original_text,
        model=str(parsed.get('model') or model or '') or None,
        raw_output=raw_text,
    )


async def run_vision_review(
    review_input: VisionReviewInput,
    reviewer: VisionReviewer | None = None,
) -> VisionReviewOutcome:
    """Invoke a vision model if capable, otherwise require human review."""
    if reviewer is None:
        return VisionReviewOutcome(
            verdict=AIReviewVerdict.NEEDS_HUMAN,
            reasons=('vision_reviewer_unavailable',),
        )
    model_name = getattr(reviewer, 'model', None)
    if not getattr(reviewer, 'supports_image_input', False):
        return VisionReviewOutcome(
            verdict=AIReviewVerdict.NEEDS_HUMAN,
            reasons=('model_cannot_take_image_input',),
            model=model_name,
        )
    try:
        raw = await reviewer.inspect(review_input)
    except Exception:
        return VisionReviewOutcome(
            verdict=AIReviewVerdict.NEEDS_HUMAN,
            reasons=('vision_review_error',),
            model=model_name,
        )
    return parse_vision_response(raw, model=model_name)


async def run_ai_review(
    image_path: str | Path,
    *,
    item_id: str,
    title: str,
    reference_images: Sequence[str] = (),
    reviewer: VisionReviewer | None = None,
    slot_index: int | None = None,
    generation_method: str | None = None,
    strict_text_check: bool = False,
    target_aspect: str = '3:4',
    max_bytes: int = DEFAULT_MAX_BYTES,
    tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    solid_tolerance: int = 2,
) -> AIReviewResult:
    """Execute deterministic checks first, then vision review if they pass."""
    expected_aspect = (
        ImageAspect.SQUARE if target_aspect == '1:1' else ImageAspect.PORTRAIT
    )
    deterministic = await asyncio.to_thread(
        check_image_file,
        image_path,
        max_bytes=max_bytes,
        tolerance=tolerance,
        solid_tolerance=solid_tolerance,
        expected_aspect=expected_aspect,
    )
    if not deterministic.ok:
        return AIReviewResult(
            verdict=AIReviewVerdict.REJECT,
            deterministic=deterministic,
            vision=None,
            reasons=deterministic.reasons,
        )
    vision = await run_vision_review(
        VisionReviewInput(
            item_id=item_id,
            title=title,
            candidate_image_path=str(image_path),
            reference_images=tuple(reference_images),
            slot_index=slot_index,
            generation_method=generation_method,
            strict_text_check=strict_text_check,
            target_aspect=target_aspect,
        ),
        reviewer=reviewer,
    )
    return AIReviewResult(
        verdict=vision.verdict,
        deterministic=deterministic,
        vision=vision,
        reasons=vision.reasons,
    )
