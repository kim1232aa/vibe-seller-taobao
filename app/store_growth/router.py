"""FastAPI router for Store Growth batch-2 capabilities."""

from __future__ import annotations

import asyncio
from functools import lru_cache
import importlib.util
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.repository import require_taobao_store
from app.models.store import Store
from app.models.user import User
from app.store_growth import (
    guanghe_comments,
    guanghe_content,
    llm_judge,
    sentiment,
    title_jev,
)
from app.store_growth.errors import StoreGrowthError
from app.store_growth.guanghe_media import safe_card_path
from app.store_growth.storage import GrowthStore, get_growth_root

_NO_CACHE = {'Cache-Control': 'no-store'}


class StoreGrowthRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def wrapped(request: Request):
            try:
                response = await handler(request)
                response.headers.update(_NO_CACHE)
                return response
            except StoreGrowthError as exc:
                raise HTTPException(
                    status_code=exc.status_code,
                    detail={
                        'code': exc.code,
                        'message': exc.message,
                        'details': exc.details,
                    },
                    headers=_NO_CACHE,
                )

        return wrapped


async def default_dep_store(
    store_id: str,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Store:
    return await require_taobao_store(db, store_id)


async def default_human_user(
    request: Request, user: User = Depends(get_current_user)
) -> User:
    if (
        getattr(request.state, 'auth_via', '') not in ('session', 'no_auth')
        or getattr(user, 'role', '') == 'ai_bot'
    ):
        raise HTTPException(
            status_code=403,
            detail={
                'code': 'human_confirmation_required',
                'message': '请由人工在网页界面确认授权；服务凭据或 AI 机器人不能代替人审提交。',
            },
        )
    return user


@lru_cache(maxsize=1)
def get_growth_store() -> GrowthStore:
    return GrowthStore(get_growth_root() / 'growth.sqlite3')


def get_title_gateway_factory():
    return title_jev.UnverifiedTitleGateway


def get_guanghe_gateway_factory():
    return guanghe_content.StoreGuangheBrowserGateway


def get_comment_gateway_factory():
    return guanghe_comments.StoreGuangheCommentGateway


def get_title_judge_caller():
    return None


def get_sentiment_search_fn():
    return None


def _pillow_available() -> bool:
    return importlib.util.find_spec('PIL') is not None


def create_growth_router(
    *,
    prefix: str = '/growth',
    store_dep: Any = None,
    human_dep: Any = None,
) -> APIRouter:
    """Create the store-growth router; shareable across item-manage or standalone."""
    dep_store = store_dep or default_dep_store
    dep_human = human_dep or default_human_user
    router = APIRouter(
        prefix=prefix,
        tags=['store-growth'],
        route_class=StoreGrowthRoute,
    )

    @router.get('/capabilities')
    async def capabilities(_store: Store = Depends(dep_store)) -> dict[str, Any]:
        profiles = await asyncio.to_thread(llm_judge.list_safe_profiles)
        pillow_ok = await asyncio.to_thread(_pillow_available)
        search_provider = sentiment.configured_search_provider_name()
        return {
            'title_cdp_adapter_verified': title_jev.TITLE_CDP_ADAPTER_VERIFIED,
            'guanghe_publish_adapter_verified': (
                guanghe_content.GUANGHE_PUBLISH_ADAPTER_VERIFIED
            ),
            'comment_reply_adapter_verified': (
                guanghe_comments.COMMENT_REPLY_ADAPTER_VERIFIED
            ),
            'pillow_available': pillow_ok,
            'ai_profiles': profiles,
            'sentiment_search_provider': search_provider or None,
            'sentiment_sources': list(sentiment.SOURCE_CATALOG),
            'notices': [
                '千牛标题直写、光合发布表单、光合评论回复提交控件尚未在真实店铺核实，默认保留校验/草稿/导出与本店页面回读。',
                '「问大家」与评价管理仅千牛 PC/手机客户端可达，Web 端不自动回复。',
                '舆情仅支持商户自有数据导入或已配置的公开允许检索；受限平台不爬取也不绕过验证码。',
            ],
        }

    # ── Titles: two-round Jev structured review ──────────────────────

    @router.post('/titles/prepare')
    async def prepare_titles(
        body: title_jev.TitlePrepareRequest,
        _store: Store = Depends(dep_store),
    ) -> dict[str, Any]:
        return await asyncio.to_thread(title_jev.prepare_title_batch, body)

    @router.post('/titles/judge')
    async def judge_titles(
        body: title_jev.TitleJudgeRequest,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
        caller: Any = Depends(get_title_judge_caller),
    ) -> dict[str, Any]:
        return await title_jev.run_title_jev_batch(
            store.id,
            user.id,
            body,
            growth_store,
            caller=caller,
        )

    @router.get('/titles/plans/{plan_id}')
    async def get_title_plan(
        plan_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        plan = await title_jev.get_title_plan(
            store.id, user.id, plan_id, growth_store
        )
        return title_jev.public_title_plan(plan)

    @router.post('/titles/plans/{plan_id}/confirm')
    async def confirm_title_plan(
        plan_id: str,
        body: title_jev.TitleConfirmRequest,
        store: Store = Depends(dep_store),
        user: User = Depends(dep_human),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await title_jev.confirm_title_plan(
            store.id, user.id, plan_id, body, growth_store
        )

    @router.get('/titles/plans/{plan_id}/export')
    async def export_title_plan(
        plan_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        plan = await title_jev.get_title_plan(
            store.id, user.id, plan_id, growth_store
        )
        return await asyncio.to_thread(title_jev.export_title_plan, plan)

    @router.post('/titles/plans/{plan_id}/execute')
    async def execute_title_plan(
        plan_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(dep_human),
        growth_store: GrowthStore = Depends(get_growth_store),
        factory: Any = Depends(get_title_gateway_factory),
    ) -> dict[str, Any]:
        return await title_jev.execute_title_plan(
            store.id, user.id, plan_id, factory(store), growth_store
        )

    @router.post('/titles/plans/{plan_id}/readback')
    async def readback_title_plan(
        plan_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
        factory: Any = Depends(get_title_gateway_factory),
    ) -> dict[str, Any]:
        return await title_jev.readback_title_plan(
            store.id, user.id, plan_id, factory(store), growth_store
        )

    # ── Guanghe drafts, PIL cards, human review & readback ───────────

    @router.get('/guanghe/templates')
    async def guanghe_templates(
        _store: Store = Depends(dep_store),
    ) -> dict[str, Any]:
        return {
            'topic_meta': guanghe_content.TOPIC_META,
            'calendar': list(guanghe_content.CALENDAR_TEMPLATES),
        }

    @router.get('/guanghe/drafts')
    async def list_guanghe_drafts(
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await guanghe_content.list_guanghe_drafts(
            store.id, user.id, growth_store
        )

    @router.post('/guanghe/drafts')
    async def save_guanghe_draft(
        body: guanghe_content.GuangheDraftInput,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await guanghe_content.save_guanghe_draft(
            store.id,
            user.id,
            body,
            growth_store,
            growth_root=growth_store.db_path.parent,
        )

    @router.post('/guanghe/drafts/{draft_id}/render-card')
    async def render_guanghe_card(
        draft_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await guanghe_content.render_draft_card(
            store.id,
            user.id,
            draft_id,
            growth_store,
            growth_root=growth_store.db_path.parent,
        )

    @router.get('/guanghe/drafts/{draft_id}/card')
    async def get_guanghe_card(
        draft_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> FileResponse:
        await guanghe_content.get_guanghe_draft(
            store.id, user.id, draft_id, growth_store
        )
        card_path = safe_card_path(growth_store.db_path.parent, draft_id)
        if not await asyncio.to_thread(card_path.is_file):
            raise StoreGrowthError(
                'card_not_found', '尚未生成该草稿的知识图卡', status_code=404
            )
        return FileResponse(
            card_path, media_type='image/jpeg', headers=_NO_CACHE
        )

    @router.get('/guanghe/drafts/{draft_id}/bundle')
    async def download_guanghe_bundle(
        draft_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> Response:
        archive = await guanghe_content.export_guanghe_bundle(
            store.id,
            user.id,
            draft_id,
            growth_store,
            growth_root=growth_store.db_path.parent,
        )
        return Response(
            content=archive,
            media_type='application/zip',
            headers={
                **_NO_CACHE,
                'Content-Disposition': (
                    f'attachment; filename="guanghe-{draft_id[:8]}.zip"'
                ),
            },
        )

    @router.post('/guanghe/drafts/{draft_id}/approve')
    async def approve_guanghe_draft(
        draft_id: str,
        body: guanghe_content.GuangheApproveRequest,
        store: Store = Depends(dep_store),
        user: User = Depends(dep_human),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await guanghe_content.approve_guanghe_draft(
            store.id, user.id, draft_id, body, growth_store
        )

    @router.post('/guanghe/drafts/{draft_id}/submit')
    async def submit_guanghe_draft(
        draft_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(dep_human),
        growth_store: GrowthStore = Depends(get_growth_store),
        factory: Any = Depends(get_guanghe_gateway_factory),
    ) -> dict[str, Any]:
        return await guanghe_content.submit_guanghe_draft(
            store.id, user.id, draft_id, factory(store), growth_store
        )

    @router.post('/guanghe/drafts/{draft_id}/readback')
    async def readback_guanghe_draft(
        draft_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
        factory: Any = Depends(get_guanghe_gateway_factory),
    ) -> dict[str, Any]:
        return await guanghe_content.readback_guanghe_draft(
            store.id, user.id, draft_id, factory(store), growth_store
        )

    # ── Own-store Guanghe comments queue & single-reply gate ─────────

    @router.get('/comments')
    async def list_comments(
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await guanghe_comments.list_store_comments(
            store.id, user.id, growth_store
        )

    @router.post('/comments/ingest')
    async def ingest_comments(
        body: guanghe_comments.CommentIngestRequest,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
        caller: Any = Depends(get_title_judge_caller),
    ) -> dict[str, Any]:
        return await guanghe_comments.ingest_store_comments(
            store.id, user.id, body, growth_store, caller=caller
        )

    @router.post('/comments/scan')
    async def scan_comments(
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
        factory: Any = Depends(get_comment_gateway_factory),
    ) -> dict[str, Any]:
        return await guanghe_comments.scan_store_comments_from_browser(
            store.id, user.id, factory(store), growth_store
        )

    @router.post('/comments/{comment_id}/draft')
    async def update_comment_draft(
        comment_id: str,
        body: guanghe_comments.CommentDraftUpdate,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await guanghe_comments.update_comment_draft(
            store.id, user.id, comment_id, body, growth_store
        )

    @router.post('/comments/{comment_id}/authorize-reply')
    async def authorize_comment_reply(
        comment_id: str,
        body: guanghe_comments.SingleCommentAuthorizeRequest,
        store: Store = Depends(dep_store),
        user: User = Depends(dep_human),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        if body.comment_id != comment_id:
            raise StoreGrowthError(
                'comment_id_mismatch', '路径评论 ID 与请求体不一致', status_code=400
            )
        return await guanghe_comments.authorize_single_reply(
            store.id, user.id, body, growth_store
        )

    @router.post('/comments/{comment_id}/submit')
    async def submit_comment_reply(
        comment_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(dep_human),
        growth_store: GrowthStore = Depends(get_growth_store),
        factory: Any = Depends(get_comment_gateway_factory),
    ) -> dict[str, Any]:
        return await guanghe_comments.submit_single_reply(
            store.id, user.id, comment_id, factory(store), growth_store
        )

    @router.post('/comments/{comment_id}/readback')
    async def readback_comment_reply(
        comment_id: str,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
        factory: Any = Depends(get_comment_gateway_factory),
    ) -> dict[str, Any]:
        return await guanghe_comments.readback_single_reply(
            store.id, user.id, comment_id, factory(store), growth_store
        )

    # ── Sentiment & public/merchant feedback search & import ─────────

    @router.get('/sentiment/sources')
    async def sentiment_sources(
        _store: Store = Depends(dep_store),
    ) -> dict[str, Any]:
        return {
            'sources': list(sentiment.SOURCE_CATALOG),
            'search_provider_configured': bool(
                sentiment.configured_search_provider_name()
            ),
            'search_provider': sentiment.configured_search_provider_name() or None,
        }

    @router.get('/sentiment/items')
    async def list_sentiment_items(
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await sentiment.list_feedback(store.id, user.id, growth_store)

    @router.post('/sentiment/import')
    async def import_sentiment_items(
        body: sentiment.FeedbackImportRequest,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
    ) -> dict[str, Any]:
        return await sentiment.import_feedback(
            store.id, user.id, body, growth_store
        )

    @router.post('/sentiment/search')
    async def search_sentiment_items(
        body: sentiment.SentimentSearchRequest,
        store: Store = Depends(dep_store),
        user: User = Depends(get_current_user),
        growth_store: GrowthStore = Depends(get_growth_store),
        search_fn: Any = Depends(get_sentiment_search_fn),
    ) -> dict[str, Any]:
        return await sentiment.search_feedback(
            store.id, user.id, body, growth_store, search_fn=search_fn
        )

    return router


standalone_router = create_growth_router(prefix='/api/stores/{store_id}/store-growth')
