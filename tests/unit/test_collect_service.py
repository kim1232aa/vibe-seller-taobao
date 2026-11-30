"""Orchestration: list and detail share one pacing policy."""

import json

import pytest

from app.taobao_collect import collect_service, detail, mtop_client, tadget
from app.taobao_publish.upload_gate import UploadCooldown

pytestmark = pytest.mark.unit


class _Gate:
    def __init__(self, cooldown=0.0):
        self.calls = []
        self.cooldown = cooldown

    async def begin(self):
        self.calls.append('begin')
        if self.cooldown:
            raise UploadCooldown(self.cooldown)

    def record_success(self):
        self.calls.append('success')

    def record_challenge(self):
        self.calls.append('challenge')

    def record_failure(self):
        self.calls.append('failure')


class _Page:
    def __init__(self, text):
        self.text = text
        self.visited = []
        self.fail = None

    async def goto(self, url, wait_until=None):
        if self.fail:
            raise self.fail
        self.visited.append(url)

    async def inner_text(self, selector):
        return self.text

    async def content(self):
        return self.text


def _list_payload(names):
    return json.dumps({
        'success': True,
        'module': {'file_module': [{'name': n} for n in names]},
    })


def _detail_text(item_id='7', title='sample'):
    envelope = {
        'api': detail.DETAIL_API,
        'ret': ['SUCCESS::调用成功'],
        'v': '1.0',
        'data': {
            'itemId': item_id,
            'title': title,
            'images': ['//img.alicdn.com/a.jpg'],
            'Images3to4': ['//img.alicdn.com/b.jpg'],
            'orign_price': '19.90',
        },
    }
    return json.dumps({'apiStack': json.dumps(envelope)})


@pytest.mark.asyncio
async def test_list_items_returns_file_module_rows():
    page = _Page(_list_payload(['a.jpg', 'b.jpg']))
    gate = _Gate()
    service = collect_service.CollectService(gate=gate)

    items = await service.list_items(page, tb_token='tok')

    assert [row['name'] for row in items] == ['a.jpg', 'b.jpg']
    assert gate.calls == ['begin', 'success']
    assert page.visited and 'cmd=json_batch_query' in page.visited[0]


@pytest.mark.asyncio
async def test_list_items_without_module_returns_empty():
    page = _Page(json.dumps({'success': True}))
    service = collect_service.CollectService(gate=_Gate())

    assert await service.list_items(page, tb_token='tok') == ()


@pytest.mark.asyncio
async def test_detail_from_page_normalises_the_embedded_stack():
    page = _Page(_detail_text())
    gate = _Gate()
    service = collect_service.CollectService(gate=gate)

    result = await service.detail_from_page(page, '7')

    assert result['item_id'] == '7'
    assert result['images_3_4'] == ['https://img.alicdn.com/b.jpg']
    assert result['origin_price'] == '19.90'
    assert gate.calls == ['begin', 'success']


@pytest.mark.asyncio
async def test_detail_without_api_stack_fails_and_records_a_failure():
    page = _Page('<html><body>no stack</body></html>')
    gate = _Gate()
    service = collect_service.CollectService(gate=gate)

    with pytest.raises(detail.DetailError):
        await service.detail_from_page(page, '7')

    assert gate.calls == ['begin', 'failure']


@pytest.mark.asyncio
async def test_detail_falls_back_to_mtop_when_the_page_has_no_stack(
    monkeypatch,
):
    page = _Page('<html></html>')
    calls = []

    async def fake_call(api, version, data, cookies, *, client=None):
        calls.append((api, data))
        return mtop_client.MtopResult(
            ok=True,
            kind=mtop_client.OK,
            data={'itemId': data['id'], 'title': 'from mtop'},
            ret=('SUCCESS::调用成功',),
            error=None,
        )

    monkeypatch.setattr(collect_service.mtop_client, 'call', fake_call)
    service = collect_service.CollectService(gate=_Gate())

    outcome = await service.detail(
        page, '42', cookies={'_m_h5_tk': 'tok_1', 'cookie2': 'c'}
    )

    assert outcome.ok is True
    assert outcome.detail['title'] == 'from mtop'
    assert calls == [(detail.DETAIL_API, {'id': '42'})]


@pytest.mark.asyncio
async def test_cooldown_blocks_before_the_page_is_touched():
    page = _Page(_list_payload(['a.jpg']))
    service = collect_service.CollectService(gate=_Gate(cooldown=900))

    with pytest.raises(UploadCooldown):
        await service.list_items(page, tb_token='tok')

    assert page.visited == []


@pytest.mark.asyncio
async def test_mtop_challenge_marks_a_challenge_not_a_plain_failure(
    monkeypatch,
):
    async def fake_call(api, version, data, cookies, *, client=None):
        return mtop_client.MtopResult(
            ok=False,
            kind=mtop_client.HUMAN_REQUIRED,
            data=None,
            ret=(),
            error='punish',
        )

    monkeypatch.setattr(collect_service.mtop_client, 'call', fake_call)
    gate = _Gate()
    service = collect_service.CollectService(gate=gate)

    with pytest.raises(detail.DetailError):
        await service.detail_via_mtop('42', {'_m_h5_tk': 'tok_1'})

    assert gate.calls == ['begin', 'challenge']


@pytest.mark.asyncio
async def test_fetch_failure_records_gate_failure_and_taobao_navigates_on_url_mismatch():
    class FailingPage(_Page):
        async def goto(self, url, wait_until=None):
            raise RuntimeError('network down')

    gate = _Gate()
    service = collect_service.CollectService(gate=gate)
    with pytest.raises(tadget.TadgetError):
        await service.list_items(FailingPage(''), tb_token='tok')
    assert gate.calls == ['begin', 'failure']

    class MismatchTaobaoPage:
        def __init__(self):
            self.url = 'https://item.taobao.com/item.htm?id=111111'
            self.visited = []

        async def goto(self, url, wait_until=None):
            self.visited.append(url)
            self.url = url

        async def inner_text(self, _selector):
            return ''

        async def content(self):
            if '222222' in self.url:
                return _detail_text(item_id='222222', title='新商品')
            return _detail_text(item_id='111111', title='旧商品')

    p = MismatchTaobaoPage()
    outcome = await service.detail(p, '222222')
    assert outcome.ok is True
    assert p.visited
    assert 'id=222222' in p.visited[0]
    assert outcome.detail['item_id'] == '222222'


@pytest.mark.asyncio
async def test_nav_failure_never_reads_stale_ice_even_with_cookies(
    monkeypatch,
):
    class StaleTabNavFailPage:
        url = 'https://item.taobao.com/item.htm?id=111111'

        async def goto(self, _url, wait_until=None):
            raise RuntimeError('nav timeout')

        async def evaluate(self, _expr):
            raise AssertionError(
                'stale page evaluate must not run after nav fail'
            )

        async def content(self):
            raise AssertionError(
                'stale page content must not run after nav fail'
            )

    async def fake_mtop(api, version, data, cookies, *, client=None):
        return mtop_client.MtopResult(
            ok=True,
            kind=mtop_client.OK,
            data={'itemId': data['id'], 'title': 'MTOP新商品'},
            ret=('SUCCESS::ok',),
            error=None,
        )

    monkeypatch.setattr(collect_service.mtop_client, 'call', fake_mtop)
    service = collect_service.CollectService(gate=_Gate())
    outcome = await service.detail(
        StaleTabNavFailPage(),
        '222222',
        cookies={'_m_h5_tk': 'tok_1', 'cookie2': 'c'},
    )
    assert outcome.ok is True
    assert outcome.detail['item_id'] == '222222'
    assert outcome.detail['title'] == 'MTOP新商品'
