from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
)
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app import request_log, request_log_repository as repository
from app.auth import is_auth_required, require_admin
from app.database import get_db
from app.interactive_only import presents_machine_credential
from app.models.request_log import RequestLog


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    with request_log.account_writer_scope():
        yield


router = APIRouter(
    prefix='/api/request-logs', tags=['request-logs'], lifespan=_lifespan,
)


async def _human_db(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AsyncSession:
    if presents_machine_credential(request.scope):
        raise HTTPException(status_code=403, detail='Browser sign-in required')
    await require_admin(request, db=db)
    if (
        not getattr(request.state, 'password_verified_session', False)
        or not await is_auth_required(db)
    ):
        raise HTTPException(status_code=403, detail='Browser sign-in required')
    response.headers['Cache-Control'] = 'no-store'
    return db


class RequestLogItem(BaseModel):
    id: str
    kind: str
    started_at: str
    time_zone: str
    duration_ms: int
    gateway: str
    model: str
    operation: str
    status: str
    http_status: int | None
    error_summary: str | None
    account_id: str | None = None
    account_email: str | None = None


class RequestLogDetail(RequestLogItem):
    request_summary: dict


class RequestLogPage(BaseModel):
    items: list[RequestLogItem]
    total: int
    page: int
    page_size: int


def _item(row: RequestLog) -> RequestLogItem:
    account = row.request_summary if row.kind == 'account' else {}
    return RequestLogItem(
        id=row.id, kind=row.kind,
        started_at=repository.format_call_time(row.started_at_ms),
        time_zone=repository.TIME_ZONE, duration_ms=row.duration_ms,
        gateway=row.gateway, model=row.model, operation=row.operation,
        status=row.status, http_status=row.http_status,
        error_summary=row.error_summary,
        account_id=account.get('account_id'),
        account_email=account.get('account_email'),
    )


@router.get('')
async def list_request_logs(
    db: Annotated[AsyncSession, Depends(_human_db)],
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    kind: Literal['call', 'account'] | None = None,
    status: Literal['success', 'failed'] | None = None,
    model: Annotated[str, Query(max_length=160)] = '',
    start_date: date | None = None,
    end_date: date | None = None,
) -> RequestLogPage:
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail='Invalid date range')
    rows, total = await repository.list_logs(
        db, page=page, page_size=page_size, status=status, model=model.strip(),
        start_date=start_date, end_date=end_date, kind=kind,
    )
    return RequestLogPage(
        items=[_item(row) for row in rows], total=total, page=page,
        page_size=page_size,
    )


@router.get('/{log_id}')
async def request_log_detail(
    log_id: str, db: Annotated[AsyncSession, Depends(_human_db)],
) -> RequestLogDetail:
    row = await repository.get_log(db, log_id)
    if row is None:
        raise HTTPException(status_code=404, detail='Request log not found')
    return RequestLogDetail(
        **_item(row).model_dump(), request_summary=row.request_summary
    )
