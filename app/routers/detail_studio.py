"""REST API router for the 7-slot Taobao detail-page studio."""

from __future__ import annotations

import asyncio
from typing import Any, Literal
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.detail_studio import batch_runner, composition, service, storage
from app.detail_studio.schemas import (
    BatchGenerateDetailRequest,
    BatchUpdateDetailSlotSizesRequest,
    CompositionRole,
    CreateDetailProjectRequest,
    DetailProjectOut,
    GenerateDetailSlotRequest,
    HumanReviewDetailSlotRequest,
    ImportReferencesFromUrlsRequest,
    PlanDetailSlotsRequest,
    RefineDetailSlotRequest,
    ReviewDetailSlotRequest,
    StoreItemSummaryOut,
    UpdateDetailProjectRequest,
    UpdateDetailSlotRequest,
)
from app.detail_studio.spec import (
    DetailStudioError,
    detail_model_capabilities,
    spec_metadata,
)
from app.main_3_4.ecommerce_presets import TEMPLATE_VARIABLES
from app.main_3_4.gateway_models import refresh_gateway_catalog
from app.main_3_4.vision_models_export import all_model_options
from app.models.user import User
from app.uploads import serve_file

router = APIRouter(
    prefix='/api/detail-studio',
    tags=['detail-studio'],
    dependencies=[Depends(get_current_user)],
)

_NO_CACHE = {'Cache-Control': 'no-store'}


def _translate_error(exc: DetailStudioError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={'code': exc.code, 'message': exc.message},
        headers=_NO_CACHE,
    )


async def _read_upload_files(
    files: list[UploadFile],
) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    for f in files[:14]:
        raw = await f.read(storage.MAX_REFERENCE_BYTES + 1)
        if len(raw) > storage.MAX_REFERENCE_BYTES:
            raise HTTPException(
                status_code=413,
                detail={
                    'code': 'IMAGE_TOO_LARGE',
                    'message': f'文件 {f.filename or ""} 超过 20MB 上限',
                },
            )
        out.append((f.filename or 'reference.jpg', raw))
    return out


def _build_detail_studio_models_payload() -> dict[str, Any]:
    opts = all_model_options()
    pool = opts.get('chatgpt_pool') or {}
    gen_models = list(dict.fromkeys([
        *opts['generation_models'],
        *pool.get('generation_models', []),
    ]))
    model_capabilities = {
        mid: detail_model_capabilities(mid) for mid in gen_models
    }
    return {
        **opts,
        'generation_models': gen_models,
        'model_capabilities': model_capabilities,
        'spec': spec_metadata(),
        'template_variables': TEMPLATE_VARIABLES,
    }


@router.get('/ai-models')
async def get_detail_studio_models(
    response: Response,
    refresh: bool = Query(False),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    await refresh_gateway_catalog(force=refresh)
    return await asyncio.to_thread(_build_detail_studio_models_payload)


@router.get('/model-capabilities')
async def get_detail_studio_model_capabilities(
    response: Response,
    model_id: str = Query(''),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    return await asyncio.to_thread(detail_model_capabilities, model_id)


@router.get('/store-items', response_model=list[StoreItemSummaryOut])
async def get_store_items(
    response: Response,
    store_id: str = Query(...),
    db: AsyncSession = Depends(get_db),
) -> list[StoreItemSummaryOut]:
    response.headers.update(_NO_CACHE)
    return await service.list_store_items_readonly(db, store_id)


@router.get('/projects', response_model=list[DetailProjectOut])
async def list_projects(
    response: Response,
    store_id: str | None = Query(None),
) -> list[DetailProjectOut]:
    response.headers.update(_NO_CACHE)
    return await service.list_projects(store_id=store_id)


@router.post('/projects', response_model=DetailProjectOut)
async def create_project(
    body: CreateDetailProjectRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.create_project(body, db=db)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.get('/projects/{project_id}', response_model=DetailProjectOut)
async def get_project(
    project_id: str,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.get_project(project_id)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.patch('/projects/{project_id}', response_model=DetailProjectOut)
async def update_project(
    project_id: str,
    body: UpdateDetailProjectRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.update_project(project_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.delete('/projects/{project_id}')
async def delete_project(
    project_id: str,
    response: Response,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(_NO_CACHE)
    try:
        await batch_runner.delete_project(project_id)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc
    return {'ok': True, 'deleted_id': project_id}


@router.post(
    '/projects/{project_id}/references/upload',
    response_model=DetailProjectOut,
)
async def upload_project_references(
    project_id: str,
    response: Response,
    files: list[UploadFile] = File(...),
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    payloads = await _read_upload_files(files)
    try:
        return await service.upload_references(project_id, payloads)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/references/from-urls',
    response_model=DetailProjectOut,
)
async def import_project_references(
    project_id: str,
    body: ImportReferencesFromUrlsRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.import_references_from_urls(project_id, body.urls)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.delete(
    '/projects/{project_id}/references/{ref_id}',
    response_model=DetailProjectOut,
)
async def delete_project_reference(
    project_id: str,
    ref_id: str,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.remove_reference(project_id, ref_id)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/plan',
    response_model=DetailProjectOut,
)
async def plan_project_slots(
    project_id: str,
    body: PlanDetailSlotsRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.plan_seven_slots(project_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.put(
    '/projects/{project_id}/slots/batch-size',
    response_model=DetailProjectOut,
)
async def batch_update_project_slot_sizes(
    project_id: str,
    body: BatchUpdateDetailSlotSizesRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.batch_update_slot_sizes(project_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.put(
    '/projects/{project_id}/slots/{slot_id}',
    response_model=DetailProjectOut,
)
async def update_project_slot(
    project_id: str,
    slot_id: str,
    body: UpdateDetailSlotRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.update_slot(project_id, slot_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/slots/{slot_id}/refine',
    response_model=DetailProjectOut,
)
async def refine_project_slot(
    project_id: str,
    slot_id: str,
    body: RefineDetailSlotRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await service.refine_slot(project_id, slot_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/slots/{slot_id}/generate',
    response_model=DetailProjectOut,
)
async def generate_project_slot(
    project_id: str,
    slot_id: str,
    body: GenerateDetailSlotRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await batch_runner.generate_one_slot(project_id, slot_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/slots/{slot_id}/review',
    response_model=DetailProjectOut,
)
async def review_project_slot(
    project_id: str,
    slot_id: str,
    body: ReviewDetailSlotRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await batch_runner.review_one_slot(
            project_id, slot_id, review_model=body.review_model
        )
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/slots/{slot_id}/human-review',
    response_model=DetailProjectOut,
)
async def human_review_project_slot(
    project_id: str,
    slot_id: str,
    body: HumanReviewDetailSlotRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await batch_runner.human_review_slot(project_id, slot_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/generate-batch',
    response_model=DetailProjectOut,
)
async def batch_generate_project(
    project_id: str,
    body: BatchGenerateDetailRequest,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await batch_runner.start_batch_generate(project_id, body)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.post(
    '/projects/{project_id}/stop',
    response_model=DetailProjectOut,
)
async def stop_project_batch(
    project_id: str,
    response: Response,
) -> DetailProjectOut:
    response.headers.update(_NO_CACHE)
    try:
        return await batch_runner.stop_batch_generate(project_id)
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.put(
    '/projects/{project_id}/composition/{role}', response_model=DetailProjectOut
)
async def upload_composition_image(
    project_id: str,
    role: CompositionRole,
    file: UploadFile = File(...),
) -> DetailProjectOut:
    ((filename, data),) = await _read_upload_files([file])
    try:
        return await asyncio.to_thread(
            composition.set_composition_image_sync,
            project_id,
            role,
            filename,
            data,
        )
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.delete(
    '/projects/{project_id}/composition/{role}', response_model=DetailProjectOut
)
async def remove_composition_image(
    project_id: str,
    role: CompositionRole,
) -> DetailProjectOut:
    try:
        return await asyncio.to_thread(
            composition.set_composition_image_sync,
            project_id,
            role,
            '',
            None,
        )
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc


@router.get('/projects/{project_id}/assets/{kind}/{filename}')
async def get_project_asset(
    project_id: str,
    kind: str,
    filename: str,
    attachment: bool = Query(False),
):
    try:
        target = await asyncio.to_thread(
            storage.resolve_project_asset_sync, project_id, kind, filename
        )
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc

    if attachment:
        return serve_file(target, target.name, 'application/octet-stream')
    suffix = target.suffix.lower()
    if suffix == '.png':
        media = 'image/png'
    elif suffix == '.webp':
        media = 'image/webp'
    else:
        media = 'image/jpeg'
    return serve_file(target, target.name, media)


@router.get('/projects/{project_id}/export.zip')
async def export_project_zip(
    project_id: str,
    approved_only: bool = Query(False),
    layout: Literal['slots', 'sliced'] = Query('slots'),
    slice_height_px: int = Query(
        composition.DEFAULT_SLICE_HEIGHT, ge=100, le=5000
    ),
) -> Response:
    try:
        if layout == 'sliced':
            zip_name, data = await asyncio.to_thread(
                composition.pack_sliced_zip_sync,
                project_id,
                approved_only=approved_only,
                slice_height_px=slice_height_px,
            )
        else:
            zip_name, data = await asyncio.to_thread(
                storage.pack_project_zip_sync,
                project_id,
                approved_only=approved_only,
            )
    except DetailStudioError as exc:
        raise _translate_error(exc) from exc

    encoded_name = quote(zip_name)
    return Response(
        content=data,
        media_type='application/zip',
        headers={
            'Content-Disposition': (
                f'attachment; filename="detail_7set.zip"; '
                f"filename*=UTF-8''{encoded_name}"
            ),
            'X-Content-Type-Options': 'nosniff',
            **_NO_CACHE,
        },
    )
