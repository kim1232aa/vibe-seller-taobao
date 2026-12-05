"""Authenticated Stage 7 Muse endpoints for video studio projects."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    Path as PathParam,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from app.auth import get_current_user
from app.muse import storyboard
from app.muse.models import MuseRatio, MuseWorkflowState
from app.muse.workflow import MuseWorkflow
from app.video_studio import VideoStudioError
from app.video_studio.safe_paths import MAX_ASSET_BYTES

_NO_CACHE = {'Cache-Control': 'no-store'}
SegmentIndex = Annotated[int, PathParam(ge=1, le=3)]
workflow = MuseWorkflow()


class MuseRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def with_muse_errors(request: Request):
            try:
                response = await handler(request)
            except VideoStudioError as exc:
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={
                        'code': exc.code,
                        'message': exc.message,
                        'retryable': exc.retryable,
                    },
                    headers=_NO_CACHE,
                ) from exc
            response.headers.update(_NO_CACHE)
            return response

        return with_muse_errors


router = APIRouter(
    prefix='/api/projects/{project_id}/stage7/muse',
    tags=['muse'],
    dependencies=[Depends(get_current_user)],
    route_class=MuseRoute,
)


class MuseConfigRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ratio: MuseRatio


class MuseGenerateAllRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fresh: bool = False


@router.get('')
async def get_muse(project_id: str) -> MuseWorkflowState:
    return await workflow.get_state(project_id)


@router.get('/references')
async def list_muse_references(project_id: str):
    return await asyncio.to_thread(storyboard.reference_choices, project_id)


@router.get('/references/file')
async def preview_muse_reference(project_id: str, file: str):
    path = await asyncio.to_thread(storyboard.reference_image, project_id, file)
    return FileResponse(path)


class StoryFrameRequest(BaseModel):
    replace: bool = False
    index: int | None = Field(default=None, ge=1, le=9)
    model: str | None = Field(default=None, max_length=120)
    ratio: MuseRatio | None = None


@router.post('/storyboard/generate')
async def generate_muse_frames(project_id: str, body: StoryFrameRequest):
    return await storyboard.generate_frames(
        project_id,
        index=body.index,
        replace=body.replace,
        model=body.model,
        ratio=body.ratio,
    )


@router.put('/config')
async def configure_muse(
    project_id: str, body: MuseConfigRequest
) -> MuseWorkflowState:
    return await workflow.set_ratio(project_id, body.ratio)


@router.post('/segments/{index}/generate', status_code=202)
async def generate_muse_segment(
    project_id: str, index: SegmentIndex
) -> MuseWorkflowState:
    return await workflow.start_generation(project_id, index=index)


@router.post('/generate-all', status_code=202)
async def generate_muse_all(
    project_id: str,
    body: MuseGenerateAllRequest = Body(default_factory=MuseGenerateAllRequest),
) -> MuseWorkflowState:
    return await workflow.start_generation(project_id, fresh=body.fresh)


@router.post('/synthesize')
async def synthesize_muse(project_id: str) -> MuseWorkflowState:
    return await workflow.synthesize(project_id)


def _video_response(path: Path) -> Response:
    return FileResponse(
        path,
        media_type='video/mp4',
        filename=path.name,
        content_disposition_type='inline',
        headers={'X-Content-Type-Options': 'nosniff'},
    )


@router.get('/segments/{index}/video')
async def get_muse_segment_video(
    project_id: str, index: SegmentIndex, manual: bool = False
) -> Response:
    return _video_response(
        await workflow.video_path(project_id, index, manual=manual)
    )


@router.get('/merged-video')
async def get_muse_merged_video(project_id: str) -> Response:
    return _video_response(await workflow.video_path(project_id))


@router.get('/subtitles')
async def get_muse_subtitles(project_id: str) -> dict[str, str]:
    path = await workflow.merged_artifact(
        project_id, 'srt_file', 'merged-subtitles.srt'
    )
    return {
        'content': await asyncio.to_thread(path.read_text, encoding='utf-8')
    }


@router.get('/quality-report')
async def get_muse_quality_report(project_id: str) -> dict:
    path = await workflow.merged_artifact(
        project_id, 'quality_report_file', 'quality-report.json'
    )
    return await asyncio.to_thread(lambda: json.loads(path.read_bytes()))


class MuseReferenceSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    storyboard_files: list[str] = Field(alias='storyboardFiles')
    character_image_ids: list[str] = Field(alias='characterImageIds')
    product_image_ids: list[str] = Field(alias='productImageIds')
    custom_image_files: list[str] = Field(alias='customImageFiles')


@router.put('/segments/{index}/images')
async def update_muse_images(
    project_id: str,
    index: SegmentIndex,
    body: MuseReferenceSelection,
) -> MuseWorkflowState:
    return await workflow.update_references(
        project_id,
        index,
        body.storyboard_files,
        body.character_image_ids,
        body.product_image_ids,
        body.custom_image_files,
    )


@router.post('/segments/{index}/images/upload')
async def upload_muse_image(
    project_id: str,
    index: SegmentIndex,
    image: Annotated[UploadFile, File()],
) -> MuseWorkflowState:
    try:
        raw = await image.read(MAX_ASSET_BYTES + 1)
    finally:
        await image.close()
    return await workflow.upload_reference(
        project_id, index, raw, image.filename or ''
    )
