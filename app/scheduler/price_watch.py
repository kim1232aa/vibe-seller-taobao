from __future__ import annotations

import logging

from app.database import async_session
from app.models.chat_bot import ChatBot
from app.notifiers import base
from app.taobao_collect.price_watch import price_watch_repository, run_due
from app.taobao_collect.price_watch_browser import collect_public_price

logger = logging.getLogger(__name__)


async def notify_price_alert(watch: dict, alert: dict) -> bool:
    async with async_session() as db:
        bot = await db.get(ChatBot, watch['notify_bot_id'])
        if bot is None or bot.created_by != watch['owner_id']:
            return False
        message = (
            f'价格预警：{watch["label"] or watch["url"]}\n'
            f'{alert["old_price"]} → {alert["new_price"]} '
            f'({alert["change_percent"]}%)\n{watch["url"]}'
        )
        ok, _ = await base.send_message(
            bot.platform,
            bot.webhook_url,
            bot.secret,
            message,
            keyword=bot.keyword,
        )
        return ok


async def price_watch_tick() -> int:
    try:
        return await run_due(
            price_watch_repository(),
            collect=collect_public_price,
            notify=notify_price_alert,
        )
    except Exception:
        logger.warning('Price watch tick failed', exc_info=False)
        return 0


def register_price_watch(scheduler) -> None:
    scheduler.add_job(
        price_watch_tick,
        'interval',
        seconds=60,
        id='price_watch',
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
