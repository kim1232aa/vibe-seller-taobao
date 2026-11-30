import asyncio
from contextlib import asynccontextmanager

import pytest

pytestmark = pytest.mark.unit

SRC = '100000000001'
COPY_URL = f'https://item.upload.taobao.com/sell/v2/publish.htm?itemId={SRC}&copyItem=true'


class _Response:
    ok = True
    status = 200

    async def text(self):
        return '{"success": true, "data": {"itemId": "100000000002"}}'


class _Waiter:
    def __init__(self, page):
        self._page = page

    @property
    def value(self):
        async def _value():
            return _Response()
        return _value()


class _Request:
    method = 'POST'
    url = 'https://item.upload.taobao.com/sell/v2/submit.htm'


class _Button:
    def __init__(self, page, refuse_pointer):
        self._page = page
        self._refuse = refuse_pointer

    async def click(self, timeout=None, trial=False):
        if self._refuse:
            raise TimeoutError('intercepts pointer events')
        if not trial:
            self._page.events.append(('click', self._page.listening))
            self._page._maybe_dispatch_request()

    async def evaluate(self, script):
        self._page.events.append(('js-click', self._page.listening))
        self._page._maybe_dispatch_request()


class _Page:
    url = COPY_URL

    def __init__(
        self,
        refuse_pointer=False,
        wait_s=0.05,
        *,
        dispatches_request=True,
        never_answers=False,
        errors=(),
    ):
        self.events = []
        self.listening = False
        self._refuse = refuse_pointer
        self._wait_s = wait_s
        self._dispatches_request = dispatches_request
        self._never_answers = never_answers
        self._errors = list(errors)
        self._listeners = {}

    def on(self, event, cb):
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event, cb):
        if event in self._listeners and cb in self._listeners[event]:
            self._listeners[event].remove(cb)

    def _maybe_dispatch_request(self):
        if self._dispatches_request:
            for cb in list(self._listeners.get('request', ())):
                cb(_Request())

    async def evaluate(self, script, _scope=None):
        return list(self._errors)

    def get_by_role(self, role, name=None, exact=None):
        return _Button(self, self._refuse)

    @asynccontextmanager
    async def _expect(self):
        self.listening = True
        waiter = _Waiter(self)
        try:
            yield waiter
            # Playwright's expect_response waits on __aexit__ until the
            # matching response arrives; an un-clicked button never answers.
            if self._never_answers or not self._dispatches_request:
                await asyncio.sleep(0.01)
                raise TimeoutError('no submit response')
            for _ in range(int(self._wait_s / 0.01)):
                if any(kind in ('click', 'js-click') for kind, _ in self.events):
                    return
                await asyncio.sleep(0.01)
            raise TimeoutError('no submit response')
        finally:
            self.listening = False

    def expect_response(self, predicate, timeout=None):
        return self._expect()


def _snap():
    return {
        'title': 't', 'category_id': '1', 'price': '1', 'quantity': '1', 'sku_rows': [],
        'ship_from': 'a', 'ship_code': '1', 'weight_kg': '0.1', 'dispatch_time': 'd',
        'stock_rule': 's', 'freight_template': 'f', 'shelf': ['放入仓库'],
        'image_urls': ['https://img.alicdn.com/x.jpg'],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize('refuse_pointer', [False, True])
async def test_submit_click_happens_while_the_response_is_awaited(monkeypatch, refuse_pointer):
    from app.taobao_publish import warehouse as w

    async def snapshot(page):
        return _snap()

    monkeypatch.setattr(w, 'snapshot', snapshot)
    page = _Page(refuse_pointer=refuse_pointer)
    new_id, reason = await w.send_once(page, SRC, _snap())
    assert (new_id, reason) == ('100000000002', '')
    clicks = [e for e in page.events if e[0] in ('click', 'js-click')]
    assert len(clicks) == 1, page.events
    assert clicks[0][1] is True, 'click fired outside the response wait'


@pytest.mark.asyncio
async def test_a_changed_page_is_refused_before_any_click(monkeypatch):
    from app.taobao_publish import warehouse as w

    async def snapshot(page):
        return {**_snap(), 'shelf': ['立刻上架']}

    monkeypatch.setattr(w, 'snapshot', snapshot)
    page = _Page()
    with pytest.raises(w.NotSubmitted):
        await w.send_once(page, SRC, _snap())
    assert page.events == []


@pytest.mark.asyncio
async def test_client_validation_blocking_submit_request_raises_not_submitted(monkeypatch):
    from app.taobao_publish import warehouse as w

    async def snapshot(page):
        return _snap()

    monkeypatch.setattr(w, 'snapshot', snapshot)
    page = _Page(dispatches_request=False, errors=['必填项品牌不能为空'])
    with pytest.raises(w.NotSubmitted, match='必填项品牌不能为空'):
        await w.send_once(page, SRC, _snap())


@pytest.mark.asyncio
async def test_timeout_after_submit_request_was_sent_stays_timeout_error(monkeypatch):
    from app.taobao_publish import warehouse as w

    async def snapshot(page):
        return _snap()

    monkeypatch.setattr(w, 'snapshot', snapshot)
    page = _Page(dispatches_request=True, never_answers=True)
    with pytest.raises(TimeoutError):
        await w.send_once(page, SRC, _snap())
