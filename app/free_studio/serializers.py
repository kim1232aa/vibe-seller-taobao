"""Shared response serializers for Free Studio sessions, turns, and refs."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from app.free_studio.reference_control import normalize_reference_strengths
from app.free_studio.schemas import (
    GeneratedImageOut,
    ReferenceAssetOut,
    ReferenceStrengthsModel,
    ReplyContextIn,
    SessionDetailOut,
    SessionSummaryOut,
    TurnOut,
)


def serialize_reference(ref: dict[str, Any]) -> ReferenceAssetOut:
    ref_id = str(ref.get('ref_id') or '')
    return ReferenceAssetOut(
        ref_id=ref_id,
        name=str(ref.get('name') or 'reference.png'),
        usage=ref.get('usage') or 'general',
        width=int(ref.get('width') or 0),
        height=int(ref.get('height') or 0),
        size_bytes=int(ref.get('size_bytes') or 0),
        url=f'/api/free-studio/references/{quote(ref_id, safe="")}/file',
    )


def serialize_turn(session_id: str, turn: dict[str, Any]) -> TurnOut:
    tid = str(turn.get('id') or '')
    deleted = bool(turn.get('results_deleted'))
    images: list[GeneratedImageOut] = []
    for img in turn.get('images') or []:
        iid = str(img.get('id') or '')
        status = img.get('status') or 'loading'
        has_file = status == 'success' and not deleted and img.get('filename')
        base_url = (
            f'/api/free-studio/images/{quote(session_id, safe="")}'
            f'/{quote(tid, safe="")}/{quote(iid, safe="")}'
        )
        images.append(
            GeneratedImageOut(
                id=iid,
                index=int(img.get('index') or 0),
                status=status,
                image_url=base_url if has_file else None,
                download_url=f'{base_url}?download=1' if has_file else None,
                width=int(img.get('width') or 0),
                height=int(img.get('height') or 0),
                size_bytes=int(img.get('size_bytes') or 0),
                error=img.get('error'),
            )
        )
    reply_raw = turn.get('reply_context')
    reply_ctx = (
        ReplyContextIn(**reply_raw) if isinstance(reply_raw, dict) else None
    )
    strengths = normalize_reference_strengths(turn.get('reference_strengths'))
    return TurnOut(
        id=tid,
        prompt=str(turn.get('prompt') or ''),
        effective_prompt=str(turn.get('effective_prompt') or ''),
        model=str(turn.get('model') or ''),
        provider=str(turn.get('provider') or ''),
        mode=turn.get('mode') or 'generate',
        output_size=str(turn.get('output_size') or '2k'),
        aspect_ratio=str(turn.get('aspect_ratio') or ''),
        resolved_aspect_ratio=str(turn.get('resolved_aspect_ratio') or ''),
        target_pixels=turn.get('target_pixels'),
        count=int(turn.get('count') or len(images) or 1),
        references=[
            serialize_reference(r) for r in (turn.get('references') or [])
        ],
        reference_strengths=ReferenceStrengthsModel(**strengths),
        images=images,
        status=turn.get('status') or 'queued',
        error=turn.get('error'),
        prompt_deleted=bool(turn.get('prompt_deleted')),
        results_deleted=deleted,
        reply_context=reply_ctx,
        created_at=str(turn.get('created_at') or ''),
        updated_at=str(turn.get('updated_at') or ''),
    )


def serialize_session(session: dict[str, Any]) -> SessionDetailOut:
    sid = str(session.get('id') or '')
    return SessionDetailOut(
        id=sid,
        title=str(session.get('title') or ''),
        created_at=str(session.get('created_at') or ''),
        updated_at=str(session.get('updated_at') or ''),
        turns=[serialize_turn(sid, t) for t in (session.get('turns') or [])],
    )


def serialize_summary(session: dict[str, Any]) -> SessionSummaryOut:
    turns = session.get('turns') or []
    active = sum(
        sum(
            1 for im in (t.get('images') or []) if im.get('status') == 'loading'
        )
        for t in turns
        if not t.get('results_deleted')
        and t.get('status') in ('queued', 'generating')
    )
    return SessionSummaryOut(
        id=str(session.get('id') or ''),
        title=str(session.get('title') or ''),
        turn_count=len(turns),
        active_count=active,
        created_at=str(session.get('created_at') or ''),
        updated_at=str(session.get('updated_at') or ''),
    )
