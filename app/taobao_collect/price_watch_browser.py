from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from typing import Any

from app.taobao_collect.price_watch_evidence import capture_evidence
from app.taobao_collect.price_watch_store import canonical_product_url
from app.taobao_collect.rpa import run_dsl

_HUMAN_SESSIONS: dict[str, Any] = {}
_PRICE_SELECTORS = [
    '[itemprop="price"]',
    '[data-price]',
    '[class*="Price--priceText"]',
    '[class*="Price--price"]',
]


def price_expression(selector: str) -> str:
    selectors = [selector] if selector else _PRICE_SELECTORS
    return r"""(() => {
      const text = document.body?.innerText || '';
      const href = location.href;
      const visible = el => el.getClientRects().length > 0 &&
        getComputedStyle(el).visibility !== 'hidden' &&
        getComputedStyle(el).display !== 'none';
      const challenged = /punish|_____tmd_____|captcha|\/login/i.test(href) ||
        /请拖动.*滑块|滑块.*验证|验证码|安全验证|访问.*频繁/.test(text) ||
        [...document.querySelectorAll(
          '#nc_1_wrapper, #baxia-dialog-content, iframe[src*="captcha"]'
        )].some(visible);
      const login = /login\.taobao|login\.tmall/.test(href) ||
        /请登录后|登录后查看|扫码登录|密码登录/.test(text);
      if (login) return {
        status: 'human_required', reason: 'login_required',
        message: '该页面要求登录，未采集价格；请使用无需登录的公开页面',
      };
      if (challenged) return {
        status: 'human_required', message: '页面验证，请人工处理滑块',
      };
      if (!['item.taobao.com', 'detail.tmall.com'].includes(location.hostname))
        return {status:'error', message:'商品页面发生跳转，请人工核对'};
      const candidates = [];
      for (const selector of SELECTORS) {
        for (const el of document.querySelectorAll(selector)) {
          if (!visible(el)) continue;
          const price = String(el.getAttribute('content') ||
            el.getAttribute('data-price') || el.innerText || '').trim();
          if (/^[¥￥]?\s*\d[\d,]*(?:\.\d{1,4})?\s*元?$/.test(price)) {
            const normalized = price.replace(/[¥￥,元\s]/g, '');
            candidates.push({price: normalized, selector});
          }
        }
      }
      const amounts = [...new Set(candidates.map(c => c.price))];
      if (amounts.length !== 1) return {
        status:'error', message:'未找到唯一公开价格，请填写价格 CSS 选择器',
      };
      return {status:'ok', price_text: amounts[0],
        basis:'public:' + candidates[0].selector};
    })()""".replace('SELECTORS', json.dumps(selectors, ensure_ascii=False))


def public_price_recipe(watch, *, navigate=True):
    url = canonical_product_url(watch['url'])
    steps = []
    if navigate:
        steps.extend([
            {'action': 'goto', 'url': url},
            {'action': 'waitTimeout', 'ms': 1500},
        ])
    steps.append({
        'action': 'evaluate',
        'outputKey': 'public_price',
        'expression': 'return '
        + price_expression(watch['price_selector'])
        + ';',
    })
    return {
        'id': 'tb_public_price_watch',
        'verified': False,
        'platform': 'taobao',
        'template': {'steps': steps},
        'collection': {
            'artifacts': [
                {
                    'kind': 'raw_envelope',
                    'role': 'business',
                }
            ]
        },
    }


@dataclass
class _Lease:
    playwright: Any
    context: Any
    page: Any
    session: Any

    async def send(self, method, params):
        return await self.session.send(method, params)

    async def close(self):
        try:
            await self.context.close()
        finally:
            await self.playwright.stop()


async def _open_lease(watch):
    from app.browser.manager import browser_manager  # noqa: PLC0415
    from app.config import LOCALHOST, WEB_BROWSER_SLUG  # noqa: PLC0415
    from app.database import async_session  # noqa: PLC0415

    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
    except ImportError as exc:
        raise ValueError('未安装 Playwright，价格页面采集不可用') from exc
    async with async_session() as db:
        await browser_manager.start_web_session(db)
    port = browser_manager.get_cdp_port(WEB_BROWSER_SLUG)
    if port is None:
        raise ValueError('公开页面浏览器不可用')
    pw = await async_playwright().start()
    context = None
    try:
        browser = await pw.chromium.connect_over_cdp(
            f'http://{LOCALHOST}:{port}',
            timeout=15000,
        )
        context = await browser.new_context()
        page = await context.new_page()
        session = await context.new_cdp_session(page)
        return _Lease(pw, context, page, session)
    except BaseException:
        if context is not None:
            await context.close()
        await pw.stop()
        raise


async def _sleep_ms(ms):
    await asyncio.sleep(ms / 1000)


async def collect_public_price(watch, *, sleep=_sleep_ms):
    previous = _HUMAN_SESSIONS.pop(watch['id'], None)
    lease = previous or await _open_lease(watch)
    retain = False
    try:
        result = await run_dsl(
            public_price_recipe(watch, navigate=previous is None),
            send=lease.send,
            sleep=sleep,
            timeout_ms=45000,
        )
        if not result.ok:
            return {
                'status': 'error',
                'code': result.code,
                'step_id': result.step_id,
                'message': f'[{result.code}] {result.error}',
            }
        sample = result.outputs.get('public_price') or {}
        if sample.get('status') == 'ok':
            sample['screenshot_id'] = await capture_evidence(
                watch['id'], lease.send
            )
        retain = (
            sample.get('status') == 'human_required'
            and sample.get('reason') != 'login_required'
        )
        if retain:
            _HUMAN_SESSIONS[watch['id']] = lease
        return sample
    finally:
        if not retain:
            await lease.close()


async def show_human_page(watch_id: str) -> bool:
    lease = _HUMAN_SESSIONS.get(watch_id)
    if lease is None:
        return False
    await lease.page.bring_to_front()
    return True
