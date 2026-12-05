"""Per-slot local image upload & withdraw routes for the 3:4 workbench."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import inspect
import json
from pathlib import Path
from typing import Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.image_library.catalog import store_workbench_records
from app.image_library.media import thumbnail
from app.image_library.paths import LibraryPaths, get_library_paths
from app.image_library.records import ImageRecord
from app.main_3_4 import repository as repo
from app.main_3_4.library_upload import (
    portrait_gallery_page,
    read_store_image,
    resolve_store_image,
)
from app.main_3_4.review import VisionReviewer, run_ai_review
from app.main_3_4.schemas import CandidateOut, WorkbenchItemOut
from app.main_3_4.slot_utils import candidate_target_aspect
from app.main_3_4.state import (
    AIOutcome,
    StateTransitionError,
    WorkbenchItemStatus,
    apply_candidate_withdraw,
    apply_user_upload,
)
from app.main_3_4.upload_intake import (
    MAX_UPLOAD_BYTES,
    UPLOAD_GENERATION_METHOD,
    UPLOAD_PROMPT_VERSION,
    UploadValidationError,
    effective_slot_index,
    extract_source_url,
    read_upload_bytes_bounded,
    save_uploaded_slot_image,
    select_active_candidates_by_slot,
    validate_item_id_segment,
    validate_slot_index,
    validate_upload_filename,
    validate_uploaded_image_bytes,
)
from app.main_3_4.wiring import get_vision_reviewer, monotonic_iso_clock
from app.models.main_3_4 import Main34Candidate
from app.models.store import Store
from app.models.user import User
from app.taobao_publish.models import ImageAspect
from app.uploads import serve_file

upload_router = APIRouter()
_NO_CACHE = {'Cache-Control': 'no-store'}


class LibrarySlotRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    image_id: str = Field(min_length=1, max_length=256)


def _refuse_ai_bot(user: User, action: str) -> None:
    if user.role == AI_BOT_ROLE:
        raise HTTPException(
            status_code=403,
            detail=(
                f'Only a human user in the web UI can {action} a 3:4 slot image'
            ),
        )


def _reference_for_slot(
    sources: list[Any], slot_index: int, reference_slots: str | None = None
) -> list[str]:
    if reference_slots is None:
        if 1 <= slot_index <= len(sources):
            url = extract_source_url(sources[slot_index - 1])
            if url:
                return [url]
        return [url for row in sources if (url := extract_source_url(row))]
    try:
        indices = [int(part.strip()) for part in reference_slots.split(',')]
    except ValueError as exc:
        raise UploadValidationError(
            ('invalid_reference_slots',), '参考图格位必须是逗号分隔的整数。'
        ) from exc
    if not indices or any(not 1 <= index <= len(sources) for index in indices):
        raise UploadValidationError(
            ('invalid_reference_slots',), '参考图格位超出当前原图范围（invalid_reference_slots）。'
        )
    urls = [extract_source_url(sources[index - 1]) for index in indices]
    if not all(urls):
        raise UploadValidationError(
            ('invalid_reference_slots',), '所选参考图格位没有可用原图。'
        )
    return list(dict.fromkeys(url for url in urls if url is not None))


async def _parse_auto_review_flag(request: Request, query_flag: bool) -> bool:
    if query_flag:
        return True
    try:
        form = await request.form()
    except Exception:
        return False
    raw = form.get('auto_review')
    return isinstance(raw, str) and raw.strip().lower() in (
        '1',
        'true',
        'yes',
        'on',
    )


async def _run_optional_slot_review(
    image_path: Any,
    *,
    item_id: str,
    title: str,
    slot_index: int,
    reference_images: list[str],
    reviewer: VisionReviewer | None,
    target_aspect: str = '3:4',
):
    kwargs: dict[str, Any] = {
        'item_id': item_id,
        'title': title,
        'reference_images': reference_images,
        'reviewer': reviewer,
    }
    try:
        sig = inspect.signature(run_ai_review)
        accepts_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD
            for p in sig.parameters.values()
        )
        for key, value in (
            ('slot_index', slot_index),
            ('generation_method', UPLOAD_GENERATION_METHOD),
            ('strict_text_check', False),
            ('target_aspect', target_aspect),
        ):
            if key in sig.parameters or accepts_kw:
                kwargs[key] = value
    except (TypeError, ValueError):
        pass
    return await run_ai_review(image_path, **kwargs)


def _build_candidate_record(
    *,
    workbench_item_id: str,
    store_id: str,
    item_id: str,
    slot_index: int,
    image_path: str,
    reference_images: list[str],
    ai_review_json: str | None,
    generation_note: str,
    risk: str,
    created_at: str,
    target_aspect: str = '3:4',
) -> Main34Candidate:
    cols = set(Main34Candidate.__table__.columns.keys())
    kwargs: dict[str, Any] = {
        'workbench_item_id': workbench_item_id,
        'store_id': store_id,
        'item_id': item_id,
        'task_id': None,
        'image_path': image_path,
        'prompt_version': UPLOAD_PROMPT_VERSION,
        'model': '',
        'reference_images': json.dumps(reference_images, ensure_ascii=False),
        'ai_review': ai_review_json,
        'human_review': None,
        'created_at': created_at,
    }
    if 'target_aspect' in cols:
        kwargs['target_aspect'] = target_aspect
    if 'slot_index' in cols:
        kwargs['slot_index'] = slot_index
    if 'generation_method' in cols:
        kwargs['generation_method'] = UPLOAD_GENERATION_METHOD
    if 'generation_note' in cols:
        kwargs['generation_note'] = generation_note
    if 'risk' in cols:
        kwargs['risk'] = risk
    if 'retry_count' in cols:
        kwargs['retry_count'] = 0
    return Main34Candidate(**kwargs)


def _unlink_quiet(path: Any) -> None:
    try:
        Path(str(path)).unlink(missing_ok=True)
    except OSError:
        pass


def _status_after_withdraw(
    remaining: list[Main34Candidate],
) -> WorkbenchItemStatus:
    if not remaining:
        return WorkbenchItemStatus.MISSING_3_4
    for cand in remaining:
        ai_data = repo.parse_json_dict(cand.ai_review) or {}
        if ai_data.get('verdict') == AIOutcome.REJECT.value:
            return WorkbenchItemStatus.AI_REJECTED
    if all(
        (repo.parse_json_dict(c.human_review) or {}).get('decision') == 'reject'
        for c in remaining
    ):
        return WorkbenchItemStatus.HUMAN_REJECTED
    return WorkbenchItemStatus.PENDING_HUMAN_REVIEW


@upload_router.post(
    '/items/{item_id}/slots/{slot_index}/upload',
    response_model=CandidateOut,
)
async def upload_slot_image(
    store_id: str,
    item_id: str,
    slot_index: int,
    request: Request,
    file: UploadFile = File(...),
    auto_review: bool = Query(False),
    target_aspect: Literal['1:1', '3:4'] = Query('3:4'),
    reference_slots: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    reviewer: VisionReviewer | None = Depends(get_vision_reviewer),
):
    """Upload a local 1:1 or 3:4 image into one workbench slot (1..5)."""
    _refuse_ai_bot(user, 'upload')
    store = await repo.require_taobao_store(db, store_id)

    async def load_image() -> tuple[str | None, bytes]:
        return file.filename, await read_upload_bytes_bounded(file)

    return await _persist_slot_upload(
        db,
        store,
        item_id,
        slot_index,
        load_image,
        target_aspect=target_aspect,
        reference_slots=reference_slots,
        reviewer=reviewer,
        auto_review=await _parse_auto_review_flag(request, auto_review),
        filename=file.filename,
    )


async def _store_library_image(
    db: AsyncSession, store: Store, image_id: str
) -> ImageRecord:
    records = await store_workbench_records(db, store, image_id=image_id)
    if not records:
        raise HTTPException(404, '当前店铺的图库图片不存在')
    return records[0]


@upload_router.get('/items/{item_id}/library')
async def list_slot_library(
    store_id: str,
    item_id: str,
    response: Response,
    offset: int = Query(0, ge=0),
    limit: int = Query(24, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    paths: LibraryPaths = Depends(get_library_paths),
):
    _refuse_ai_bot(user, 'browse the library for')
    store = await repo.require_taobao_store(db, store_id)
    item = await repo.find_item(db, store_id, item_id)
    records = await store_workbench_records(db, store)
    response.headers.update(_NO_CACHE)
    return await asyncio.to_thread(
        portrait_gallery_page,
        records,
        store,
        item.item_id,
        paths,
        offset=offset,
        limit=limit,
    )


@upload_router.get('/items/{item_id}/library/{image_id}/thumbnail')
async def preview_slot_library_image(
    store_id: str,
    item_id: str,
    image_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    paths: LibraryPaths = Depends(get_library_paths),
):
    _refuse_ai_bot(user, 'preview a library image for')
    store = await repo.require_taobao_store(db, store_id)
    await repo.find_item(db, store_id, item_id)
    record = await _store_library_image(db, store, image_id)
    path = await asyncio.to_thread(
        thumbnail,
        record,
        paths,
        resolve_source=lambda image, roots: resolve_store_image(
            image, store, roots
        ),
    )
    response = serve_file(path, path.name, 'image/png')
    response.headers.update(_NO_CACHE)
    return response


@upload_router.post(
    '/items/{item_id}/slots/{slot_index}/from-library',
    response_model=CandidateOut,
)
async def upload_slot_library_image(
    store_id: str,
    item_id: str,
    slot_index: int,
    body: LibrarySlotRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    paths: LibraryPaths = Depends(get_library_paths),
):
    _refuse_ai_bot(user, 'upload')
    store = await repo.require_taobao_store(db, store_id)

    async def load_image() -> tuple[str, bytes]:
        record = await _store_library_image(db, store, body.image_id)
        return await asyncio.to_thread(read_store_image, record, store, paths)

    return await _persist_slot_upload(
        db, store, item_id, slot_index, load_image
    )


async def _persist_slot_upload(
    db: AsyncSession,
    store: Store,
    item_id: str,
    slot_index: int,
    load_image: Callable[[], Awaitable[tuple[str | None, bytes]]],
    *,
    target_aspect: Literal['1:1', '3:4'] = '3:4',
    reference_slots: str | None = None,
    reviewer: VisionReviewer | None = None,
    auto_review: bool = False,
    filename: str | None = None,
) -> CandidateOut:
    aspect = ImageAspect(target_aspect)
    try:
        validate_slot_index(slot_index)
        validate_item_id_segment(item_id)
        validate_upload_filename(filename)
    except UploadValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)

    store_id = store.id
    item = await repo.find_item(db, store_id, item_id)
    try:
        validate_item_id_segment(item.item_id)
    except UploadValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)

    snap = repo.snapshot_from_records(
        item, await repo.latest_candidate(db, item.id)
    )
    try:
        apply_user_upload(snap)
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    sources = repo.parse_json_list(item.source_images)
    try:
        ref_images = _reference_for_slot(sources, slot_index, reference_slots)
    except UploadValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)

    try:
        image_name, raw_bytes = await load_image()
        validated = await asyncio.to_thread(
            validate_uploaded_image_bytes,
            raw_bytes,
            filename=image_name,
            max_bytes=MAX_UPLOAD_BYTES,
            target_aspect=aspect,
        )
        saved = await asyncio.to_thread(
            save_uploaded_slot_image,
            validated.data,
            store=store,
            item_id=item.item_id,
            slot_index=slot_index,
            image_format=validated.image_format,
            vibe_seller_dir=repo.VIBE_SELLER_DIR,
            contain_fn=repo.contain_candidate_path,
            target_aspect=aspect,
        )
    except UploadValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    ai_review_json: str | None = None
    ai_outcome: AIOutcome | None = None
    next_error: str | None = None

    if auto_review:
        review_result = await _run_optional_slot_review(
            saved.path,
            item_id=item.item_id,
            title=item.title,
            slot_index=slot_index,
            reference_images=ref_images,
            reviewer=reviewer,
            target_aspect=target_aspect,
        )
        ai_review_json = json.dumps(
            review_result.model_dump(mode='json'), ensure_ascii=False
        )
        ai_outcome = review_result.verdict
        if review_result.verdict == AIOutcome.REJECT:
            next_error = '; '.join(review_result.reasons) or 'ai_rejected'

    # The AI review above can take seconds; a concurrent writeback may have
    # moved the item meanwhile. Re-read and re-validate against the fresh
    # state instead of blindly writing the stale snapshot's status back.
    await db.refresh(item)
    snap = repo.snapshot_from_records(
        item, await repo.latest_candidate(db, item.id)
    )
    try:
        next_snap = apply_user_upload(snap, ai_outcome=ai_outcome)
    except StateTransitionError as exc:
        await asyncio.to_thread(_unlink_quiet, saved.path)
        raise HTTPException(status_code=409, detail=str(exc))

    existing_latest = (
        await db.execute(
            select(Main34Candidate.created_at)
            .where(Main34Candidate.workbench_item_id == item.id)
            .order_by(Main34Candidate.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    now = monotonic_iso_clock(existing_latest)()

    generation_note = validated.generation_note
    candidate = _build_candidate_record(
        workbench_item_id=item.id,
        store_id=store_id,
        item_id=item.item_id,
        slot_index=slot_index,
        image_path=str(saved.path),
        reference_images=ref_images,
        ai_review_json=ai_review_json,
        generation_note=generation_note,
        risk=validated.risk,
        created_at=now,
        target_aspect=target_aspect,
    )
    db.add(candidate)
    item.status = next_snap.status.value
    item.auto_retry_count = next_snap.auto_retry_count
    item.last_error = next_error
    item.updated_at = now
    await db.commit()
    await db.refresh(candidate)

    return repo.candidate_to_out(
        store_id,
        candidate,
        dims=(validated.width, validated.height, validated.size_bytes),
        slot_index=slot_index,
        generation_note=generation_note,
        risk=validated.risk,
    )


@upload_router.delete(
    '/items/{item_id}/candidates',
    response_model=WorkbenchItemOut,
)
async def clear_item_candidates(
    store_id: str,
    item_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Withdraw ALL workbench candidates for an item in one call."""
    _refuse_ai_bot(user, 'clear candidates')
    await repo.require_taobao_store(db, store_id)
    try:
        validate_item_id_segment(item_id)
    except UploadValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)

    item = await repo.find_item(db, store_id, item_id)
    snap = repo.snapshot_from_records(
        item, await repo.latest_candidate(db, item.id)
    )
    all_cands = await repo.list_candidates(db, item.id)
    try:
        next_snap = apply_candidate_withdraw(
            snap, WorkbenchItemStatus.MISSING_3_4
        )
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    for cand in all_cands:
        await db.delete(cand)
    item.status = next_snap.status.value
    item.last_error = None
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)
    return (await repo.hydrate_items(db, [item]))[0]


@upload_router.delete(
    '/items/{item_id}/slots/{slot_index}/candidate',
    response_model=WorkbenchItemOut,
)
async def withdraw_slot_candidate(
    store_id: str,
    item_id: str,
    slot_index: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    target_aspect: Literal['1:1', '3:4'] = '3:4',
):
    """Withdraw the workbench candidates for one slot and aspect."""
    _refuse_ai_bot(user, 'withdraw')
    await repo.require_taobao_store(db, store_id)
    try:
        validate_slot_index(slot_index)
        validate_item_id_segment(item_id)
    except UploadValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)

    item = await repo.find_item(db, store_id, item_id)
    snap = repo.snapshot_from_records(
        item, await repo.latest_candidate(db, item.id)
    )
    all_cands = list(
        (
            await db.execute(
                select(Main34Candidate)
                .where(Main34Candidate.workbench_item_id == item.id)
                .order_by(Main34Candidate.created_at.asc())
            )
        ).scalars()
    )
    to_remove = [
        c
        for c in all_cands
        if (effective_slot_index(c) or 1) == slot_index
        and candidate_target_aspect(c) == target_aspect
    ]
    if not to_remove:
        raise HTTPException(
            status_code=404,
            detail=f'No workbench candidate found in slot #{slot_index}',
        )

    remove_ids = {c.candidate_id for c in to_remove}
    remaining = select_active_candidates_by_slot([
        c for c in all_cands if c.candidate_id not in remove_ids
    ])
    target_status = _status_after_withdraw(remaining)
    try:
        next_snap = apply_candidate_withdraw(snap, target_status)
    except StateTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    for cand in to_remove:
        await db.delete(cand)

    item.status = next_snap.status.value
    item.last_error = None
    item.updated_at = repo.now_iso()
    await db.commit()
    await db.refresh(item)
    return (await repo.hydrate_items(db, [item]))[0]
