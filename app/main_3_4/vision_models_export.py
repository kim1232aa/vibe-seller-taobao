"""Single source of truth for the model ids the workbench will accept.

The CLI (`main34.py models`) and any agent reading it need the same lists
the server enforces. Keeping one accessor here means a drifted copy can
never make an agent pick an id the server then rejects.

Nothing here decides policy; it re-exports what the enforcing modules
define.
"""

from __future__ import annotations


def review_model_ids() -> list[str]:
    """Reviewer ids that passed the real-image probe (server allow-list)."""
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        VERIFIED_REVIEW_MODEL_IDS,
    )

    return list(VERIFIED_REVIEW_MODEL_IDS)


def generation_model_ids() -> list[str]:
    """Image-generation ids the workbench offers for ratio-bound output."""
    from app.main_3_4.ai_generator_prompts import (  # noqa: PLC0415
        RATIO_NONCOMPLIANT_GENERATION_MODELS,
    )
    from app.vision_models import MAGPIE_MODEL_IDS  # noqa: PLC0415

    return [
        *[mid
          for mid in MAGPIE_MODEL_IDS
          if mid not in RATIO_NONCOMPLIANT_GENERATION_MODELS],
        # Live-verified 2026-12-01: multipart edits honor size=768x1024 and
        # return exact 3:4 (1086x1448). flare answers 403 on this key.
        'birdsun:gpt-image-2.5-sunburst',
        # Live-verified 2026-12-01: Gemini-native generateContent honors
        # imageConfig.aspectRatio=3:4 and returns 896x1200 (official spec).
        'nano:gemini-nano-banana-2.1',
    ]


def default_review_model() -> str:
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        DEFAULT_REVIEW_MODEL,
    )

    return DEFAULT_REVIEW_MODEL


def default_generation_model() -> str:
    """The generation id used when a request names none."""
    from app.main_3_4.ai_generator_prompts import (  # noqa: PLC0415
        DEFAULT_WORKBENCH_AI_MODEL,
    )

    return DEFAULT_WORKBENCH_AI_MODEL


def all_model_options() -> dict[str, object]:
    """Everything the workbench pickers need, from the enforcing modules."""
    return {
        'generation_models': generation_model_ids(),
        'default_generation_model': default_generation_model(),
        'review_models': review_model_ids(),
        'default_review_model': default_review_model(),
    }
