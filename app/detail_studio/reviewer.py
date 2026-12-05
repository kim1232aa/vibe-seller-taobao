"""Two-layer AI compliance & consistency review for 7-slot detail images.

Honesty rule (mirrored from ``app/main_3_4/vision_reviewer.py``):
a reviewer that cannot inspect the image (missing model/key, timeout,
``prompt_tokens < IMAGE_INGEST_MIN_PROMPT_TOKENS``, unparseable JSON, or blind
empty reply) MUST yield ``needs_human``, never ``pass``.
"""

from __future__ import annotations

import asyncio
import base64
import io
from typing import Any

from PIL import Image, ImageOps

from app import vision
from app.detail_studio.gateway_utils import (
    extract_choice_text,
    extract_prompt_tokens,
    load_json_reply,
    post_chat_completion,
)
from app.detail_studio.schemas import (
    DetailAIReviewOut,
    DetailReviewDeterministicOut,
)
from app.detail_studio.spec import (
    DETAIL_STUDIO_DEFAULT_MAX_BYTES,
    MIN_ACCEPTABLE_DETAIL_WIDTH_PX,
    DetailStudioError,
    aspect_matches,
)
from app.main_3_4.compliance_rules import COMPLIANCE_RULES_PROMPT
from app.main_3_4.model_registry import default_review
from app.main_3_4.vision_reviewer import (
    IMAGE_INGEST_MIN_PROMPT_TOKENS,
    KNOWN_NON_VISION_MODELS,
)
from app.vision_gateways import split_gateway_model

DETAIL_REVIEW_CHECK_KEYS: tuple[str, ...] = (
    'same_product',
    'layout_and_section_fit',
    'no_garbled_text',
    'no_collage_artifacts',
    'compliance_and_safety',
)


def _needs_human(
    *reasons: str,
    model: str | None = None,
    det: DetailReviewDeterministicOut | None = None,
) -> DetailAIReviewOut:
    return DetailAIReviewOut(
        verdict='needs_human',
        reasons=[r for r in reasons if r] or ['needs_human'],
        model=model,
        deterministic=det,
    )


def _to_data_url_sync(raw: bytes, ext_hint: str = 'jpg') -> str:
    mime = 'image/png' if ext_hint.lower() == 'png' else 'image/jpeg'
    b64 = base64.b64encode(raw).decode('ascii')
    return f'data:{mime};base64,{b64}'


def validate_detail_image_sync(
    raw_bytes: bytes,
    *,
    target_width_px: int,
    expected_aspect: str,
    expected_resolution: str = '',
    max_bytes: int = DETAIL_STUDIO_DEFAULT_MAX_BYTES,
) -> DetailReviewDeterministicOut:
    """Layer-1 deterministic validation for a generated detail-page image."""
    if not raw_bytes:
        return DetailReviewDeterministicOut(
            ok=False,
            reasons=['empty_file'],
            size_bytes=0,
            expected_aspect=expected_aspect,
            requested_resolution=expected_resolution,
        )
    reasons: list[str] = []
    if len(raw_bytes) > max_bytes:
        reasons.append('file_too_large')
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            fmt = (opened.format or '').upper()
            transposed = ImageOps.exif_transpose(opened)
            w, h = transposed.size
            rgb = transposed.convert('RGB')
            extrema = rgb.getextrema()
            is_solid = all(hi - lo <= 2 for lo, hi in extrema)
    except Exception:
        return DetailReviewDeterministicOut(
            ok=False,
            reasons=['corrupt_image'],
            size_bytes=len(raw_bytes),
            expected_aspect=expected_aspect,
            requested_resolution=expected_resolution,
        )

    if fmt not in {'JPEG', 'JPG', 'PNG'}:
        reasons.append('unsupported_format')
    if not aspect_matches(w, h, expected_aspect):
        reasons.append('aspect_mismatch')
    min_w = min(target_width_px, MIN_ACCEPTABLE_DETAIL_WIDTH_PX)
    if w < min_w:
        reasons.append('width_below_minimum')
    if is_solid:
        reasons.append('blank_or_solid_image')

    return DetailReviewDeterministicOut(
        ok=len(reasons) == 0,
        reasons=reasons,
        width=w,
        height=h,
        image_format=fmt,
        size_bytes=len(raw_bytes),
        expected_aspect=expected_aspect,
        requested_resolution=expected_resolution,
    )


def _build_detail_review_prompt(
    *,
    product_name: str,
    stage_name: str,
    slot_title: str,
    det: DetailReviewDeterministicOut,
    reference_count: int,
) -> str:
    ref_desc = (
        f'前 {reference_count} 张图是商品参考原图，最后一张是生成的详情页切片图。'
        if reference_count > 1
        else '图 1 是商品参考原图，图 2 是生成的详情页切片图。'
    )
    return (
        f'你是淘宝详情页视觉质检审核员。{ref_desc}\n'
        f'当前卡位：{stage_name}（{slot_title}）；商品：{product_name or "参考商品"}；'
        f'本地已核验像素 {det.width}×{det.height}（{det.expected_aspect}）。\n'
        '请严格核对以下 5 项（任意一项不符即判 reject）：\n'
        '1) same_product: 商品本体与参考原图一致（款式、颜色、材质、结构、包装未篡改变形）；\n'
        '2) layout_and_section_fit: 画面构图与当前详情卡位用途相符，主体完整无严重裁切；\n'
        '3) no_garbled_text: 画面中无乱码文字、错别字或虚构的检测认证印章/价格标签；\n'
        '4) no_collage_artifacts: 无生硬拼图分割线、多余黑边白边或伪影畸变；\n'
        '5) compliance_and_safety: 遵守下方广告法与淘宝平台规范。\n'
        f'{COMPLIANCE_RULES_PROMPT}\n'
        '只输出 1 个 JSON 对象（无 markdown/代码块）：'
        '{"verdict":"pass|reject|needs_human",'
        '"reasons":["中文简要原因"],'
        '"checks":{"same_product":true,"layout_and_section_fit":true,'
        '"no_garbled_text":true,"no_collage_artifacts":true,'
        '"compliance_and_safety":true},'
        '"observed_subject":"你实际看到的商品",'
        '"compliance_issues":["如有违规问题逐条列出，无则[]"]}'
    )


async def review_detail_candidate(
    *,
    product_name: str,
    stage_name: str,
    slot_title: str,
    candidate_bytes: bytes,
    reference_bytes_list: list[bytes],
    target_width_px: int,
    expected_aspect: str,
    expected_resolution: str = '',
    max_bytes: int = DETAIL_STUDIO_DEFAULT_MAX_BYTES,
    review_model: str | None = None,
    client: Any = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> DetailAIReviewOut:
    """Run Layer-1 deterministic checks then Layer-2 vision review."""
    det = await asyncio.to_thread(
        validate_detail_image_sync,
        candidate_bytes,
        target_width_px=target_width_px,
        expected_aspect=expected_aspect,
        expected_resolution=expected_resolution,
        max_bytes=max_bytes,
    )
    if not det.ok:
        return DetailAIReviewOut(
            verdict='reject',
            reasons=det.reasons,
            deterministic=det,
        )

    chosen = (review_model or '').strip() or default_review()
    if not chosen:
        return _needs_human('missing_review_model', det=det)
    _, bare = split_gateway_model(chosen)
    if chosen in KNOWN_NON_VISION_MODELS or bare in KNOWN_NON_VISION_MODELS:
        raise vision.VisionConfigError(
            f'review model {chosen!r} is a known non-vision id'
        )

    if not reference_bytes_list:
        return _needs_human('reference_image_unavailable', model=chosen, det=det)

    prompt = _build_detail_review_prompt(
        product_name=product_name,
        stage_name=stage_name,
        slot_title=slot_title,
        det=det,
        reference_count=len(reference_bytes_list[:3]),
    )
    parts: list[dict[str, Any]] = [{'type': 'text', 'text': prompt}]
    for raw_ref in reference_bytes_list[:3]:
        ref_url = await asyncio.to_thread(_to_data_url_sync, raw_ref, 'jpg')
        parts.append({'type': 'image_url', 'image_url': {'url': ref_url}})
    cand_url = await asyncio.to_thread(
        _to_data_url_sync, candidate_bytes, (det.image_format or 'jpg')
    )
    parts.append({'type': 'image_url', 'image_url': {'url': cand_url}})

    try:
        resolved_model, payload = await post_chat_completion(
            model=chosen,
            content_parts=parts,
            client=client,
            base_url=base_url,
            api_key=api_key,
        )
    except DetailStudioError as exc:
        return _needs_human(exc.code.lower(), model=chosen, det=det)

    tokens = extract_prompt_tokens(payload)
    if tokens is None or tokens < IMAGE_INGEST_MIN_PROMPT_TOKENS:
        return _needs_human('image_not_ingested', model=resolved_model, det=det)

    content = extract_choice_text(payload)
    parsed = load_json_reply(content or '')
    if parsed is None:
        return _needs_human(
            'unparseable_vision_response', model=resolved_model, det=det
        )

    raw_checks = parsed.get('checks')
    checks: dict[str, bool] = (
        {
            str(k): bool(v)
            for k, v in raw_checks.items()
            if isinstance(v, bool)
        }
        if isinstance(raw_checks, dict)
        else {}
    )
    raw_reasons = parsed.get('reasons')
    reasons = (
        [str(r).strip() for r in raw_reasons if str(r).strip()]
        if isinstance(raw_reasons, list)
        else []
    )
    raw_issues = parsed.get('compliance_issues')
    compliance_issues = (
        [str(i).strip() for i in raw_issues if str(i).strip()]
        if isinstance(raw_issues, list)
        else []
    )
    observed = str(parsed.get('observed_subject') or '').strip()
    raw_verdict = str(parsed.get('verdict') or '').strip().lower()

    has_compliance_fail = bool(compliance_issues) or (
        checks.get('compliance_and_safety') is False
    )
    if has_compliance_fail:
        reasons = list(
            dict.fromkeys([*reasons, *compliance_issues, 'compliance_and_safety'])
        )

    if (
        has_compliance_fail
        or any(v is False for v in checks.values())
        or raw_verdict == 'reject'
    ):
        return DetailAIReviewOut(
            verdict='reject',
            reasons=reasons or ['ai_check_failed'],
            checks=checks,
            observed_subject=observed,
            compliance_issues=compliance_issues,
            model=resolved_model,
            deterministic=det,
        )

    if raw_verdict == 'pass' and observed:
        return DetailAIReviewOut(
            verdict='pass',
            reasons=reasons,
            checks=checks,
            observed_subject=observed,
            compliance_issues=[],
            model=resolved_model,
            deterministic=det,
        )

    return DetailAIReviewOut(
        verdict='needs_human',
        reasons=reasons or ['needs_human'],
        checks=checks,
        observed_subject=observed,
        compliance_issues=compliance_issues,
        model=resolved_model,
        deterministic=det,
    )
