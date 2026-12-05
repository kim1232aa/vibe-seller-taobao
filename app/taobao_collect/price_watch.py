from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from app.taobao_collect.price_watch_store import (
    PriceWatchRepository as PriceWatchRepository,
    canonical_product_url as canonical_product_url,
    parse_price as parse_price,
)
from app.workspace.manager import VIBE_SELLER_DIR

_LOCKS: dict[str, asyncio.Lock] = {}


def price_watch_repository() -> PriceWatchRepository:
    return PriceWatchRepository(
        VIBE_SELLER_DIR / 'price_watch' / 'ledger.sqlite3'
    )


async def check_watch(
    repository: PriceWatchRepository,
    watch_id: str,
    *,
    collect,
    notify=None,
    now: datetime | None = None,
    force: bool = True,
) -> dict:
    now = now or datetime.now(UTC)
    lock = _LOCKS.setdefault(watch_id, asyncio.Lock())
    if lock.locked():
        return await asyncio.to_thread(repository.get, None, watch_id)
    async with lock:
        watch = await asyncio.to_thread(
            repository.claim,
            watch_id,
            now,
            force=force,
        )
        if watch is None:
            return await asyncio.to_thread(repository.get, None, watch_id)
        try:
            sample = await asyncio.wait_for(collect(watch), timeout=90)
            if sample.get('status') == 'human_required':
                await asyncio.to_thread(
                    repository.failure,
                    watch,
                    'human_required',
                    str(sample.get('message') or '请在浏览器中完成人工验证'),
                    now,
                )
            elif sample.get('status') != 'ok':
                raise ValueError(
                    sample.get('message') or '无法读取唯一公开价格'
                )
            else:
                alert = await asyncio.to_thread(
                    repository.record,
                    watch,
                    sample,
                    now,
                )
                if alert and watch['notify_bot_id']:
                    ok = False
                    if notify is not None:
                        try:
                            ok = bool(
                                await asyncio.wait_for(
                                    notify(watch, alert),
                                    timeout=35,
                                )
                            )
                        except Exception:
                            pass
                    await asyncio.to_thread(
                        repository.notification_result,
                        watch['owner_id'],
                        alert['id'],
                        ok,
                    )
        except Exception as exc:
            message = (
                str(exc)
                if isinstance(exc, ValueError)
                else '采集失败，请检查公开页面浏览器后重试'
            )
            await asyncio.to_thread(
                repository.failure,
                watch,
                'error',
                message,
                now,
            )
        return await asyncio.to_thread(repository.get, None, watch_id)


async def run_due(repository, *, collect, notify=None, now=None) -> int:
    now = now or datetime.now(UTC)
    watches = await asyncio.to_thread(repository.list_watches)
    count = 0
    for watch in watches:
        if watch['paused'] or _LOCKS.get(watch['id'], asyncio.Lock()).locked():
            continue
        due = watch['next_due_at']
        if due and datetime.fromisoformat(due) > now:
            continue
        await check_watch(
            repository,
            watch['id'],
            collect=collect,
            notify=notify,
            now=now,
            force=False,
        )
        count += 1
    return count
