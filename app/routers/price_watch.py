from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.chat_bot import ChatBot
from app.models.user import User
from app.scheduler.price_watch import notify_price_alert
from app.taobao_collect.price_watch import (
    PriceWatchRepository,
    check_watch,
    price_watch_repository,
)
from app.taobao_collect.price_watch_browser import (
    collect_public_price,
    show_human_page,
)
from app.taobao_collect.price_watch_evidence import evidence_path

price_watch_router = APIRouter(prefix='/api/price-watch', tags=['price-watch'])


class WatchSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')

    label: str | None = Field(None, max_length=120)
    threshold_percent: str | float | None = None
    interval_minutes: int | None = Field(None, ge=1, le=10080)
    price_selector: str | None = Field(None, max_length=500)
    notify_bot_id: str | None = Field(None, max_length=100)
    paused: bool | None = None


class WatchCreate(WatchSettings):
    url: str = Field(max_length=2048)


def get_repository() -> PriceWatchRepository:
    return price_watch_repository()


def get_collector():
    return collect_public_price


async def _repo_call(repository, method, *args):
    try:
        return await asyncio.to_thread(getattr(repository, method), *args)
    except KeyError as exc:
        raise HTTPException(404, '价格监控记录不存在') from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


async def _check_bot(owner_id, bot_id):
    if not bot_id:
        return
    from app.database import async_session  # noqa: PLC0415

    async with async_session() as db:
        bot = await db.get(ChatBot, bot_id)
        if bot is None or bot.created_by != owner_id:
            raise HTTPException(400, '只能选择自己已配置的通知机器人')


@price_watch_router.get('')
async def list_watches(
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> dict[str, Any]:
    return {'items': await _repo_call(repository, 'list_watches', user.id)}


@price_watch_router.post('')
async def create_watch(
    body: WatchCreate,
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> dict:
    values = body.model_dump(exclude_none=True)
    if values.get('paused'):
        raise HTTPException(400, '创建后可在列表暂停监控')
    await _check_bot(user.id, body.notify_bot_id)
    return await _repo_call(repository, 'create', user.id, values)


@price_watch_router.get('/bots')
async def list_notification_bots(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await db.execute(
        select(ChatBot.id, ChatBot.name).where(
            ChatBot.created_by == user.id,
        )
    )
    return {'items': [{'id': row.id, 'name': row.name} for row in result]}


@price_watch_router.get('/alerts')
async def list_alerts(
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> dict:
    return {'items': await _repo_call(repository, 'alerts', user.id)}


@price_watch_router.post('/alerts/{alert_id}/ack')
async def acknowledge_alert(
    alert_id: str,
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> dict:
    return await _repo_call(repository, 'acknowledge', user.id, alert_id)


@price_watch_router.patch('/{watch_id}')
async def update_watch(
    watch_id: str,
    body: WatchSettings,
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> dict:
    await _repo_call(repository, 'get', user.id, watch_id)
    await _check_bot(user.id, body.notify_bot_id)
    return await _repo_call(
        repository,
        'update',
        user.id,
        watch_id,
        body.model_dump(exclude_none=True),
    )


@price_watch_router.get('/{watch_id}/history')
async def watch_history(
    watch_id: str,
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> dict:
    return {
        'items': await _repo_call(
            repository,
            'history',
            user.id,
            watch_id,
        )
    }


@price_watch_router.get('/{watch_id}/screenshots/{screenshot_id}')
async def price_screenshot(
    watch_id: str,
    screenshot_id: str,
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> FileResponse:
    await _repo_call(repository, 'get', user.id, watch_id)
    try:
        path = evidence_path(watch_id, screenshot_id)
    except ValueError as exc:
        raise HTTPException(404, '价格截图不存在') from exc
    if not await asyncio.to_thread(path.is_file):
        raise HTTPException(404, '价格截图不存在')
    return FileResponse(
        path,
        media_type='image/png',
        headers={'Cache-Control': 'private, no-store'},
    )


@price_watch_router.post('/{watch_id}/check')
async def check_price(
    watch_id: str,
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
    collect=Depends(get_collector),
) -> dict:
    await _repo_call(repository, 'get', user.id, watch_id)
    return await check_watch(
        repository,
        watch_id,
        collect=collect,
        notify=notify_price_alert,
    )


@price_watch_router.post('/{watch_id}/human-page')
async def open_human_page(
    watch_id: str,
    user: User = Depends(get_current_user),
    repository: PriceWatchRepository = Depends(get_repository),
) -> dict:
    watch = await _repo_call(repository, 'get', user.id, watch_id)
    if not watch['paused']:
        raise HTTPException(400, '该监控当前没有暂停')
    shown = await show_human_page(watch_id)
    return {
        'shown': shown,
        'message': (
            '请人工处理浏览器中的验证，完成后点击恢复监控'
            if shown
            else '验证页会话已结束，请恢复后重新检查并人工处理'
        ),
    }
