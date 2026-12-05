"""Independent store product-management API; registered by the app shell."""

import asyncio
import base64
from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import VIBE_SELLER_DIR
from app.database import get_db
from app.item_manage import excel, health
from app.item_manage.browser_gateway import LISTING_URL, open_gateway
from app.item_manage.errors import ItemManageError
from app.item_manage.excel_service import IMPORT_STEPS, ExcelWorkflow
from app.item_manage.schemas import (
    ActionPreview,
    ConfirmRequest,
    ExcelPreview,
    ExcelUpload,
    HealthRequest,
    QueryItems,
)
from app.item_manage.service import ItemManageService, public_plan
from app.item_manage.storage import PlanStore
from app.main_3_4.repository import require_taobao_store
from app.models.store import Store
from app.models.user import User
from app.store_growth.router import create_growth_router

_NO_CACHE = {'Cache-Control': 'no-store'}


class ItemManageRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def translated(request: Request):
            try:
                response = await handler(request)
                response.headers.update(_NO_CACHE)
                return response
            except ItemManageError as exc:
                status = 404 if exc.code == 'plan_not_found' else 409
                raise HTTPException(
                    status_code=status,
                    detail={'code': exc.code, 'message': exc.message},
                    headers=_NO_CACHE,
                )

        return translated


router = APIRouter(
    prefix='/api/stores/{store_id}/item-manage',
    tags=['item-manage'],
    route_class=ItemManageRoute,
)


async def dep_store(
    store_id: str,
    _user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Store:
    return await require_taobao_store(db, store_id)


async def human_user(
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
                'message': '请由人工在商品管理界面确认；服务凭据不能批准线上商品修改。',
            },
        )
    return user


@lru_cache(maxsize=1)
def get_service() -> ItemManageService:
    return ItemManageService(
        PlanStore(VIBE_SELLER_DIR / 'item_manage' / 'plans.sqlite3')
    )


def get_gateway_factory():
    return open_gateway


@router.get('/capabilities')
async def capabilities(_store: Store = Depends(dep_store)) -> dict:
    return {
        'route': 'official_browser',
        'listing_url': LISTING_URL,
        'excel_available': await asyncio.to_thread(excel.available),
        'max_batch_items': 50,
        'max_excel_rows': excel.MAX_ROWS,
        'max_file_bytes': excel.MAX_BYTES,
        'preview_minutes': 15,
        'batch_id_key': {
            'value': 'itemIds',
            'choices': ['itemIds', 'auctionids'],
            'verified': False,
            'message': '未验证；页面路线不发送该参数。',
        },
        'warnings': [
            '每次新开店铺标签页，读取所选列表首页；其他商品可输入 ID 精确查询。',
            '页面控件适配尚未经真实店铺验证；识别不清会暂停。',
        ],
        'steps': IMPORT_STEPS,
    }


@router.post('/items/query')
async def query_items(
    body: QueryItems,
    store: Store = Depends(dep_store),
    factory: Any = Depends(get_gateway_factory),
) -> dict:
    async with factory(store) as gateway:
        rows = await gateway.list_items(body.scope)
    return {
        'items': [r.model_dump() for r in rows],
        'scope': body.scope,
        'coverage': 'loaded_page',
        'warning': '只读取所选列表首页；可输入商品 ID 精确查询其他商品。',
    }


@router.post('/actions/preview')
async def preview_action(
    body: ActionPreview,
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
    factory: Any = Depends(get_gateway_factory),
) -> dict:
    async with factory(store) as gateway:
        plan = await service.preview_action(store.id, user.id, body, gateway)
    return public_plan(plan)


@router.get('/plans/{plan_id}')
async def get_plan(
    plan_id: str,
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
) -> dict:
    return public_plan(await service.get_plan(store.id, user.id, plan_id))


@router.post('/plans/{plan_id}/execute')
async def execute_action(
    plan_id: str,
    body: ConfirmRequest,
    store: Store = Depends(dep_store),
    user: User = Depends(human_user),
    service: ItemManageService = Depends(get_service),
    factory: Any = Depends(get_gateway_factory),
) -> dict:
    async with factory(store) as gateway:
        plan = await service.execute_action(
            store.id, user.id, plan_id, body, gateway
        )
    return public_plan(plan)


@router.post('/plans/{plan_id}/readback')
async def readback_action(
    plan_id: str,
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
    factory: Any = Depends(get_gateway_factory),
) -> dict:
    async with factory(store) as gateway:
        plan = await service.readback_action(
            store.id, user.id, plan_id, gateway
        )
    return public_plan(plan)


@router.post('/excel/inspect')
async def inspect_excel(
    body: ExcelUpload,
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
) -> dict:
    return await ExcelWorkflow(service).upload(store.id, user.id, body)


@router.post('/excel/export')
async def export_excel(
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
    factory: Any = Depends(get_gateway_factory),
) -> dict:
    async with factory(store) as gateway:
        filename, data = await gateway.export_excel()
    body = ExcelUpload(
        filename=filename, content_base64=base64.b64encode(data).decode()
    )
    workbook = await ExcelWorkflow(service).upload(store.id, user.id, body)
    return {**workbook, 'download': body.model_dump()}


@router.post('/excel/preview')
async def preview_excel(
    body: ExcelPreview,
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
) -> dict:
    return public_plan(
        await ExcelWorkflow(service).preview(store.id, user.id, body)
    )


@router.post('/plans/{plan_id}/file')
async def generate_excel(
    plan_id: str,
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
) -> dict:
    return await ExcelWorkflow(service).file(store.id, user.id, plan_id)


@router.post('/plans/{plan_id}/import')
async def begin_import(
    plan_id: str,
    body: ConfirmRequest,
    store: Store = Depends(dep_store),
    user: User = Depends(human_user),
    service: ItemManageService = Depends(get_service),
) -> dict:
    return public_plan(
        await ExcelWorkflow(service).begin_import(
            store.id,
            user.id,
            plan_id,
            body,
        )
    )


@router.post('/plans/{plan_id}/import-results')
async def import_results(
    plan_id: str,
    body: ExcelUpload,
    store: Store = Depends(dep_store),
    user: User = Depends(get_current_user),
    service: ItemManageService = Depends(get_service),
    factory: Any = Depends(get_gateway_factory),
) -> dict:
    flow = ExcelWorkflow(service)
    try:
        async with factory(store) as gateway:
            return public_plan(
                await flow.import_results(
                    store.id,
                    user.id,
                    plan_id,
                    body,
                    gateway,
                )
            )
    except ItemManageError as exc:
        if exc.code not in ('session_unavailable', 'human_required'):
            raise
        plan = await flow.import_results(store.id, user.id, plan_id, body, None)
        plan['warnings'] = list(dict.fromkeys([*plan['warnings'], exc.message]))
        return public_plan(await service.save(plan))


@router.post('/health/candidates')
async def health_candidates(
    body: HealthRequest,
    _store: Store = Depends(dep_store),
) -> dict:
    rows = await asyncio.to_thread(
        health.candidates,
        body.report,
        body.previous_report,
        report_date=body.report_date,
        previous_date=body.previous_date,
    )
    return {
        'items': rows,
        'warning': '体检文件不验证店铺归属；下架预览会在当前店铺重新核对商品。',
    }


router.include_router(
    create_growth_router(
        prefix='/growth',
        store_dep=dep_store,
        human_dep=human_user,
    )
)
