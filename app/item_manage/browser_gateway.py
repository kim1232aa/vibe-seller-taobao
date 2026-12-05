"""Official-page actions and opt-in MTOP writes in the store browser."""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

from app.item_manage.batch_edit import (
    BatchRequestShape,
    batch_fast_edit,
    observe_batch_request,
)
from app.item_manage.browser_dom import (
    ACTION_LABELS,
    CHECKED_IDS_JS,
    PROBE_JS,
    TAB_LABELS,
)
from app.item_manage.errors import ItemManageError
from app.item_manage.schemas import BatchOptions, ItemSnapshot
from app.main_3_4.repository import store_platforms
from app.main_3_4.session_provider import resolve_session_for_store

LISTING_URL = 'https://myseller.taobao.com/home.htm/SellManage/on_sale'
_MESSAGES = {
    'human_required': '千牛出现验证码、滑块或风控，请在店铺浏览器人工处理。',
    'session_unavailable': '请先打开已绑定的店铺浏览器并登录千牛。',
    'ambiguous_items': '页面商品 ID 不唯一，已暂停以防误操作。',
    'list_unavailable': '无法核对商品页面，请在店铺浏览器打开官方商品列表。',
}


def fail(code: str, message: str = '') -> None:
    raise ItemManageError(
        code, message or _MESSAGES.get(code, '页面状态无法安全核对。')
    )


def trusted_frame(frame: Any) -> bool:
    url = urlsplit(str(frame.url))
    host = url.hostname or ''
    return url.scheme == 'https' and any(
        host == domain or host.endswith('.' + domain)
        for domain in ('taobao.com', 'tmall.com')
    )


_batch_shapes: OrderedDict[tuple[str, str, str], BatchRequestShape] = (
    OrderedDict()
)


class BrowserItemGateway:
    def __init__(
        self, page: Any, *, store_id: str = '', platform: str = 'taobao',
    ):
        self.page = page
        self._store_id = store_id
        self._platform = platform
        self._observed_shapes: dict[tuple[str, str], BatchRequestShape] = {}

    def _remember_batch_request(self, request: Any) -> None:
        if not request.url.startswith('https://h5api.m.taobao.com/h5/'):
            return
        observed = observe_batch_request(
            request.url, request.method, request.post_data,
        )
        if observed is None:
            return
        platform, operation, shape = observed
        self._observed_shapes[platform, operation] = shape
        if self._store_id:
            key = self._store_id, platform, operation
            _batch_shapes[key] = shape
            _batch_shapes.move_to_end(key)
            if len(_batch_shapes) > 256:
                _batch_shapes.popitem(last=False)

    async def apply_mtop(
        self, operation: str, items: Sequence[ItemSnapshot],
        options: BatchOptions,
    ) -> dict:
        shape = self._observed_shapes.get((self._platform, operation))
        if shape is None and self._store_id:
            shape = _batch_shapes.get((self._store_id, self._platform, operation))
        return await batch_fast_edit(
            self.page, self._platform, operation,
            [item.item_id for item in items],
            preferred_key=options.item_id_key,
            observed_shape=shape,
        )

    async def _state(self) -> tuple[Any, dict]:
        deadline = asyncio.get_running_loop().time() + 5
        while True:
            if not trusted_frame(self.page):
                fail('session_unavailable')
            states = []
            for frame in self.page.frames:
                if not trusted_frame(frame):
                    continue
                state = await frame.evaluate(PROBE_JS)
                if state.get('error'):
                    fail(state['error'])
                states.append((frame, state))
            scopes = {s['scope'] for _, s in states if s.get('scope')}
            candidates = [
                (f, s) for f, s in states if s.get('rows') or s.get('empty')
            ]
            if len(scopes) > 1 or len(candidates) > 1:
                fail('list_unavailable')
            if len(scopes) == 1 and len(candidates) == 1:
                frame, state = candidates[0]
                if not state.get('loading'):
                    scope = next(iter(scopes))
                    state['scope'] = scope
                    for row in state.get('rows', []):
                        row['scope'] = scope
                    return frame, state
            if asyncio.get_running_loop().time() >= deadline:
                fail(
                    'list_unavailable', '商品列表尚未明确加载，请稍后重新读取。'
                )
            await asyncio.sleep(0.1)

    async def _control(
        self,
        root: Any,
        labels: Sequence[str],
        *,
        roles: Sequence[str] = ('button', 'link', 'tab'),
    ) -> Any:
        found = []
        for label in labels:
            for role in roles:
                locator = root.get_by_role(role, name=label, exact=True)
                for i in range(await locator.count()):
                    control = locator.nth(i)
                    if await control.is_visible():
                        found.append(control)
        if len(found) != 1:
            fail(
                'control_unavailable',
                '官方页面控件缺失或不唯一，请人工核对页面。',
            )
        return found[0]

    async def _scope(self, scope: str) -> None:
        data_frame, state = await self._state()
        if state['scope'] == scope:
            return
        signature = json.dumps(
            [
                [r['item_id'], r['title'], r['price'], r['stock']]
                for r in state['rows']
            ],
            separators=(',', ':'),
            ensure_ascii=False,
        )
        candidates = []
        for frame in self.page.frames:
            if not trusted_frame(frame):
                continue
            for label in TAB_LABELS[scope]:
                for role in ('tab', 'link', 'button'):
                    loc = frame.get_by_role(role, name=label, exact=True)
                    for i in range(await loc.count()):
                        if await loc.nth(i).is_visible():
                            candidates.append((frame, loc.nth(i)))
        if len(candidates) != 1:
            fail(
                'control_unavailable',
                '未找到唯一的官方列表入口，请手动打开对应页签。',
            )
        frame, control = candidates[0]
        await control.click(timeout=5000)
        try:
            await frame.wait_for_function(
                f'() => ({PROBE_JS})().scope === {json.dumps(scope)}',
                timeout=5000,
            )
            await data_frame.wait_for_function(
                f"""() => {{ const state=({PROBE_JS})();
                  const signature=JSON.stringify((state.rows || []).map(
                    r=>[r.item_id,r.title,r.price,r.stock]));
                  return state.error || (!state.loading &&
                    signature !== {json.dumps(signature)});
                }}""",
                timeout=5000,
            )
        except Exception:
            fail('list_unavailable')
        _, state = await self._state()
        if state['scope'] != scope:
            fail('list_unavailable')

    async def list_items(self, scope: str) -> list[ItemSnapshot]:
        await self._scope(scope)
        _, state = await self._state()
        return [ItemSnapshot.model_validate(r) for r in state['rows']]

    async def read_item(self, item_id: str, scope: str) -> ItemSnapshot | None:
        await self._scope(scope)
        frame, state = await self._state()
        current = next(
            (r for r in state['rows'] if r['item_id'] == item_id), None
        )
        if current:
            return ItemSnapshot.model_validate(current)
        field = frame.get_by_placeholder(
            re.compile('^(?:请输入)?(?:商品|宝贝)ID$', re.I)
        )
        if await field.count() != 1:
            field = frame.get_by_role(
                'textbox', name=re.compile('^(?:商品|宝贝)ID$', re.I)
            )
        if await field.count() != 1:
            return None
        await field.fill(item_id, timeout=5000)
        search = await self._control(frame, ('搜索', '查询'), roles=('button',))
        await search.click(timeout=5000)
        try:
            await frame.wait_for_function(
                f"""() => {{ const state=({PROBE_JS})();
                  return state.error || (!state.loading &&
                    (state.empty || state.rows?.some(r=>r.item_id==={json.dumps(item_id)})));
                }}""",
                timeout=5000,
            )
        except Exception:
            fail(
                'list_unavailable',
                '按商品 ID 查询尚未得到明确结果，请人工核对。',
            )
        _, state = await self._state()
        found = next(
            (r for r in state['rows'] if r['item_id'] == item_id), None
        )
        return ItemSnapshot.model_validate(found) if found else None

    async def _submit_one(self, operation: str, before: ItemSnapshot) -> None:
        current = await self.read_item(before.item_id, before.scope)
        if current is None or current != before:
            fail('stale', '商品在页面操作前发生变化，请重新预览。')
        frame, _ = await self._state()
        row = frame.locator(f'[data-vs-item-id="{before.item_id}"]')
        if await row.count() != 1:
            fail('ambiguous_items')
        labels = ACTION_LABELS[operation]
        row_actions = []
        for label in labels:
            for role in ('button', 'link'):
                loc = row.get_by_role(role, name=label, exact=True)
                for i in range(await loc.count()):
                    if await loc.nth(i).is_visible():
                        row_actions.append(loc.nth(i))
        if row_actions:
            if len(row_actions) != 1:
                fail('control_unavailable')
            action = row_actions[0]
        else:
            for checkbox in await frame.locator(
                'input[type="checkbox"]:checked'
            ).all():
                await checkbox.uncheck(timeout=5000)
            checkbox = row.locator('input[type="checkbox"]')
            if await checkbox.count() != 1:
                fail('control_unavailable')
            await checkbox.check(timeout=5000)
            if await frame.evaluate(CHECKED_IDS_JS) != [before.item_id]:
                fail('ambiguous_items')
            selection = await frame.locator('body').inner_text()
            counts = re.findall(r'已选(?:择)?\s*(\d+)\s*(?:件|个)', selection)
            if any(int(c) != 1 for c in counts):
                fail('ambiguous_items')
            action = await self._control(
                frame, labels, roles=('button', 'link')
            )
        dialog_errors = []

        async def handle_dialog(dialog):
            message = dialog.message
            if any(label in message for label in labels) and not any(
                k in message for k in ('永久', '彻底', '全部')
            ):
                await dialog.accept()
            else:
                dialog_errors.append(True)
                await dialog.dismiss()

        self.page.on('dialog', handle_dialog)
        try:
            await action.click(timeout=5000)
            await self._state()
            dialogs = frame.locator(
                '[role="dialog"]:visible, .next-dialog:visible, .ant-modal:visible'
            )
            if await dialogs.count():
                if await dialogs.count() != 1:
                    fail('control_unavailable')
                dialog = dialogs.first
                text = await dialog.inner_text()
                if not any(label in text for label in labels) or any(
                    k in text for k in ('永久', '彻底', '全部商品')
                ):
                    fail(
                        'control_unavailable',
                        '出现未预览的确认内容，请人工处理。',
                    )
                confirm = await self._control(
                    dialog, ('确定', '确认'), roles=('button',)
                )
                await confirm.click(timeout=5000)
                await dialog.wait_for(state='hidden', timeout=5000)
            if dialog_errors:
                fail('control_unavailable', '页面出现未预览的确认，已取消。')
        finally:
            self.page.remove_listener('dialog', handle_dialog)

    async def apply(
        self, operation: str, items: Sequence[ItemSnapshot]
    ) -> None:
        observe = self._remember_batch_request
        self.page.on('request', observe)
        try:
            for before in items:
                await self._submit_one(operation, before)
        finally:
            self.page.remove_listener('request', observe)

    async def export_excel(self) -> tuple[str, bytes]:
        frame, _ = await self._state()
        menu = await self._control(frame, ('更多批量操作',), roles=('button',))
        await menu.click(timeout=5000)
        export = await self._control(
            frame, ('excel商品批量导出',), roles=('button', 'link', 'menuitem')
        )
        temp = await asyncio.to_thread(
            TemporaryDirectory, prefix='item-manage-export-'
        )
        try:
            async with self.page.expect_download(timeout=15000) as pending:
                await export.click(timeout=5000)
            download = await pending.value
            path = Path(temp.name) / 'export.xlsx'
            await download.save_as(path)
            data = await asyncio.to_thread(path.read_bytes)
            return 'qianniu-export.xlsx', data
        finally:
            await asyncio.to_thread(temp.cleanup)


@asynccontextmanager
async def open_gateway(store: Any) -> AsyncGenerator[BrowserItemGateway, None]:
    opened, close = await resolve_session_for_store(
        store,
        route_url=LISTING_URL,
        verified_route='item_manage_official_page',
    )
    if opened is None:
        fail('session_unavailable')
    try:
        if opened.session.external:
            from app.browser.external_cdp import (  # noqa: PLC0415
                assert_external_action_allowed,
            )

            assert_external_action_allowed(opened.session, 'open_tab')
        platforms = store_platforms(store)
        platform = (
            'tmall' if 'tmall' in platforms and 'taobao' not in platforms
            else 'taobao'
        )
        yield BrowserItemGateway(
            opened.driver.page, store_id=store.id, platform=platform,
        )
    finally:
        if close is not None:
            await close()
