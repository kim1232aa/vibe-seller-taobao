"""Catalog, recipe-access, and coverage ledger routes mounted on collect."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4.repository import store_platforms
from app.models.store import Store
from app.models.user import User
from app.taobao_collect import catalog, ledger
from app.taobao_collect.models import RPA_CODES, RpaError

catalog_subrouter = APIRouter()

_VERIFY_PATTERNS = (
    'punish',
    'captcha',
    'verify',
    '/antispider',
    'x5sec',
    '_____tmd_____',
    'fail_sys_user_validate',
    'nc_1_wrapper',
    'baxia-dialog',
    '滑块',
    '验证码',
    '安全验证',
    '人机验证',
    '访问过于频繁',
)
_PERMISSION_PATTERNS = (
    '无权限',
    '没有权限',
    '权限不足',
    '未开通',
    '仅限主账号',
    '主账号授权',
    '暂无权限',
    '禁止访问',
    'no permission',
    'unauthorized',
)
_PDD_LOGIN_PATTERNS = (
    '扫码登录',
    '账号登录',
    '账户登录',
    '手机号登录',
    '验证码登录',
    'mms.pinduoduo.com/login',
)
_SAFE_FILENAME_RE = re.compile(r'[^A-Za-z0-9_-]+')


class CatalogValidateRequest(BaseModel):
    """Validate candidate metric records against the platform catalog."""

    platform: str = 'taobao'
    domain: str
    items: list[dict[str, Any]] = Field(default_factory=list)
    strict_fields: bool = False


class CoveragePlanRequest(BaseModel):
    """Compute uncovered calendar date gaps per domain for a store."""

    store_id: str
    platform: str | None = None
    start: str | None = None
    end: str | None = None
    days: int = Field(default=30, ge=1, le=366)
    domains: list[str] | None = None


class CoverageImportRequest(BaseModel):
    """Validate and import collected or manual metric records into ledger."""

    store_id: str
    platform: str | None = None
    domain: str
    items: list[dict[str, Any]] = Field(default_factory=list)
    coverage_start: str | None = None
    coverage_end: str | None = None
    period: str = 'd'
    by: str = 'taobao-collect'
    note: str = ''
    strict_fields: bool = False
    require_metric_id: bool = False


def _norm_plat(platform: str | None, default: str = 'taobao') -> str:
    plat = str(platform or default).strip().lower()
    if plat not in catalog.CATALOG_PLATFORMS:
        opts = ' / '.join(catalog.CATALOG_PLATFORMS)
        raise HTTPException(
            status_code=400, detail=f'不支持的目录平台 {plat!r}（可选：{opts}）'
        )
    return plat


async def authorize_recipe_stores(
    db: AsyncSession, *, platform: str, store_id: str | None
) -> list[Store]:
    """Return stores explicitly authorized for *platform*."""
    plat = str(platform or '').strip().lower()
    if store_id:
        row = await db.get(Store, store_id)
        if row is None:
            raise HTTPException(status_code=404, detail='指定店铺不存在')
        plats = store_platforms(row)
        if plat not in plats:
            auth_label = ', '.join(plats) if plats else '无'
            raise HTTPException(
                status_code=403,
                detail=(
                    f'店铺 {row.name} 未授权 {plat} 平台'
                    f'（当前已授权：{auth_label}），已拒绝跨平台或越权采集'
                ),
            )
        return [row]

    all_stores = list((await db.execute(select(Store))).scalars())
    return [st for st in all_stores if plat in store_platforms(st)]


def classify_recipe_access(result: Any) -> dict[str, Any]:
    """Classify recipe run outcome for login/challenge/permission handoff."""
    code = str(getattr(result, 'code', '') or '').strip()
    ok = bool(getattr(result, 'ok', False))
    error = str(getattr(result, 'error', '') or '')
    final_url = str(getattr(result, 'final_url', '') or '')
    outputs = getattr(result, 'outputs', None)
    text_parts = [error, final_url]
    if isinstance(outputs, Mapping):
        for key in (
            'login_guard_entry_url',
            'overviewResponse',
            'sycm_top_response',
        ):
            val = outputs.get(key)
            if isinstance(val, str):
                text_parts.append(val[:1000])
    hay = ' '.join(text_parts).lower()

    if code == RPA_CODES['LOGIN_REQUIRED'] or any(
        pat in hay for pat in _PDD_LOGIN_PATTERNS
    ):
        return {
            'human_required': True,
            'access_status': 'login_required',
            'human_action_hint': (
                '登录态失效或未登录，请由人工在已绑定浏览器中完成登录并确认页面正常后重试。'
            ),
        }
    if code == RPA_CODES['PROTECTED_DATA_UNSUPPORTED']:
        return {
            'human_required': True,
            'access_status': 'protected_data',
            'human_action_hint': (
                '页面包含受保护字形，当前采集器不解码或绕过；'
                '请使用有权访问的正常页面、官方导出或正式接口。'
            ),
        }
    if code == RPA_CODES['PDD_FONT_DECRYPT_FAILED']:
        return {
            'human_required': True,
            'access_status': 'protected_data',
            'human_action_hint': (
                '报表含受保护字形，已保留原始输出并停止。'
                '请从授权商家页面获取官方报表后导入台账。'
            ),
        }
    if code == 'VERIFICATION_REQUIRED' or any(
        pat in hay for pat in _VERIFY_PATTERNS
    ):
        return {
            'human_required': True,
            'access_status': 'verification_required',
            'human_action_hint': (
                '检测到滑块/验证码/风控拦截，已停止执行并交人工接管处理，绝不自动绕过。'
            ),
        }
    if code == RPA_CODES['RESTRICTED_ACCESS'] or any(
        pat in hay for pat in _PERMISSION_PATTERNS
    ):
        return {
            'human_required': True,
            'access_status': 'permission_denied',
            'human_action_hint': (
                '当前店铺账号缺少该报表或菜单权限，请人工核对店铺授权后重试。'
            ),
        }
    if ok:
        return {
            'human_required': False,
            'access_status': 'ok',
            'human_action_hint': '',
        }
    return {
        'human_required': False,
        'access_status': 'error',
        'human_action_hint': '',
    }


async def _require_authorized_ledger_store(
    db: AsyncSession, *, store_id: str, platform: str | None
) -> tuple[Store, str]:
    store = await db.get(Store, store_id)
    if store is None:
        raise HTTPException(status_code=404, detail='指定店铺不存在')
    try:
        ledger.validate_store_id(store.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    plats = store_platforms(store)
    if platform is not None and str(platform).strip():
        plat = _norm_plat(platform)
        if plat not in plats:
            auth_label = ', '.join(plats) if plats else '无'
            raise HTTPException(
                status_code=403,
                detail=(
                    f'店铺 {store.name} 未授权 {plat} 平台'
                    f'（当前已授权：{auth_label}）'
                ),
            )
        return store, plat

    for cand in catalog.CATALOG_PLATFORMS:
        if cand in plats:
            return store, cand
    raise HTTPException(
        status_code=403,
        detail=(
            f'店铺 {store.name} 未授权淘宝、天猫或拼多多平台，无法访问采集台账'
        ),
    )


def _open_ledger(store: Store, platform: str) -> ledger.CoverageLedger:
    return ledger.open_store_ledger(store.id, platform=platform)


def _catalog_payload(
    *,
    plat: str,
    domain: str | None,
    src: str | None,
    status: str | None,
    q: str | None,
    include_unassigned: bool,
    include_extra_domains: bool,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    if domain and not include_extra_domains:
        try:
            catalog.validate_collection_domain(plat, domain)
        except RpaError as exc:
            raise HTTPException(
                status_code=400, detail=f'[{exc.code}] {exc}'
            ) from exc

    info = catalog.catalog_info()
    domains = catalog.catalog_domains(plat, include_extra=include_extra_domains)
    sources = catalog.catalog_sources(plat, domain=domain)
    if include_extra_domains or domain:
        metrics_page = catalog.catalog_metrics(
            plat,
            domain=domain,
            src=src,
            status=status,
            q=q,
            include_unassigned=include_unassigned,
            limit=limit,
            offset=offset,
        )
    else:
        full = catalog.catalog_metrics(
            plat,
            src=src,
            status=status,
            q=q,
            include_unassigned=include_unassigned,
        )
        filtered = [
            m
            for m in full['metrics']
            if m.get('domain') is None
            or m.get('domain') in catalog.COLLECTION_DOMAINS
        ]
        page_rows = filtered[offset : offset + limit]
        metrics_page = {
            'platform': plat,
            'total': len(filtered),
            'returned': len(page_rows),
            'offset': offset,
            'limit': limit,
            'truncated': (offset + len(page_rows)) < len(filtered),
            'metrics': page_rows,
        }
    return {
        'platform': plat,
        'info': info,
        'domains': domains,
        'sources': sources,
        **metrics_page,
    }


@catalog_subrouter.get('/catalog')
async def get_collect_catalog(
    platform: str = Query('taobao'),
    domain: str | None = Query(None),
    src: str | None = Query(None),
    status: str | None = Query(None),
    q: str | None = Query(None),
    include_unassigned: bool = Query(False),
    include_extra_domains: bool = Query(False),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Browse catalog domains, sources, and metric definitions."""
    plat = _norm_plat(platform)
    return await asyncio.to_thread(
        _catalog_payload,
        plat=plat,
        domain=domain,
        src=src,
        status=status,
        q=q,
        include_unassigned=include_unassigned,
        include_extra_domains=include_extra_domains,
        limit=limit,
        offset=offset,
    )


@catalog_subrouter.get('/catalog/export')
async def export_collect_catalog(
    platform: str | None = Query(None),
    domain: str | None = Query(None),
    src: str | None = Query(None),
    status: str | None = Query(None),
    q: str | None = Query(None),
    include_unassigned: bool = Query(False),
    include_extra_domains: bool = Query(False),
    format: Literal['csv', 'json'] = Query('csv'),
    encoding: Literal['utf-8-sig', 'gb18030'] = Query('utf-8-sig'),
    _user: User = Depends(get_current_user),
) -> Response:
    """Export filtered catalog metrics & calibration statuses as CSV or JSON."""
    plat = _norm_plat(platform) if platform else None
    if domain:
        try:
            catalog.validate_collection_domain(plat or 'taobao', domain)
        except RpaError as exc:
            raise HTTPException(
                status_code=400, detail=f'[{exc.code}] {exc}'
            ) from exc

    slug = plat or 'all'
    if format == 'json':
        blob = await asyncio.to_thread(
            catalog.export_catalog_json_bytes,
            platform=plat,
            domain=domain,
            src=src,
            status=status,
            q=q,
            include_unassigned=include_unassigned,
            include_extra_domains=include_extra_domains,
        )
        return Response(
            content=blob,
            media_type='application/json; charset=utf-8',
            headers={
                'Content-Disposition': (
                    f'attachment; filename="collect-catalog-{slug}.json"'
                )
            },
        )
    blob = await asyncio.to_thread(
        catalog.export_catalog_csv_bytes,
        platform=plat,
        domain=domain,
        src=src,
        status=status,
        q=q,
        include_unassigned=include_unassigned,
        include_extra_domains=include_extra_domains,
        encoding=encoding,
    )
    return Response(
        content=blob,
        media_type=f'text/csv; charset={encoding}',
        headers={
            'Content-Disposition': (
                f'attachment; filename="collect-catalog-{slug}.csv"'
            )
        },
    )


@catalog_subrouter.post('/catalog/validate')
async def validate_collect_catalog(
    body: CatalogValidateRequest = Body(...),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Validate candidate metric records against the platform/domain contract."""
    plat = _norm_plat(body.platform)
    try:
        return await asyncio.to_thread(
            catalog.validate_metric_records,
            plat,
            body.domain,
            body.items,
            strict_fields=body.strict_fields,
        )
    except RpaError as exc:
        raise HTTPException(
            status_code=400, detail=f'[{exc.code}] {exc}'
        ) from exc


@catalog_subrouter.get('/coverage')
async def get_store_coverage(
    store_id: str = Query(..., min_length=1),
    platform: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return store coverage ranges, record counts, and recent import batches."""
    store, plat = await _require_authorized_ledger_store(
        db, store_id=store_id, platform=platform
    )
    store_ledger = _open_ledger(store, plat)
    summary = await asyncio.to_thread(store_ledger.summary, platform=plat)
    return {**summary, 'store_name': store.name}


@catalog_subrouter.post('/coverage/plan')
async def plan_store_coverage(
    body: CoveragePlanRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Compute uncovered date gaps per domain for an authorized store."""
    store, plat = await _require_authorized_ledger_store(
        db, store_id=body.store_id, platform=body.platform
    )
    if body.start and body.end:
        start, end = body.start, body.end
    elif body.start or body.end:
        raise HTTPException(status_code=400, detail='start 与 end 必须同时提供')
    else:
        today = datetime.now(timezone(timedelta(hours=8))).date()
        end = (today - timedelta(days=1)).isoformat()
        start = (today - timedelta(days=body.days)).isoformat()

    store_ledger = _open_ledger(store, plat)
    try:
        plan = await asyncio.to_thread(
            store_ledger.plan_collection,
            start,
            end,
            domains=body.domains,
            platform=plat,
        )
    except (RpaError, ValueError) as exc:
        code = exc.code if isinstance(exc, RpaError) else 'INVALID_REQUEST'
        raise HTTPException(status_code=400, detail=f'[{code}] {exc}') from exc
    return {**plan, 'store_name': store.name}


@catalog_subrouter.post('/coverage/import')
async def import_store_coverage(
    body: CoverageImportRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Validate against catalog contract and import records into store ledger."""
    store, plat = await _require_authorized_ledger_store(
        db, store_id=body.store_id, platform=body.platform
    )
    store_ledger = _open_ledger(store, plat)
    try:
        res = await asyncio.to_thread(
            store_ledger.import_records,
            body.domain,
            body.items,
            platform=plat,
            coverage_start=body.coverage_start,
            coverage_end=body.coverage_end,
            period=body.period,
            by=body.by,
            note=body.note,
            strict_fields=body.strict_fields,
            require_metric_id=body.require_metric_id,
        )
    except (RpaError, ValueError) as exc:
        code = exc.code if isinstance(exc, RpaError) else 'INVALID_REQUEST'
        raise HTTPException(status_code=400, detail=f'[{code}] {exc}') from exc
    return {
        **res,
        'store_id': store.id,
        'store_name': store.name,
        'platform': plat,
    }


@catalog_subrouter.get('/coverage/records')
async def query_store_coverage_records(
    store_id: str = Query(..., min_length=1),
    platform: str | None = Query(None),
    domain: str | None = Query(None),
    metric: str | None = Query(None),
    metric_id: str | None = Query(None),
    start: str | None = Query(None),
    end: str | None = Query(None),
    limit: int = Query(200, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Query persisted store coverage ledger records."""
    store, plat = await _require_authorized_ledger_store(
        db, store_id=store_id, platform=platform
    )
    store_ledger = _open_ledger(store, plat)
    try:
        queried = await asyncio.to_thread(
            store_ledger.query_records,
            domain=domain,
            metric=metric,
            metric_id=metric_id,
            start=start,
            end=end,
            limit=limit,
        )
    except (RpaError, ValueError) as exc:
        code = exc.code if isinstance(exc, RpaError) else 'INVALID_REQUEST'
        raise HTTPException(status_code=400, detail=f'[{code}] {exc}') from exc
    return {
        'store_id': store.id,
        'store_name': store.name,
        'platform': plat,
        **queried,
    }


@catalog_subrouter.get('/coverage/export')
async def export_store_coverage_records(
    store_id: str = Query(..., min_length=1),
    platform: str | None = Query(None),
    domain: str | None = Query(None),
    metric: str | None = Query(None),
    metric_id: str | None = Query(None),
    start: str | None = Query(None),
    end: str | None = Query(None),
    format: Literal['csv', 'json'] = Query('csv'),
    encoding: Literal['utf-8-sig', 'gb18030'] = Query('utf-8-sig'),
    layout: Literal['wide', 'long'] = Query('wide'),
    limit: int = Query(5000, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> Response:
    """Export persisted store coverage records to CSV or JSON."""
    store, plat = await _require_authorized_ledger_store(
        db, store_id=store_id, platform=platform
    )
    store_ledger = _open_ledger(store, plat)
    safe_slug = _SAFE_FILENAME_RE.sub('_', store.id).strip('_') or 'store'
    try:
        if format == 'json':
            blob, _rows = await asyncio.to_thread(
                store_ledger.export_json_bytes,
                domain=domain,
                metric=metric,
                metric_id=metric_id,
                start=start,
                end=end,
                limit=limit,
            )
            return Response(
                content=blob,
                media_type='application/json; charset=utf-8',
                headers={
                    'Content-Disposition': (
                        f'attachment; filename="coverage-{safe_slug}.json"'
                    )
                },
            )
        blob, _rows = await asyncio.to_thread(
            store_ledger.export_csv_bytes,
            encoding=encoding,
            layout=layout,
            domain=domain,
            metric=metric,
            metric_id=metric_id,
            start=start,
            end=end,
            limit=limit,
        )
    except (RpaError, ValueError) as exc:
        code = exc.code if isinstance(exc, RpaError) else 'INVALID_REQUEST'
        raise HTTPException(status_code=400, detail=f'[{code}] {exc}') from exc

    return Response(
        content=blob,
        media_type=f'text/csv; charset={encoding}',
        headers={
            'Content-Disposition': (
                f'attachment; filename="coverage-{safe_slug}.csv"'
            )
        },
    )
