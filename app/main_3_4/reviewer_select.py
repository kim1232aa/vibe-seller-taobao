"""Select the active image slots and the vision model for workbench review."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import HTTPException

from app.main_3_4.model_registry import review_ids
from app.main_3_4.review import VisionReviewer
from app.main_3_4.slot_utils import effective_slot_index
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from app.models.main_3_4 import Main34Candidate
from app.vision_gateways import split_gateway_model


def review_targets(
    active: list[Main34Candidate], indices: Sequence[int] | None
) -> list[Main34Candidate]:
    if not active:
        raise HTTPException(404, 'No candidate image attached for item')
    if indices:
        wanted = set(indices)
        selected = [c for c in active if effective_slot_index(c) in wanted]
        if not selected:
            raise HTTPException(
                400, f'slot_indices match no active candidate: {sorted(wanted)}'
            )
        return selected
    return [c for c in active if c.ai_review is None] or active


def reviewer_for_model(
    reviewer: VisionReviewer | None, model: str | None
) -> VisionReviewer | None:
    """Return *reviewer* bound to *model* when the request names one.

    An id outside the review list (``model_registry.review_ids``: the
    probe-verified built-ins, or the admin's list) is a 400. A reviewer of
    another type (a test double standing in for the gateway) is returned
    untouched: it has no model to switch.
    """
    if not model or not model.strip():
        return reviewer
    wanted = model.strip()
    allowed = review_ids()
    if wanted not in allowed:
        raise HTTPException(
            status_code=400,
            detail='review_model must be one of: ' + ', '.join(allowed),
        )
    if reviewer is None:
        return None
    if wanted == getattr(reviewer, 'model', None):
        return reviewer
    if not isinstance(reviewer, MagpieVisionReviewer):
        return reviewer
    cur_prefix = split_gateway_model(getattr(reviewer, 'model', '') or '')[0]
    new_prefix = split_gateway_model(wanted)[0]
    same_gateway = cur_prefix == new_prefix
    return MagpieVisionReviewer(
        api_key=reviewer._api_key if same_gateway else None,
        base_url=reviewer._base_url if same_gateway else None,
        model=wanted,
        client=reviewer._client,
        client_factory=reviewer._client_factory,
        prompt_token_threshold=reviewer._threshold,
    )
