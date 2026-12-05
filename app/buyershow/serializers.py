"""Serialization helpers for Buyer Show tasks and color library queues."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.buyershow.schemas import (
    BuyerShowTaskOut,
    ColorImageOut,
    ColorLibraryOut,
    ColorQueueOut,
    DrawnImageRef,
    HumanReviewOut,
    ProductProfile,
    ReversePromptResult,
    SplitFrameOut,
)


def serialize_color_library(raw: dict[str, Any]) -> ColorLibraryOut:
    """Convert ``ColorManager.to_dict()`` (plus optional ``exists_flags``) to schema."""
    queues: list[ColorQueueOut] = []
    for q in raw.get('queues') or []:
        cid = str(q.get('id') or '')
        raw_imgs = list(q.get('images') or [])
        exists_flags = q.get('exists_flags')
        imgs: list[ColorImageOut] = []
        for idx, img in enumerate(raw_imgs):
            is_present = (
                bool(exists_flags[idx])
                if isinstance(exists_flags, list) and idx < len(exists_flags)
                else True
            )
            imgs.append(
                ColorImageOut(
                    index=idx,
                    name=Path(img).name,
                    url=f'/api/buyershow/assets/color/{quote(cid)}/{idx}',
                    exists=is_present,
                )
            )
        active_count = (
            int(q['count'])
            if 'count' in q and q['count'] is not None
            else sum(1 for item in imgs if item.exists)
        )
        queues.append(
            ColorQueueOut(
                id=cid,
                name=str(q.get('name') or ''),
                folder=str(q.get('folder') or ''),
                current_index=int(q.get('current_index') or 0),
                count=active_count,
                images=imgs,
            )
        )
    return ColorLibraryOut(
        draw_count_default=int(raw.get('draw_count_default') or 1),
        fallback_strategy=str(raw.get('fallback_strategy') or 'random'),
        queues=queues,
    )


def serialize_task(raw: dict[str, Any]) -> BuyerShowTaskOut:
    """Convert raw persisted task dict into ``BuyerShowTaskOut``."""
    tid = str(raw['task_id'])
    sid = str(raw['source_image_id'])
    rev_raw = raw.get('reverse_info')
    rev_out = (
        ReversePromptResult(**rev_raw) if isinstance(rev_raw, dict) else None
    )
    hr_raw = raw.get('human_review')
    hr_out = (
        HumanReviewOut(**hr_raw)
        if isinstance(hr_raw, dict) and hr_raw.get('decision')
        else None
    )
    splits_out: list[SplitFrameOut] = []
    for sp in raw.get('splits') or []:
        fname = str(sp.get('filename') or '')
        if not fname:
            continue
        encoded = quote(fname)
        splits_out.append(
            SplitFrameOut(
                index=int(sp.get('index') or len(splits_out) + 1),
                label=str(sp.get('label') or fname),
                filename=fname,
                url=f'/api/buyershow/assets/task/{quote(tid)}/{encoded}',
                download_url=(
                    f'/api/buyershow/assets/task/{quote(tid)}/{encoded}'
                    '?download=1'
                ),
                width=int(sp.get('width') or 0),
                height=int(sp.get('height') or 0),
            )
        )

    pano_name = raw.get('panorama_filename')
    pano_url = (
        f'/api/buyershow/assets/task/{quote(tid)}/{quote(str(pano_name))}'
        if pano_name
        else None
    )
    pano_dl = f'{pano_url}?download=1' if pano_url else None

    drawn_out = [
        DrawnImageRef(
            name=str(d.get('name') or ''),
            url=str(d.get('url') or ''),
            color_id=str(d.get('color_id') or ''),
            color_name=str(d.get('color_name') or ''),
        )
        for d in (raw.get('drawn_images') or [])
        if isinstance(d, dict)
    ]

    prof_raw = raw.get('product_profile')
    prof_out = (
        ProductProfile(**prof_raw) if isinstance(prof_raw, dict) else None
    )
    export_allowed = (
        raw.get('status') == 'succeeded'
        and hr_out is not None
        and hr_out.decision == 'approve'
        and len(splits_out) > 0
    )

    return BuyerShowTaskOut(
        task_id=tid,
        title=str(raw.get('title') or tid),
        source_image_id=sid,
        source_filename=str(raw.get('source_filename') or ''),
        source_url=f'/api/buyershow/assets/source/{quote(sid)}',
        source_relative_path=raw.get('source_relative_path'),
        enable_fission=bool(raw.get('enable_fission')),
        mode='single' if raw.get('mode') == 'single' else 'triptych',
        engine_mode=(
            'chatgpt_same_conv'
            if raw.get('engine_mode') == 'chatgpt_same_conv'
            else 'gateway'
        ),
        aspect_ratio=str(raw.get('aspect_ratio') or '9:16'),
        status=raw.get('status') or 'pending',
        error_code=raw.get('error_code'),
        error_message=raw.get('error_message'),
        reverse_info=rev_out,
        conversation_id=str(raw.get('conversation_id') or ''),
        message_id=str(raw.get('message_id') or ''),
        detected_color=str(raw.get('detected_color') or ''),
        matched_color_id=str(raw.get('matched_color_id') or ''),
        matched_color_name=str(raw.get('matched_color_name') or ''),
        is_fallback_color=bool(raw.get('is_fallback_color', False)),
        decision_reason=str(raw.get('decision_reason') or ''),
        drawn_images=drawn_out,
        panorama_url=pano_url,
        panorama_download_url=pano_dl,
        panorama_width=raw.get('panorama_width'),
        panorama_height=raw.get('panorama_height'),
        splits=splits_out,
        generation_model=str(raw.get('generation_model') or ''),
        review_model=str(raw.get('review_model') or ''),
        custom_prompt=str(raw.get('custom_prompt') or ''),
        draw_count=raw.get('draw_count') or '1',
        product_profile=prof_out,
        human_review=hr_out,
        export_allowed=export_allowed,
        elapsed_s=raw.get('elapsed_s'),
        created_at=str(raw.get('created_at') or ''),
        updated_at=str(raw.get('updated_at') or ''),
    )
