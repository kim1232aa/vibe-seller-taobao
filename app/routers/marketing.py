"""营销活动 / 优惠券 / 折扣草稿路由（预览 → 人工确认 → 任务执行）。

端点不可知（参考笔记只有方法名），本路由只管理草稿与确认状态机；
真正的写操作由 AI 任务按 qianniu-marketing 技能在店铺浏览器里执行。
"""

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.marketing.execution import build_task_prompt
from app.marketing.models import (
    CouponTerms,
    DiscountTerms,
    DraftStatus,
    ItemResult,
    ItemScope,
    MarketingDraft,
    MarketingItem,
    MarketingKind,
)
from app.marketing.preview import build_preview, validate_draft
from app.marketing.store import (
    MarketingStateError,
    MarketingStore,
    get_marketing_root,
)
from app.models.store import Store
from app.models.user import User

router = APIRouter(prefix='/api/marketing', tags=['marketing'])

_stores: dict[Path, MarketingStore] = {}


def get_marketing_store() -> MarketingStore:
    root = get_marketing_root()
    store = _stores.get(root)
    if store is None:
        store = MarketingStore(root / 'drafts.json')
        _stores[root] = store
    return store


class CreateDraftRequest(BaseModel):
    store_id: str
    kind: MarketingKind
    name: str
    start_at: str
    end_at: str
    scope: ItemScope = Field(default_factory=ItemScope)
    coupon: CouponTerms | None = None
    discount: DiscountTerms | None = None
    notes: str = ''


class UpdateDraftRequest(BaseModel):
    name: str | None = None
    start_at: str | None = None
    end_at: str | None = None
    scope: ItemScope | None = None
    coupon: CouponTerms | None = None
    discount: DiscountTerms | None = None
    notes: str | None = None


class PreviewRequest(BaseModel):
    items: list[MarketingItem] = Field(default_factory=list)


class ConfirmRequest(BaseModel):
    preview_hash: str = Field(min_length=8, max_length=128)


class ExecutionRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=128)


class ResultsRequest(BaseModel):
    results: list[ItemResult] = Field(default_factory=list)
    finished: bool | None = None


def _state_error(exc: MarketingStateError) -> HTTPException:
    return HTTPException(status_code=409, detail=str(exc))


def _draft_or_404(store: MarketingStore, draft_id: str) -> dict[str, Any]:
    row = store.get(draft_id)
    if row is None:
        raise HTTPException(status_code=404, detail='草稿不存在')
    return row


@router.get('/drafts')
async def list_drafts(
    store_id: str | None = None,
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    rows = await asyncio.to_thread(store.list_drafts, store_id)
    return {'drafts': rows}


@router.post('/drafts')
async def create_draft(
    body: CreateDraftRequest,
    db: AsyncSession = Depends(get_db),
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if await db.get(Store, body.store_id) is None:
        raise HTTPException(status_code=404, detail='目标店铺不存在')
    try:
        draft = MarketingDraft(
            store_id=body.store_id,
            kind=body.kind,
            name=body.name,
            start_at=body.start_at,
            end_at=body.end_at,
            scope=body.scope,
            coupon=body.coupon,
            discount=body.discount,
            notes=body.notes,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=f'草稿无效：{exc}') from exc
    if issues := validate_draft(draft):
        raise HTTPException(status_code=400, detail='；'.join(issues))
    row = await asyncio.to_thread(store.create, draft)
    return {'draft': row}


@router.get('/drafts/{draft_id}')
async def get_draft(
    draft_id: str,
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    row = await asyncio.to_thread(_draft_or_404, store, draft_id)
    return {'draft': row}


@router.put('/drafts/{draft_id}')
async def update_draft(
    draft_id: str,
    body: UpdateDraftRequest,
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True, mode='json')
    try:
        row = await asyncio.to_thread(store.update, draft_id, changes)
    except MarketingStateError as exc:
        raise _state_error(exc) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=f'草稿无效：{exc}') from exc
    return {'draft': row}


@router.post('/drafts/{draft_id}/preview')
async def preview_draft(
    draft_id: str,
    body: PreviewRequest = Body(default_factory=PreviewRequest),
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    row = await asyncio.to_thread(_draft_or_404, store, draft_id)
    try:
        draft = MarketingDraft.model_validate(row)
        preview = build_preview(draft, body.items)
        saved = await asyncio.to_thread(store.save_preview, draft_id, preview)
    except MarketingStateError as exc:
        raise _state_error(exc) from exc
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {'draft': saved, 'preview': saved.get('preview')}


@router.post('/drafts/{draft_id}/confirm')
async def confirm_draft(
    draft_id: str,
    body: ConfirmRequest,
    store: MarketingStore = Depends(get_marketing_store),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    by = getattr(user, 'username', '') or str(getattr(user, 'id', ''))
    try:
        row = await asyncio.to_thread(
            store.confirm,
            draft_id,
            preview_hash=body.preview_hash,
            confirmed_by=by,
        )
    except MarketingStateError as exc:
        raise _state_error(exc) from exc
    return {'draft': row}


@router.post('/drafts/{draft_id}/cancel')
async def cancel_draft(
    draft_id: str,
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        row = await asyncio.to_thread(store.cancel, draft_id)
    except MarketingStateError as exc:
        raise _state_error(exc) from exc
    return {'draft': row}


@router.post('/drafts/{draft_id}/execution')
async def mark_execution(
    draft_id: str,
    body: ExecutionRequest,
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        row = await asyncio.to_thread(
            store.mark_executing, draft_id, body.task_id
        )
    except MarketingStateError as exc:
        raise _state_error(exc) from exc
    return {'draft': row}


@router.post('/drafts/{draft_id}/results')
async def record_results(
    draft_id: str,
    body: ResultsRequest,
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    results = [item.model_dump(mode='json') for item in body.results]
    try:
        row = await asyncio.to_thread(
            store.record_results, draft_id, results, finished=body.finished
        )
    except MarketingStateError as exc:
        raise _state_error(exc) from exc
    return {'draft': row}


@router.get('/drafts/{draft_id}/task-prompt')
async def task_prompt(
    draft_id: str,
    db: AsyncSession = Depends(get_db),
    store: MarketingStore = Depends(get_marketing_store),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    row = await asyncio.to_thread(_draft_or_404, store, draft_id)
    if row.get('status') not in (
        DraftStatus.CONFIRMED.value, DraftStatus.EXECUTING.value
    ):
        raise HTTPException(
            status_code=409, detail='草稿尚未人工确认，不能生成执行指令'
        )
    draft = MarketingDraft.model_validate(row)
    target = await db.get(Store, draft.store_id)
    prompt = build_task_prompt(
        draft, store_name=getattr(target, 'name', '') or ''
    )
    return {'prompt': prompt, 'skill': 'qianniu-marketing'}
