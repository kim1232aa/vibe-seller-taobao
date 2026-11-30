"""Let a vision model write the image-edit brief, instead of a fixed template.

The three fixed styles (`extend` / `white` / `scene`) are this workbench's
guess at what a product photo needs. That guess holds for a plain white
product shot and fails for, say, a fabric close-up carrying big
selling-point copy — the two need different wording, and only the picture
says which. `PromptStyle.AUTO` replaces the guess with the model's own
reading of the original.

Split out of ``ai_generator`` to keep that module under its 800-line limit.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence
from pathlib import Path

import httpx

from app import vision
from app.main_3_4.ai_generator import (
    AI_SLOT_DEADLINE_S,
    AIGenerationError,
)
from app.main_3_4.ai_generator_prompts import (
    AUTO_BRIEF_INSTRUCTION,
    AIGenerationFailureReason,
)

# A brief is 2-4 sentences. Past this the model explained itself instead of
# writing one, and sending that to the image model would waste a generation.
AUTO_BRIEF_MAX_CHARS = 1200


def image_data_url(data: bytes, path: Path) -> str:
    """Inline already-read image bytes for a chat-completions request."""
    suffix = path.suffix.lstrip('.').lower() or 'jpeg'
    mime = 'image/jpeg' if suffix in ('jpg', 'jpeg') else f'image/{suffix}'
    b64 = base64.b64encode(data).decode('ascii')
    return f'data:{mime};base64,{b64}'


async def write_auto_brief(
    reference_image_path: str | Path,
    *,
    extra_reference_paths: Sequence[str | Path] = (),
    target_aspect: str = '3:4',
    model: str | None = None,
    timeout_s: float = AI_SLOT_DEADLINE_S,
) -> str:
    """Ask a vision model to write the image-edit brief for this photo.

    Returns the brief. An empty, over-long, or clearly non-brief reply is an
    error rather than a silent fallback: sending a broken prompt to the
    image model wastes a paid generation and hides the failure.
    """
    paths = [
        Path(reference_image_path),
        *(Path(p) for p in extra_reference_paths),
    ]
    encoded_refs: list[dict] = []
    for path in paths:
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            raise AIGenerationError(
                AIGenerationFailureReason.INVALID_REQUEST,
                f'auto brief reference image not readable: {path}',
            ) from exc
        encoded_refs.append({
            'type': 'image_url',
            'image_url': {'url': image_data_url(data, path)},
        })
    base = vision.get_magpie_base_url()
    key = vision.get_magpie_api_key()
    if not base or not key:
        raise AIGenerationError(
            AIGenerationFailureReason.MAGPIE_NOT_CONFIGURED,
            'auto prompt style needs the Magpie gateway (base url + api key)',
        )
    # Reuse the reviewer allow-list: those ids are the ones proven to see
    # images on this gateway, which is exactly what writing a brief needs.
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        DEFAULT_REVIEW_MODEL,
    )

    chosen = (model or '').strip() or DEFAULT_REVIEW_MODEL
    instruction = AUTO_BRIEF_INSTRUCTION
    if target_aspect == '1:1':
        instruction = (
            'Target output is a new 1:1 square Taobao main image (not 3:4). '
            + instruction
        )
    if len(encoded_refs) > 1:
        instruction += (
            f' All {len(encoded_refs)} attached images show the same product;'
            ' synthesize them into one complementary shot.'
        )
    body = {
        'model': chosen,
        'messages': [
            {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': instruction},
                    *encoded_refs,
                ],
            }
        ],
    }
    headers = {
        'Authorization': f'Bearer {key}',
        'User-Agent': vision.MAGPIE_USER_AGENT,
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await asyncio.wait_for(
                client.post(
                    f'{base}/v1/chat/completions', headers=headers, json=body
                ),
                timeout=timeout_s,
            )
    except (httpx.HTTPError, TimeoutError) as exc:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_TIMEOUT,
            f'auto brief request failed: {type(exc).__name__}',
        ) from exc
    if resp.status_code != 200:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_HTTP_ERROR,
            f'auto brief HTTP {resp.status_code}: {resp.text[:200]}',
        )
    try:
        payload = resp.json()
        content = payload['choices'][0]['message']['content']
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_OUTPUT_CORRUPT,
            'auto brief reply unparseable',
        ) from exc
    if isinstance(content, list):
        content = ''.join(
            part.get('text', '') for part in content if isinstance(part, dict)
        )
    brief = (content or '').strip().strip('"').strip()
    if not brief:
        raise AIGenerationError(
            AIGenerationFailureReason.AI_OUTPUT_CORRUPT,
            'auto brief reply was empty',
        )
    if len(brief) > AUTO_BRIEF_MAX_CHARS:
        raise AIGenerationError(
            AIGenerationFailureReason.GENERATION_FAILED,
            f'auto brief too long ({len(brief)} chars); the model rambled '
            'instead of writing a brief',
        )
    return brief
