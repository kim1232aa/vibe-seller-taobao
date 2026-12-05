from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.request_log import RequestLog

TIME_ZONE = 'Asia/Shanghai'
try:
    _SHANGHAI = ZoneInfo(TIME_ZONE)
except ZoneInfoNotFoundError:
    _SHANGHAI = timezone(timedelta(hours=8), TIME_ZONE)


def format_call_time(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, _SHANGHAI).isoformat(
        timespec='milliseconds'
    )


def _china_midnight_ms(day: date) -> int:
    return int(datetime.combine(day, time.min, _SHANGHAI).timestamp() * 1000)


async def add_call(db: AsyncSession, row: RequestLog) -> None:
    db.add(row)
    await db.commit()


async def list_logs(
    db: AsyncSession, *, page: int, page_size: int, status: str | None,
    model: str, start_date: date | None, end_date: date | None,
    kind: str | None = None,
) -> tuple[list[RequestLog], int]:
    filters = [RequestLog.kind.in_(['call', 'account'])]
    if kind:
        filters.append(RequestLog.kind == kind)
    if status:
        filters.append(RequestLog.status == status)
    if model:
        filters.append(RequestLog.model.icontains(model, autoescape=True))
    if start_date:
        filters.append(RequestLog.started_at_ms >= _china_midnight_ms(start_date))
    if end_date and end_date != date.max:
        next_day = end_date + timedelta(days=1)
        filters.append(RequestLog.started_at_ms < _china_midnight_ms(next_day))

    total = await db.scalar(select(func.count()).select_from(RequestLog).where(
        *filters
    ))
    rows = await db.scalars(
        select(RequestLog)
        .where(*filters)
        .order_by(RequestLog.started_at_ms.desc(), RequestLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(rows), total or 0


async def get_log(db: AsyncSession, log_id: str) -> RequestLog | None:
    return await db.scalar(select(RequestLog).where(
        RequestLog.id == log_id, RequestLog.kind.in_(['call', 'account']),
    ))
