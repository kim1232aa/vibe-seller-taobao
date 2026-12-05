"""Subrouter for domestic store operating benchmark (mounted on competitor_router)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.competitor.benchmark import (
    BENCHMARK_PLATFORMS,
    BenchmarkValidationError,
    benchmark_catalog,
    normalize_platform,
)
from app.competitor.benchmark_csv import (
    MAX_CSV_BYTES,
    inspect_csv_payload,
    parse_csv_import,
    parse_rows_import,
)
from app.competitor.benchmark_export import (
    build_sample_csv,
    export_benchmark_csv_bytes,
)
from app.competitor.benchmark_store import BenchmarkStore
from app.config import AI_BOT_ROLE
from app.database import get_db
from app.main_3_4.repository_helpers import store_platforms
from app.models.store import Store
from app.models.user import User
from app.taobao_collect.catalog_routes import authorize_recipe_stores
from app.taobao_collect.ledger_records import (
    MAX_IMPORT_ITEMS,
    validate_store_id,
)

benchmark_subrouter = APIRouter()

_benchmark_store: BenchmarkStore | None = None


def get_benchmark_store() -> BenchmarkStore:
    """Process-wide benchmark storage facade."""
    global _benchmark_store
    if _benchmark_store is None:
        _benchmark_store = BenchmarkStore()
    return _benchmark_store


class BenchmarkInspectRequest(BaseModel):
    csv_text: str = Field('', max_length=MAX_CSV_BYTES)
    csv_base64: str = Field('', max_length=MAX_CSV_BYTES * 4 // 3 + 4)
    platform: str | None = None


class BenchmarkImportRequest(BaseModel):
    store_id: str
    platform: str | None = None
    layout: Literal['long', 'wide', 'rows'] = 'long'
    csv_text: str = Field('', max_length=MAX_CSV_BYTES)
    csv_base64: str = Field('', max_length=MAX_CSV_BYTES * 4 // 3 + 4)
    rows: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_IMPORT_ITEMS)
    column_mapping: dict[str, Any] = Field(default_factory=dict)
    default_own_source: str = 'merchant_export'
    default_peer_source: str = 'custom_comparable'
    default_unit: str = ''
    caliber_note: str = ''
    on_duplicate: Literal['skip', 'overwrite'] = 'skip'
    source_name: str = ''


async def _require_authorized_benchmark_store(
    db: AsyncSession, *, store_id: str, platform: str | None
) -> tuple[Store, str]:
    store = await db.get(Store, store_id)
    if store is None:
        raise HTTPException(status_code=404, detail='指定店铺不存在')
    try:
        validate_store_id(store.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if platform is not None and platform.strip():
        try:
            plat = normalize_platform(platform)
        except BenchmarkValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        authorized = await authorize_recipe_stores(
            db, platform=plat, store_id=store.id
        )
        return authorized[0], plat
    domestic = [p for p in store_platforms(store) if p in BENCHMARK_PLATFORMS]
    if len(domestic) > 1:
        raise HTTPException(400, '此店铺关联多个国内平台，请明确选择平台。')
    if domestic:
        return store, domestic[0]
    raise HTTPException(
        status_code=403,
        detail=f'店铺 {store.name} 未授权国内经营对标平台（淘宝/天猫/拼多多）',
    )


@benchmark_subrouter.get('/benchmark/catalog')
async def get_benchmark_catalog(
    platform: str | None = Query(None),
    store_id: str | None = Query(None),
    group: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return honest 78-item catalog (TB/TM) or 0-item custom notice (PDD)."""
    if store_id:
        _, plat = await _require_authorized_benchmark_store(
            db, store_id=store_id, platform=platform
        )
    else:
        try:
            plat = normalize_platform(platform)
        except BenchmarkValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await asyncio.to_thread(
        benchmark_catalog, plat, group=group, q=q, limit=limit, offset=offset
    )


@benchmark_subrouter.get('/benchmark/sample-csv')
async def get_benchmark_sample_csv(
    platform: str = Query('taobao'),
    layout: Literal['long', 'wide'] = Query('long'),
    encoding: Literal['utf-8-sig', 'gb18030'] = Query('utf-8-sig'),
    _user: User = Depends(get_current_user),
) -> Response:
    """Download an honest sample CSV matching the selected platform & layout."""
    try:
        blob = await asyncio.to_thread(
            build_sample_csv, platform, layout=layout, encoding=encoding
        )
    except BenchmarkValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=blob,
        media_type=f'text/csv; charset={encoding}',
        headers={
            'Content-Disposition': (
                f'attachment; filename="benchmark-sample-{platform}-{layout}.csv"'
            )
        },
    )


@benchmark_subrouter.post('/benchmark/inspect-csv')
async def inspect_benchmark_csv(
    body: BenchmarkInspectRequest = Body(...),
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Inspect CSV headers, encoding, delimiter, and suggest column mapping."""
    try:
        return await asyncio.to_thread(
            inspect_csv_payload,
            csv_text=body.csv_text,
            csv_base64=body.csv_base64,
            platform=body.platform,
        )
    except BenchmarkValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@benchmark_subrouter.post('/benchmark/import')
async def import_benchmark_data(
    body: BenchmarkImportRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    bstore: BenchmarkStore = Depends(get_benchmark_store),
) -> dict[str, Any]:
    """Parse and persist merchant-provided own vs peer benchmark data."""
    if user.role == AI_BOT_ROLE:
        raise HTTPException(403, '请由店铺操作员导入授权经营对标数据。')
    store, plat = await _require_authorized_benchmark_store(
        db, store_id=body.store_id, platform=body.platform
    )
    try:
        if body.layout == 'rows':
            if not body.rows:
                raise ValueError('请提供至少一条对标记录。')
            parsed = await asyncio.to_thread(
                parse_rows_import,
                platform=plat,
                rows=body.rows,
                default_own_source=body.default_own_source,
                default_peer_source=body.default_peer_source,
                default_unit=body.default_unit,
                caliber_note=body.caliber_note,
            )
        else:
            parsed = await asyncio.to_thread(
                parse_csv_import,
                platform=plat,
                layout=body.layout,
                column_mapping=body.column_mapping,
                csv_text=body.csv_text,
                csv_base64=body.csv_base64,
                default_own_source=body.default_own_source,
                default_peer_source=body.default_peer_source,
                default_unit=body.default_unit,
                caliber_note=body.caliber_note,
            )
        res = await asyncio.to_thread(
            bstore.import_parsed,
            store_id=store.id,
            platform=plat,
            parsed=parsed,
            on_duplicate=body.on_duplicate,
            imported_by=user.id,
            source_name=body.source_name,
        )
    except (BenchmarkValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**res, 'store_name': store.name}


@benchmark_subrouter.get('/benchmark/records')
async def query_benchmark_records(
    store_id: str = Query(..., min_length=1),
    platform: str | None = Query(None),
    biz_date: str | None = Query(None),
    start: str | None = Query(None),
    end: str | None = Query(None),
    peer_source: str | None = Query(None),
    status: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(200, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    bstore: BenchmarkStore = Depends(get_benchmark_store),
) -> dict[str, Any]:
    """Query read-only benchmark comparison rows and summary."""
    store, plat = await _require_authorized_benchmark_store(
        db, store_id=store_id, platform=platform
    )
    try:
        data = await asyncio.to_thread(
            bstore.query,
            store_id=store.id,
            platform=plat,
            biz_date=biz_date,
            start=start,
            end=end,
            peer_source=peer_source,
            status=status,
            q=q,
            limit=limit,
        )
    except (BenchmarkValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**data, 'store_name': store.name}


@benchmark_subrouter.get('/benchmark/export')
async def export_benchmark_records(
    store_id: str = Query(..., min_length=1),
    platform: str | None = Query(None),
    start: str | None = Query(None),
    end: str | None = Query(None),
    peer_source: str | None = Query(None),
    status: str | None = Query(None),
    q: str | None = Query(None),
    encoding: Literal['utf-8-sig', 'gb18030'] = Query('utf-8-sig'),
    db: AsyncSession = Depends(get_db),
    _user: User = Depends(get_current_user),
    bstore: BenchmarkStore = Depends(get_benchmark_store),
) -> Response:
    """Export stored benchmark comparisons as formula-safe CSV."""
    store, plat = await _require_authorized_benchmark_store(
        db, store_id=store_id, platform=platform
    )
    try:
        data = await asyncio.to_thread(
            bstore.query,
            store_id=store.id,
            platform=plat,
            start=start,
            end=end,
            peer_source=peer_source,
            status=status,
            q=q,
            limit=5000,
        )
        blob = await asyncio.to_thread(
            export_benchmark_csv_bytes,
            data['records'],
            encoding=encoding,
        )
    except (BenchmarkValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=blob,
        media_type=f'text/csv; charset={encoding}',
        headers={
            'Content-Disposition': (
                f'attachment; filename="benchmark-{plat}-long.csv"'
            )
        },
    )
