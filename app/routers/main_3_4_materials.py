"""Live refresh and local reads of Qianniu material and image-test pages."""

import asyncio
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.gateway_models import refresh_gateway_catalog
from app.main_3_4.material_storage import (
    StoredMaterialPage,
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
    MaterialPage,
    MaterialSlots,
    MaterialTest,
    parse_feed_materials,
    parse_material_page,
    parse_material_slots,
    parse_material_tests,
    require_material_response,
)
from app.main_3_4.repository import require_taobao_store
from app.main_3_4.vision_models_export import all_model_options
from app.main_3_4.wiring import get_browser_manager
from app.models.store import Store
from app.models.user import User

materials_router = APIRouter()
logger = logging.getLogger(__name__)
_NO_CACHE = {'Cache-Control': 'no-store'}
_DepPage = Annotated[int, Query(ge=1)]
_DepPageSize = Annotated[int, Query(ge=1, le=100)]
_DepManager = Annotated[Any, Depends(get_browser_manager)]
_DepDb = Annotated[AsyncSession, Depends(get_db)]
_YINHE_PAGE_SIZE = 10
_ERROR_MESSAGES = {
    'session_unavailable': '请在已绑定的店铺浏览器确认千牛登录状态，再重新查询。',
    'human_required': '千牛需要安全验证，请在已绑定的浏览器手动完成，再重新查询。',
    'sdk_unavailable': '请在已绑定的店铺浏览器打开千牛卖家中心，再重新查询。',
    'network_error': '千牛查询暂时不可用，请检查网络后重试。',
    'api_error': '千牛拒绝了本次查询。',
    'parse_error': '千牛返回的数据格式与预期不符，不能确认查询结果。',
}


async def _store(
    store_id: str,
    _user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Store:
    return await require_taobao_store(db, store_id)


_DepStore = Annotated[Store, Depends(_store)]


def _http_error(exc: MaterialReadError) -> HTTPException:
    code = exc.code
    # The client gets the code only; the evidence (field names, counts, a
    # URL's host) stays in the server log, where a parse_error can be told
    # apart from the next one.
    logger.warning('material read failed code=%s %s', code, exc.evidence)
    status = 409 if code in ('session_unavailable', 'human_required') else 502
    return HTTPException(
        status_code=status,
        detail={'code': code, 'message': _ERROR_MESSAGES[code]},
        headers=_NO_CACHE,
    )


async def _read(
    store: Store, manager: Any, query: MaterialQuery, data: dict[str, Any]
) -> dict[str, Any]:
    raw = await fetch_material_query(store, manager, query, data)
    return require_material_response(
        raw, mtop=query is not MaterialQuery.MATERIALS
    )


@materials_router.get('/materials', response_model=MaterialPage[MaterialItem])
async def list_materials(
    response: Response,
    store: _DepStore,
    manager: _DepManager,
    page: _DepPage = 1,
    page_size: _DepPageSize = _YINHE_PAGE_SIZE,
) -> MaterialPage[MaterialItem]:
    try:
        data = await _read(
            store,
            manager,
            MaterialQuery.MATERIALS,
            {
                'code': 'sellerMaterialDataListV2',
                'useNewForm': 'true',
                'sceneId': 24,
                'productionConfigId': 46,
                'currentPage': page,
                'pageSize': page_size,
            },
        )
        result = parse_material_page(data, page)
    except MaterialReadError as exc:
        raise _http_error(exc) from exc
    response.headers.update(_NO_CACHE)
    return result


@materials_router.get(
    '/materials/feeds', response_model=MaterialPage[MaterialItem]
)
async def list_feed_materials(
    response: Response,
    store: _DepStore,
    manager: _DepManager,
    page: _DepPage = 1,
    page_size: _DepPageSize = 20,
) -> MaterialPage[MaterialItem]:
    try:
        data = await _read(
            store,
            manager,
            MaterialQuery.FEEDS,
            {
                # Measured against the live API (totalCount 32, pageSize 10):
                # rows follow pageNo 1-based (pageNo 0 is clamped to page 1),
                # but the echoed pageIndex is always pageNo + 1, as a string.
                # So UI page N is pageNo N, echoed as "N+1" — see
                # parse_feed_materials, which checks that offset.
                'pageNo': page,
                'pageSize': page_size,
                'scene': 'material_center',
                'condition': '{}',
                'orderBys': '',
                'statWindow': '30d',
                'source': 'qn_material_center',
            },
        )
        result = parse_feed_materials(data, page)
    except MaterialReadError as exc:
        raise _http_error(exc) from exc
    response.headers.update(_NO_CACHE)
    return result


@materials_router.get(
    '/materials/{item_id}/slots', response_model=MaterialSlots
)
async def get_material_slots(
    response: Response,
    item_id: Annotated[str, Path(pattern=r'^[0-9]{1,32}$')],
    store: _DepStore,
    manager: _DepManager,
) -> MaterialSlots:
    payload_item_id: int | str = (
        int(item_id) if item_id.isdigit() and len(item_id) <= 15 else item_id
    )
    try:
        data = await _read(
            store, manager, MaterialQuery.SLOTS, {'itemId': payload_item_id}
        )
        result = parse_material_slots(data, item_id)
    except MaterialReadError as exc:
        raise _http_error(exc) from exc
    response.headers.update(_NO_CACHE)
    return result


@materials_router.get(
    '/material-tests', response_model=MaterialPage[MaterialTest]
)
async def list_material_tests(
    response: Response,
    store: _DepStore,
    manager: _DepManager,
    page: _DepPage = 1,
    page_size: _DepPageSize = _YINHE_PAGE_SIZE,
) -> MaterialPage[MaterialTest]:
    try:
        data = await _read(
            store,
            manager,
            MaterialQuery.TESTS,
            {
                'modelCode': 'image_test_mgr',
                'params': '{"tabCode":"all"}',
                'currentPage': page,
                'pageSize': page_size,
            },
        )
        result = parse_material_tests(data, page)
    except MaterialReadError as exc:
        raise _http_error(exc) from exc
    response.headers.update(_NO_CACHE)
    return result


_ENTRIES = {
    'center': (MaterialItem, list_materials),
    'feeds': (MaterialItem, list_feed_materials),
    'tests': (MaterialTest, list_material_tests),
}
_Entry = Annotated[str, Path(pattern=r'^(center|feeds|tests)$')]
_StoredPage = (
    StoredMaterialPage[MaterialItem] | StoredMaterialPage[MaterialTest]
)


@materials_router.get('/material-entries/{entry}', response_model=_StoredPage)
async def list_stored_materials(
    response: Response,
    entry: _Entry,
    store: _DepStore,
    db: _DepDb,
    page: _DepPage = 1,
    page_size: _DepPageSize = 20,
):
    response.headers.update(_NO_CACHE)
    model, _fetch = _ENTRIES[entry]
    size = _YINHE_PAGE_SIZE if entry in ('center', 'tests') else page_size
    return await load_material_page(db, store.id, entry, page, size, model)


@materials_router.post(
    '/material-entries/{entry}/refresh',
    response_model=_StoredPage,
)
async def refresh_material_entry(
    response: Response,
    entry: _Entry,
    store: _DepStore,
    db: _DepDb,
    manager: _DepManager,
    page: _DepPage = 1,
    page_size: _DepPageSize = 20,
):
    model, fetch = _ENTRIES[entry]
    size = _YINHE_PAGE_SIZE if entry in ('center', 'tests') else page_size
    result = await fetch(response, store, manager, page, size)
    return await save_material_page(db, store.id, entry, size, result, model)


@materials_router.get('/ai-models')
async def list_ai_models(
    response: Response,
    _store: _DepStore,
    refresh: bool = Query(False),
) -> dict[str, object]:
    """The model ids the workbench may send, discovered from configured gateways."""
    response.headers.update(_NO_CACHE)
    await refresh_gateway_catalog(force=refresh)
    return await asyncio.to_thread(
        all_model_options, include_generation_pool=True
    )
