"""REST API router for the independent Taobao Material Center workbench."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import re
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.ecommerce_presets import (
    STYLE_PRESETS_MAP,
    list_presets,
    reset_preset_prompt,
    save_preset_prompt,
    save_preset_prompts_batch,
)
from app.main_3_4.gateway_models import refresh_gateway_catalog
from app.main_3_4.material_storage import (
    load_material_page,
    save_material_page,
)
from app.main_3_4.qianniu_material_browser import (
    MaterialQuery,
    MaterialReadError,
    fetch_material_query,
)
from app.main_3_4.qianniu_materials import (
    MaterialItem,
    MaterialTest,
    parse_feed_materials,
    parse_material_tests,
    require_material_response,
)
from app.main_3_4.repository import require_taobao_store
from app.main_3_4.vision_models_export import all_model_options
from app.main_3_4.wiring import get_browser_manager
from app.material_center import qianniu_writeback, service
from app.material_center.batch import (
    batch_router,
    claim_material_item,
    get_batch_manager,
)
from app.material_center.qianniu_writeback import MaterialWritebackError
from app.material_center.schemas import (
    CutoutTransparentRequest,
    GenerateCopyRequest,
    GenerateMaterialRequest,
    HumanReviewRequest,
    MaterialCandidateActionResponse,
    MaterialCenterItemOut,
    MaterialCenterListResponse,
    MaterialCenterSyncResponse,
    MaterialWritebackResponse,
    PurifyWhiteRequest,
    ReviewCandidateRequest,
    SyncMaterialCenterRequest,
    UpdateCopyRequest,
    WritebackMaterialCenterRequest,
)
from app.material_center.service_helpers import overlay_review_allows_approval
from app.material_center.spec import (
    MATERIAL_MAX_BYTES,
    MaterialSpecError,
    clamp_copy_fields,
)
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.store import Store
from app.models.user import User
from app.uploads import serve_file


@asynccontextmanager
async def _lifespan(app: FastAPI):
    use_default_db = (
        get_db not in app.dependency_overrides
        or getattr(app.state, 'session_maker', None) is not None
    )
    if use_default_db:
        await get_batch_manager(app).recover()
    try:
        yield
    finally:
        manager = getattr(app.state, 'material_center_batches', None)
        if manager is not None:
            await manager.stop()


router = APIRouter(
    prefix='/api/stores/{store_id}/material-center',
    tags=['material-center'],
    lifespan=_lifespan,
)
router.include_router(batch_router)
_NO_CACHE = {'Cache-Control': 'no-store'}


async def _dep_store(
    store_id: str,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Store:
    return await require_taobao_store(db, store_id)


def _translate_writeback_error(exc: MaterialWritebackError) -> HTTPException:
    status = (
        409
        if exc.code
        in (
            'session_unavailable',
            'human_required',
            'validation_error',
        )
        else 502
    )
    return HTTPException(
        status_code=status,
        detail={'code': exc.code, 'message': exc.message},
        headers=_NO_CACHE,
    )


def _translate_read_error(exc: MaterialReadError) -> HTTPException:
    msgs = {
        'session_unavailable': '请先打开已绑定的店铺浏览器并确认千牛已登录。',
        'human_required': '千牛要求滑块/安全验证，请到浏览器完成验证后重试。',
        'sdk_unavailable': '请先在店铺浏览器打开千牛页面，再重新同步。',
        'network_error': '千牛查询暂时不可用，请检查网络后重试。',
        'api_error': '千牛拒绝了本次查询，请稍后重试。',
        'parse_error': '千牛返回的数据格式与预期不符。',
    }
    status = (
        409 if exc.code in ('session_unavailable', 'human_required') else 502
    )
    return HTTPException(
        status_code=status,
        detail={'code': exc.code, 'message': msgs.get(exc.code, str(exc))},
        headers=_NO_CACHE,
    )


@router.get('/presets')
async def get_scene_presets(_store: Store = Depends(_dep_store)) -> dict:
    """The scene/main/detail/SKU composition presets for the workbench UI."""
    return {
        'presets': await asyncio.to_thread(list_presets),
        'style_presets': STYLE_PRESETS_MAP,
    }


def _known_slot_ids() -> set[str]:
    return {str(p['slot_id']) for p in list_presets()}


@router.put('/presets/{slot_id}')
async def save_scene_preset(
    slot_id: str,
    body: dict[str, Any],
    _store: Store = Depends(_dep_store),
) -> dict:
    """Persist a custom template for one preset slot (survives restarts)."""
    template = str(body.get('template') or '').strip()
    if not template:
        raise HTTPException(status_code=400, detail='预设提示词不能为空')
    known = await asyncio.to_thread(_known_slot_ids)
    if slot_id not in known:
        raise HTTPException(status_code=404, detail=f'未知预设槽位：{slot_id}')
    saved = await asyncio.to_thread(
        save_preset_prompt,
        slot_id,
        template,
        str(body.get('kind') or 'main'),
        body.get('index'),
        body.get('title'),
        body.get('desc'),
    )
    return {'preset': saved}


@router.put('/presets')
async def save_scene_presets_batch(
    body: dict[str, Any],
    _store: Store = Depends(_dep_store),
) -> dict:
    """Persist several custom preset templates in one write."""
    raw = body.get('presets')
    if not isinstance(raw, list) or not raw:
        raise HTTPException(status_code=400, detail='presets 必须是非空列表')
    known = await asyncio.to_thread(_known_slot_ids)
    items: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise HTTPException(
                status_code=400, detail='presets 每项必须是对象'
            )
        sid = str(entry.get('slot_id') or '').strip()
        tmpl = str(entry.get('template') or '').strip()
        if not sid or not tmpl:
            raise HTTPException(
                status_code=400, detail='每项必须含 slot_id 与非空 template'
            )
        if sid not in known:
            raise HTTPException(status_code=404, detail=f'未知预设槽位：{sid}')
        items.append({**entry, 'slot_id': sid, 'template': tmpl})
    presets = await asyncio.to_thread(save_preset_prompts_batch, items)
    return {'presets': presets}


@router.delete('/presets/{slot_id}')
async def reset_scene_preset(
    slot_id: str,
    _store: Store = Depends(_dep_store),
) -> dict:
    """Drop the custom override; ``all`` restores every factory preset."""
    if slot_id != 'all':
        known = await asyncio.to_thread(_known_slot_ids)
        if slot_id not in known:
            raise HTTPException(
                status_code=404, detail=f'未知预设槽位：{slot_id}'
            )
    await asyncio.to_thread(reset_preset_prompt, slot_id)
    return {'presets': await asyncio.to_thread(list_presets)}


@router.get('/ai-models')
async def get_ai_models(
    response: Response,
    _store: Store = Depends(_dep_store),
    refresh: bool = Query(False),
) -> dict[str, object]:
    response.headers.update(_NO_CACHE)
    await refresh_gateway_catalog(force=refresh)
    return all_model_options()


@router.get('/items', response_model=MaterialCenterListResponse)
async def list_items(
    response: Response,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
    q: str = Query(''),
    missing_type: str = Query('all'),
    shelf_status: str = Query('all'),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    rows = list(
        await db.scalars(
            select(MaterialCenterItem)
            .where(MaterialCenterItem.store_id == store.id)
            .order_by(desc(MaterialCenterItem.updated_at))
        )
    )
    item_ids = [r.id for r in rows]
    cands_by_item: dict[str, list[MaterialCenterCandidate]] = {
        rid: [] for rid in item_ids
    }
    if item_ids:
        all_cands = list(
            await db.scalars(
                select(MaterialCenterCandidate)
                .where(MaterialCenterCandidate.center_item_id.in_(item_ids))
                .order_by(desc(MaterialCenterCandidate.created_at))
            )
        )
        for c in all_cands:
            cands_by_item.setdefault(c.center_item_id, []).append(c)

    all_pairs = [(r, cands_by_item.get(r.id, [])) for r in rows]
    counts = service.compute_counts(all_pairs)
    last_synced_at = max(
        (r.last_synced_at for r in rows if r.last_synced_at), default=None
    )

    clean_q = q.strip().lower()
    filtered: list[
        tuple[MaterialCenterItem, list[MaterialCenterCandidate]]
    ] = []
    for item, cands in all_pairs:
        if clean_q and (
            clean_q not in item.item_id.lower()
            and clean_q not in item.title.lower()
        ):
            continue
        if shelf_status != 'all' and item.shelf_status != shelf_status:
            continue
        missing = service._item_missing_types(item, cands)
        if missing_type in ('white_bg', 'transparent', 'scene', 'copy'):
            if missing_type not in missing:
                continue
        elif missing_type == 'pending_human_review':
            if item.status != 'pending_human_review':
                continue
        elif missing_type == 'ready':
            if item.status != 'ready':
                continue
        elif missing_type == 'done':
            if item.status != 'done':
                continue
        filtered.append((item, cands))

    page_slice = filtered[offset : offset + limit]
    return {
        'items': [service.serialize_item(i, c) for i, c in page_slice],
        'total': len(filtered),
        'counts': counts,
        'last_synced_at': last_synced_at,
    }


@router.post('/sync', response_model=MaterialCenterSyncResponse)
async def sync_from_qianniu(
    body: SyncMaterialCenterRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
) -> dict[str, Any]:
    try:
        items, total_remote = await service.sync_material_items(
            db,
            store,
            manager,
            query=body.query,
            page=body.page,
            page_size=body.page_size,
            fetch_slots=body.fetch_slots,
        )
    except MaterialReadError as exc:
        raise _translate_read_error(exc) from exc
    return {
        'synced_count': len(items),
        'total_remote': total_remote,
        'items': items,
    }


@router.post(
    '/items/{item_id}/generate', response_model=MaterialCandidateActionResponse
)
async def generate_candidate(
    item_id: str,
    body: GenerateMaterialRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        with claim_material_item(store.id, item_id):
            cand, item, all_cands = await service.generate_material_candidate(
                db,
                store,
                item_id,
                material_type=body.material_type,
                reference_slots=body.reference_slots,
                target_aspect=body.target_aspect,
                custom_prompt=body.custom_prompt,
                preset_slot_id=body.preset_slot_id,
                preset_context=body.preset_context,
                text_mode=body.text_mode,
                text_blocks=[block.model_dump() for block in body.text_blocks],
                ai_model=body.ai_model,
                review_model=body.review_model,
                auto_review=body.auto_review,
            )
    except MaterialSpecError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        'candidate': service._candidate_out(store.id, cand),
        'item': service.serialize_item(item, all_cands),
    }


@router.post(
    '/items/{item_id}/cutout-transparent',
    response_model=MaterialCandidateActionResponse,
)
async def cutout_transparent(
    item_id: str,
    body: CutoutTransparentRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        with claim_material_item(store.id, item_id):
            (
                cand,
                item,
                all_cands,
            ) = await service.cutout_from_white_bg_candidate(
                db,
                store,
                item_id,
                source_candidate_id=body.source_candidate_id,
                review_model=body.review_model,
                auto_review=body.auto_review,
            )
    except MaterialSpecError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        'candidate': service._candidate_out(store.id, cand),
        'item': service.serialize_item(item, all_cands),
    }


@router.post(
    '/items/{item_id}/purify-white',
    response_model=MaterialCandidateActionResponse,
)
async def purify_white(
    item_id: str,
    body: PurifyWhiteRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        with claim_material_item(store.id, item_id):
            cand, item, all_cands = await service.purify_white_candidate(
                db,
                store,
                item_id,
                candidate_id=body.candidate_id,
                review_model=body.review_model,
                auto_review=body.auto_review,
            )
    except MaterialSpecError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        'candidate': service._candidate_out(store.id, cand),
        'item': service.serialize_item(item, all_cands),
    }


@router.post(
    '/items/{item_id}/generate-copy', response_model=MaterialCenterItemOut
)
async def generate_copy(
    item_id: str,
    body: GenerateCopyRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        with claim_material_item(store.id, item_id):
            item, all_cands = await service.generate_item_copy_draft(
                db,
                store,
                item_id,
                reference_slots=body.reference_slots,
                model=body.model,
            )
    except MaterialSpecError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return service.serialize_item(item, all_cands)


@router.put('/items/{item_id}/copy', response_model=MaterialCenterItemOut)
async def update_copy(
    item_id: str,
    body: UpdateCopyRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    item, all_cands = await service.load_item_and_candidates(
        db, store.id, item_id
    )
    item.copy_draft = clamp_copy_fields(body.model_dump())
    item.updated_at = service._now_iso()
    await db.commit()
    await db.refresh(item)
    return service.serialize_item(item, all_cands)


@router.post(
    '/items/{item_id}/upload', response_model=MaterialCandidateActionResponse
)
async def upload_material_file(
    item_id: str,
    material_type: str = Form(...),
    target_aspect: str = Form('1:1'),
    auto_review: bool = Form(True),
    review_model: str | None = Form(None),
    file: UploadFile = File(...),
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    raw = await file.read(MATERIAL_MAX_BYTES + 1)
    if len(raw) > MATERIAL_MAX_BYTES:
        raise HTTPException(status_code=422, detail='上传图片超过千牛 3MB 上限')
    try:
        cand, item, all_cands = await service.save_uploaded_material_candidate(
            db,
            store,
            item_id,
            material_type=material_type,
            target_aspect=target_aspect,
            raw_bytes=raw,
            review_model=review_model,
            auto_review=auto_review,
        )
    except MaterialSpecError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        'candidate': service._candidate_out(store.id, cand),
        'item': service.serialize_item(item, all_cands),
    }


@router.post(
    '/items/{item_id}/candidates/{candidate_id}/review',
    response_model=MaterialCandidateActionResponse,
)
async def ai_review_candidate(
    item_id: str,
    candidate_id: str,
    body: ReviewCandidateRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    item, all_cands = await service.load_item_and_candidates(
        db, store.id, item_id
    )
    cand = next((c for c in all_cands if c.candidate_id == candidate_id), None)
    if cand is None:
        raise HTTPException(status_code=404, detail='候选素材不存在')
    await service._run_review_and_save(
        db, item, cand, review_model=body.review_model, auto_review=True
    )
    item.status = service._compute_item_status(item, all_cands)
    item.updated_at = service._now_iso()
    await db.commit()
    await db.refresh(cand)
    await db.refresh(item)
    return {
        'candidate': service._candidate_out(store.id, cand),
        'item': service.serialize_item(item, all_cands),
    }


@router.post(
    '/items/{item_id}/candidates/{candidate_id}/human-review',
    response_model=MaterialCenterItemOut,
)
async def human_review_candidate(
    item_id: str,
    candidate_id: str,
    body: HumanReviewRequest,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    item, all_cands = await service.load_item_and_candidates(
        db, store.id, item_id
    )
    cand = next((c for c in all_cands if c.candidate_id == candidate_id), None)
    if cand is None:
        raise HTTPException(status_code=404, detail='候选素材不存在')
    if body.decision == 'approve' and not overlay_review_allows_approval(cand):
        raise HTTPException(
            status_code=409,
            detail='压字成品须先通过 AI 素材及文案合规审核',
        )
    now = service._now_iso()
    cand.human_review = {
        'decision': body.decision,
        'note': (body.note or '').strip() or None,
        'checklist': dict(body.checklist),
        'reviewed_at': now,
    }
    item.status = service._compute_item_status(item, all_cands)
    item.updated_at = now
    await db.commit()
    await db.refresh(item)
    return service.serialize_item(item, all_cands)


@router.delete(
    '/items/{item_id}/candidates/{candidate_id}',
    response_model=MaterialCenterItemOut,
)
async def delete_candidate(
    item_id: str,
    candidate_id: str,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    item, all_cands = await service.load_item_and_candidates(
        db, store.id, item_id
    )
    cand = next((c for c in all_cands if c.candidate_id == candidate_id), None)
    if cand is None:
        raise HTTPException(status_code=404, detail='候选素材不存在')
    remaining = [c for c in all_cands if c.candidate_id != candidate_id]
    await db.delete(cand)
    item.status = service._compute_item_status(item, remaining)
    item.updated_at = service._now_iso()
    await db.commit()
    await db.refresh(item)
    return service.serialize_item(item, remaining)


@router.get('/candidates/{candidate_id}/download')
async def download_candidate(
    candidate_id: str,
    attachment: bool = Query(True),
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
):
    cand = await db.get(MaterialCenterCandidate, candidate_id)
    if cand is None or cand.store_id != store.id:
        raise HTTPException(status_code=404, detail='候选素材不存在')
    path = await asyncio.to_thread(
        service.resolve_material_asset_path, cand.image_path
    )
    exists = await asyncio.to_thread(path.is_file)
    if not exists:
        raise HTTPException(status_code=404, detail='素材文件已不存在')
    if attachment:
        return serve_file(path, path.name, 'application/octet-stream')
    media_type = 'image/png' if path.suffix.lower() == '.png' else 'image/jpeg'
    return serve_file(path, path.name, media_type)


@router.get('/items/{item_id}/archive.zip')
async def download_item_archive(
    item_id: str,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
) -> Response:
    item, all_cands = await service.load_item_and_candidates(
        db, store.id, item_id
    )
    zip_bytes = await asyncio.to_thread(
        service.pack_material_archive_sync, item, all_cands
    )
    safe_id = re.sub(r'[^A-Za-z0-9_-]', '_', item.item_id) or 'item'
    return Response(
        content=zip_bytes,
        media_type='application/zip',
        headers={
            'Content-Disposition': (
                f'attachment; filename="materials_{safe_id}.zip"'
            ),
            'X-Content-Type-Options': 'nosniff',
        },
    )


@router.post(
    '/items/{item_id}/writeback',
    response_model=MaterialWritebackResponse,
)
async def writeback_item_to_qianniu(
    item_id: str,
    body: WritebackMaterialCenterRequest,
    response: Response,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        return await qianniu_writeback.writeback_material_item(
            db,
            store,
            manager,
            item_id,
            material_types=body.material_types,
            include_copy=body.include_copy,
            candidate_ids=body.candidate_ids,
        )
    except MaterialWritebackError as exc:
        raise _translate_writeback_error(exc) from exc


@router.get('/read-only/{entry}')
async def get_readonly_entry(
    entry: str,
    response: Response,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
):
    response.headers.update(_NO_CACHE)
    if entry == 'feeds':
        return await load_material_page(
            db, store.id, 'feeds', page, 20, MaterialItem
        )
    if entry == 'tests':
        return await load_material_page(
            db, store.id, 'tests', page, 10, MaterialTest
        )
    raise HTTPException(status_code=404, detail='不支持的只读入口')


@router.post('/read-only/{entry}/refresh')
async def refresh_readonly_entry(
    entry: str,
    response: Response,
    store: Store = Depends(_dep_store),
    db: AsyncSession = Depends(get_db),
    manager: Any = Depends(get_browser_manager),
    page: int = Query(1, ge=1),
):
    response.headers.update(_NO_CACHE)
    try:
        if entry == 'feeds':
            raw = await fetch_material_query(
                store,
                manager,
                MaterialQuery.FEEDS,
                {
                    'pageNo': page,
                    'pageSize': 20,
                    'scene': 'material_center',
                    'condition': '{}',
                    'orderBys': '',
                    'statWindow': '30d',
                    'source': 'qn_material_center',
                },
            )
            parsed = parse_feed_materials(
                require_material_response(raw, mtop=True), page
            )
            return await save_material_page(
                db, store.id, 'feeds', 20, parsed, MaterialItem
            )
        if entry == 'tests':
            raw = await fetch_material_query(
                store,
                manager,
                MaterialQuery.TESTS,
                {
                    'modelCode': 'image_test_mgr',
                    'params': '{"tabCode":"all"}',
                    'currentPage': page,
                    'pageSize': 10,
                },
            )
            parsed_t = parse_material_tests(
                require_material_response(raw, mtop=True), page
            )
            return await save_material_page(
                db, store.id, 'tests', 10, parsed_t, MaterialTest
            )
    except MaterialReadError as exc:
        raise _translate_read_error(exc) from exc
    raise HTTPException(status_code=404, detail='不支持的只读入口')
