import json
from urllib.parse import parse_qs, parse_qsl, urlsplit

from playwright.async_api import async_playwright
import pytest

from app.main_3_4 import http_mtop
from app.taobao_publish import browser_submit, submit_endpoints as endpoints
from app.taobao_publish.browser_submit import (
    BrowserSubmitAdapter,
    PublishForm,
)
from app.taobao_publish.capture import ProbeKind, ProbeRegistry
from app.taobao_publish.descriptions import DescBackfillRequest
from app.taobao_publish.models import (
    MainImageConfig,
    PictureType,
    PublishDraft,
    TaoSoftPic,
)
from app.taobao_publish.payload_dto import GoodsState
from app.taobao_publish.pipeline import PublishLedger
from app.taobao_publish.submit_contract import (
    GateCode,
    SubmitChannel,
    SubmitGateContract,
    SubmitHeaders,
    submit_draft,
)
from app.taobao_publish.upload import ImageFile
from app.taobao_publish.upload_gate import UploadGate

pytestmark = pytest.mark.unit


class FakeContext:
    def __init__(self):
        self.cookie_scopes = []

    async def cookies(self, urls):
        self.cookie_scopes.append(urls)
        return [{'name': '_tb_token_', 'value': 'cookie-example'}]


class FakePage:
    def __init__(self, *answers, html=None):
        self.url = 'https://example.com/'
        self.context = FakeContext()
        self.html = (
            html
            if html is not None
            else (
                '<script>window._scm_token_ = "scm-example";</script>'
                '<meta name="x-xsrf-token" content="xsrf-example">'
            )
        )
        self.answers = iter(answers)
        self.operations = []
        self.form = {
            'fields': [
                ['platformField', 'original'],
                ['untouched', '1'],
                ['untouched', '2'],
                ['_tb_token_', ''],
            ],
            'hasFiles': False,
        }
        self.after_navigation = None

    async def goto(self, url, **kwargs):
        self.operations.append(('navigate', url))
        self.url = self.after_navigation or url

    async def content(self):
        return self.html

    async def evaluate(self, script, arg):
        if 'FormData(form)' in script:
            self.operations.append(('read-form', arg))
            return (
                {'action': arg['endpoint'], **self.form}
                if self.form is not None
                else None
            )
        self.operations.append(('post', arg, script))
        return next(self.answers)


def _raw(body, status=200):
    return {'body': json.dumps(body), 'status': status}


def _map_title(form):
    return PublishForm(
        {'platformField': form.payload['baseInfo']['title']},
        headers={'x-xsrf-token': form.tokens['x-xsrf-token']},
    )


def _state(**extra):
    return GoodsState(sourceId='100', title='示例& A + B', cateId=10, **extra)


def _posts(page):
    return [row for row in page.operations if row[0] == 'post']


def test_endpoint_modes_queries_and_readonly_catalog_helpers():
    assert endpoints.submit_url('taobao', 'v2').endswith('/sell/v2/submit.htm')
    assert endpoints.submit_url('taobao', 'spuBased').endswith(
        '/sell/spuBased/submit.htm'
    )
    assert endpoints.submit_url('tmall').endswith('/tmall/submit.htm')
    assert endpoints.submit_url('tmall', 'standard').endswith(
        '/tmall/standard/submit.htm'
    )
    with pytest.raises(ValueError, match='Unsupported'):
        endpoints.submit_url('tmall', 'spuBased')
    query = urlsplit(
        endpoints.publish_page_url(
            'taobao',
            item_id='A&B',
            category_id=10,
            from_ai_publish=True,
        )
    ).query
    assert parse_qs(query) == {
        'itemId': ['A&B'],
        'catId': ['10'],
        'fromAIPublish': ['true'],
    }
    assert endpoints.publish_page_url(
        'taobao', item_id=100, part_edit=True
    ).endswith('/sell/partEdit/publish.htm?itemId=100')
    assert endpoints.category_children_url('tmall').endswith(
        '/router/asyncOpt.htm?optType=categorySelectChildren'
    )
    assert endpoints.three_to_four_images_url('a+b').endswith(
        'gpfRenderTrace=a%2Bb'
    )
    assert (
        len({
            urlsplit(url).hostname for url in endpoints.TMALL_UPLOAD_IMAGE_URLS
        })
        == 4
    )
    assert endpoints.AIGC_SAVEIMAGE_URL.endswith(
        f'/{endpoints.AIGC_SAVEIMAGE_API}/1.0/'
    )
    assert endpoints.batch_fast_edit_path('taobao', 'recycleItem').endswith(
        '/recycle/batchFastEdit.htm?optType=recycleItem&action=submit'
    )


def test_token_sources_form_merging_and_repeated_values():
    tokens = endpoints.extract_publish_page_tokens(
        '<input name="_tb_token_" value="page-example">'
        '<script>window._scm_token_ = "scm-example"; '
        'var x = {"tokenValue":"v&amp;1",submitToken:\'s+2\'};</script>'
        '<meta content="xsrf-example" name="x-xsrf-token">',
        {'_tb_token_': 'cookie-example', 'unknown': 'not accepted'},
    )
    assert tokens == {
        '_tb_token_': 'cookie-example',
        '_scm_token_': 'scm-example',
        'tokenValue': 'v&1',
        'x-xsrf-token': 'xsrf-example',
        'submitToken': 's+2',
    }
    body = endpoints.build_submit_form_body(
        {'value': {'html': '示例+'}, 'exact': 'a+b c'},
        page_fields=[('existing', 0), ('existing', ''), ('value', 'replaced')],
    )
    assert parse_qsl(body, keep_blank_values=True) == [
        ('existing', '0'),
        ('existing', ''),
        ('value', '{"html":"示例+"}'),
        ('exact', 'a+b c'),
    ]


def test_diagnostic_body_redacts_nested_and_unparseable_secrets():
    text = (
        '{"headers":{"Cookie":"example-cookie"},'
        '"data":{"session":{"id":"example-session"}},'
        '"why":"echo example-token", "ok":true}'
    )
    redacted = endpoints.diagnostic_body(text, {'known': 'example-token'})
    assert json.loads(redacted) == {
        'headers': '[redacted]',
        'data': {'session': '[redacted]'},
        'why': 'echo [redacted]',
        'ok': True,
    }
    assert endpoints.diagnostic_body(redacted, {}) == redacted
    broken = '{"cookie":{"name":"example-cookie"}'
    assert 'example-cookie' not in endpoints.diagnostic_body(broken, {})
    assert 'example-cookie' not in endpoints.diagnostic_body(
        'Cookie: x=example-cookie; y=example-other', {}
    )
    html = (
        '<meta name="csrf-token" content="example-meta">'
        '<input value="example-hidden" name="_tb_token_">'
        '<p>acme</p>'
    )
    assert endpoints.diagnostic_body(html, {}) == (
        '[redacted][redacted]<p>acme</p>'
    )


async def test_grants_reuse_mtop_with_explicit_request_data(monkeypatch):
    calls = []

    async def call(api, ver, data, cookies, **options):
        calls.append((api, ver, data, cookies, options))
        return http_mtop.MtopResponse(data={'result': []})

    monkeypatch.setattr(http_mtop, 'call_mtop', call)
    assert (await endpoints.fetch_grant_categories({}, {'q': 1})).ok
    assert (await endpoints.fetch_grant_brands({})).ok
    assert calls == [
        (endpoints.GRANT_CATEGORIES_API, '1.0', {'q': 1}, {}, {}),
        (endpoints.GRANT_BRANDS_API, '1.0', {}, {}, {}),
    ]


async def test_filter_and_dry_run_never_touch_the_browser():
    page = FakePage()
    adapter = BrowserSubmitAdapter()
    filtered = await adapter.execute_publish(
        page, _state(), filter_config={'title': '示例'}
    )
    assert filtered.status == 'filtered' and filtered.reasons
    draft = await adapter.execute_publish(page, _state(), dry_run=True)
    assert draft.status == 'draft' and draft.item_new_id is None
    assert draft.payload['id'] == '100_taobao'
    assert not page.operations


async def test_live_submit_uses_mapped_form_and_records_only_shapes():
    page = FakePage(
        _raw({'success': True, 'data': {'itemNewId': '90071992547409933'}})
    )
    probes = []
    registry = ProbeRegistry(
        structural_fields=['platformField', 'itemNewId', 'data', '_tb_token_']
    )
    registry.register(ProbeKind.ITEM_CREATE, probes.append)
    result = await BrowserSubmitAdapter(form_mapper=_map_title).execute_publish(
        page,
        _state(),
        probe_registry=registry,
    )
    assert (
        result.status == 'published'
        and result.item_new_id == '90071992547409933'
    )
    [(_, post, code)] = _posts(page)
    assert post['url'] == endpoints.TAOBAO_V2_SUBMIT_URL
    assert "credentials: 'include'" in code and "mode: 'same-origin'" in code
    assert post['headers'] == {
        'Content-Type': endpoints.FORM_CONTENT_TYPE,
        'x-xsrf-token': 'xsrf-example',
    }
    assert parse_qs(post['body']) == {
        'platformField': ['示例& A + B'],
        'untouched': ['1', '2'],
        '_tb_token_': ['cookie-example'],
    }
    assert page.context.cookie_scopes == [[post['url']]]
    assert len(probes) == 1
    for private in ('cookie-example', '示例', result.item_new_id, '_tb_token_'):
        assert private not in probes[0].model_dump_json()


async def test_missing_mapping_or_form_never_post():
    page = FakePage()
    result = await BrowserSubmitAdapter().execute_publish(page, _state())
    assert result.status == 'failed' and 'FormatSubmitData' in result.reasons[0]
    assert not _posts(page)
    page.form = None
    result = await BrowserSubmitAdapter(form_mapper=_map_title).execute_publish(
        page, _state()
    )
    assert result.status == 'failed' and not _posts(page)


@pytest.mark.parametrize(
    ('raw', 'status', 'code'),
    [
        (_raw({'success': True, 'data': {'itemId': '789'}}), 'failed', None),
        (_raw({'success': True, 'data': {'itemNewId': '100'}}), 'failed', None),
        (_raw({'success': False, 'itemNewId': '789'}), 'failed', None),
        (
            {'body': '{"itemNewId":"789","itemNewId":"987"}', 'status': 200},
            'failed',
            None,
        ),
        (
            _raw({'itemNewId': '789', 'data': {'itemNewId': '987'}}),
            'failed',
            None,
        ),
        (_raw({'itemNewId': '789'}, 500), 'failed', None),
        (
            {'body': 'ErrSubmitLimit', 'status': 200},
            'gate_required',
            GateCode.RATE_LIMITED,
        ),
        (
            {'body': '/_____tmd_____/punish?x5secdata=example', 'status': 200},
            'gate_required',
            GateCode.SLIDER_REQUIRED,
        ),
    ],
)
async def test_unconfirmed_and_gated_results_never_report_published(
    raw, status, code
):
    page = FakePage(raw)
    result = await BrowserSubmitAdapter(form_mapper=_map_title).execute_publish(
        page,
        _state(),
        auto_solve_slider=True,
    )
    assert result.status == status and result.gate_code == code
    assert result.item_new_id is None
    assert result.response_status == raw['status']
    assert len(_posts(page)) == 1
    assert len([op for op in page.operations if op[0] == 'navigate']) == 1


async def test_prefetch_gate_and_login_redirect_stop_before_submit():
    page = FakePage(html='ErrSubmitLimit')
    adapter = BrowserSubmitAdapter(form_mapper=_map_title)
    result = await adapter.execute_publish(page, _state())
    assert result.gate_code == GateCode.RATE_LIMITED and not _posts(page)
    page = FakePage()
    page.after_navigation = 'https://login.taobao.com/'
    result = await adapter.execute_publish(page, _state())
    assert result.gate_code == GateCode.HEADER_UNAVAILABLE and not _posts(page)


async def test_browser_adapter_with_existing_two_phase_ledger():
    page = FakePage(_raw({'itemNewId': '789'}), _raw({'success': True}))
    draft = PublishDraft(
        main_images=MainImageConfig(
            main_1_1=(
                TaoSoftPic(
                    picture_type=PictureType.MAIN_1_1,
                    picture_path='example.jpg',
                ),
            )
        )
    )
    state = _state()
    phases = []

    def map_fields(form):
        phases.append(form.phase)
        if form.item_new_id is None:
            return _map_title(form)
        assert form.description_plan.pc_description == '<p>示例</p>'
        return {'confirmedEditField': form.item_new_id}

    async def headers(phase, draft):
        return SubmitHeaders(SubmitChannel.TAOBAO_PLUGIN)

    adapter = BrowserSubmitAdapter(
        page, form_mapper=map_fields, draft_to_state=lambda _: state
    )
    ledger = PublishLedger()
    outcome = await submit_draft(
        draft,
        ledger=ledger,
        adapter=adapter,
        contract=SubmitGateContract(SubmitChannel.TAOBAO_PLUGIN, headers),
        desc_request=DescBackfillRequest(
            item_new_id='placeholder', pc_description='<p>示例</p>'
        ),
    )
    assert outcome.state == 'PUBLISHED' and outcome.item_new_id == '789'
    assert phases == ['goods_add', 'goods_edit']
    assert page.operations[3][1].endswith(
        '/sell/partEdit/publish.htm?itemId=789'
    )


async def test_external_image_can_be_rehosted_with_page_transport(monkeypatch):
    external = 'https://example.com/acme.jpg'
    hosted = '//img.alicdn.com/example/a.jpg'
    upload_result = _raw({
        'success': True,
        'status': 0,
        'object': {
            'url': hosted,
            'pix': '800x800',
            'fileName': 'acme.jpg',
            'size': 6,
            'fileId': '123',
        },
    })
    page = FakePage(upload_result, _raw({'itemNewId': '789'}))
    loads = []

    async def loader(url):
        loads.append(url)
        return ImageFile('acme.jpg', b'abcdef', 'image/jpeg')

    def mapper(form):
        return {'imageField': form.payload['imageInfo']['mainImage']}

    monkeypatch.setattr(browser_submit, 'upload_gate', UploadGate())
    adapter = BrowserSubmitAdapter(
        form_mapper=mapper, external_image_loader=loader
    )
    result = await adapter.execute_publish(
        page, _state(mainImage=[external, external])
    )
    assert result.status == 'published' and loads == [external]
    assert result.payload['imageInfo']['mainImage'] == [hosted, hosted]
    upload, submit = _posts(page)
    assert upload[1]['url'].startswith('https://stream-upload.taobao.com/')
    assert parse_qs(submit[1]['body'])['imageField'] == [
        json.dumps([hosted, hosted], separators=(',', ':'))
    ]


@pytest.mark.parametrize(
    'bad_action',
    [
        'https://example.com/sell/v2/submit.htm',
        f'{endpoints.TAOBAO_ORIGIN}/wrong.htm',
    ],
)
async def test_submit_rejects_form_action_outside_selected_endpoint(bad_action):
    page = FakePage()
    page.form['action'] = bad_action
    result = await BrowserSubmitAdapter(form_mapper=_map_title).execute_publish(
        page, _state()
    )
    assert result.status == 'failed' and 'form action' in result.reasons[0]
    assert not _posts(page)


@pytest.mark.parametrize(
    ('status', 'body', 'code'),
    [
        (
            500,
            '/_____tmd_____/punish?x5secdata=example',
            GateCode.SLIDER_REQUIRED,
        ),
        (200, 'ErrSubmitLimit', GateCode.RATE_LIMITED),
    ],
)
async def test_upload_challenge_blocks_submit_without_replay(
    monkeypatch, status, body, code
):
    monkeypatch.setattr(browser_submit, 'upload_gate', UploadGate())
    page = FakePage({'status': status, 'body': body})

    async def loader(url):
        return ImageFile('acme.jpg', b'abcdef', 'image/jpeg')

    adapter = BrowserSubmitAdapter(
        form_mapper=_map_title, external_image_loader=loader
    )
    result = await adapter.execute_publish(
        page,
        _state(mainImage=['https://example.com/a.jpg']),
        auto_solve_slider=True,
    )
    assert result.status == 'gate_required' and result.gate_code == code
    [(_, request, _)] = _posts(page)
    assert request['url'].startswith('https://stream-upload.taobao.com/')


async def test_browser_executes_form_js_against_controlled_routes():
    action = f'{endpoints.TAOBAO_V2_SUBMIT_URL}?form=dynamic'
    html = f"""
    <meta name="x-xsrf-token" content="xsrf-example">
    <form action="{action}" method="post">
      <input name="platformField" value="original">
      <input name="_tb_token_" value="">
      <input name="untouched" value="x"><input name="untouched" value="y">
    </form>
    """
    navigated, posts = [], []

    async def offline_route(route):
        request = route.request
        if request.url.startswith(endpoints.TAOBAO_V2_PUBLISH_URL):
            navigated.append(request.url)
            await route.fulfill(
                status=200, content_type='text/html; charset=UTF-8', body=html
            )
        elif request.url == action:
            posts.append((
                request.method,
                await request.all_headers(),
                request.post_data,
            ))
            await route.fulfill(
                json={
                    'success': True,
                    'data': {'itemNewId': '789'},
                    'diagnostic': 'csrf=xsrf-example',
                }
            )
        else:
            await route.abort()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True,
            args=['--disable-background-networking'],
        )
        try:
            context = await browser.new_context(service_workers='block')
            await context.route('**/*', offline_route)
            await context.add_cookies([
                {
                    'name': '_tb_token_',
                    'value': 'cookie-example',
                    'url': endpoints.TAOBAO_ORIGIN,
                }
            ])
            page = await context.new_page()
            result = await BrowserSubmitAdapter(
                form_mapper=_map_title
            ).execute_publish(page, _state())
        finally:
            await browser.close()
    assert len(navigated) == 1 and result.status == 'published', result
    assert (
        result.item_new_id == '789'
        and 'xsrf-example' not in result.response_body
    )
    [(method, headers, body)] = posts
    assert (
        method == 'POST'
        and headers['content-type'] == endpoints.FORM_CONTENT_TYPE
    )
    assert headers['cookie'] == '_tb_token_=cookie-example'
    assert headers['x-xsrf-token'] == 'xsrf-example'
    assert parse_qs(body) == {
        'platformField': ['示例& A + B'],
        '_tb_token_': ['cookie-example'],
        'untouched': ['x', 'y'],
    }


async def test_auto_solve_slider_solves_in_isolated_tab_and_replays_once(
    monkeypatch,
):
    punish_calls = []

    class _Tab:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    class _Ctx(FakeContext):
        def __init__(self):
            super().__init__()
            self.tabs = []

        async def new_page(self):
            tab = _Tab()
            self.tabs.append(tab)
            return tab

    async def fake_recover(punish_page, *, punish_url=None):
        punish_calls.append((punish_page, punish_url))
        return {'cleared': True}

    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    monkeypatch.setattr(browser_submit, 'recover_punish', fake_recover)
    page = FakePage(
        {
            'body': 'https://item.upload.taobao.com/_____tmd_____/punish?x5secdata=abc',
            'status': 200,
        },
        _raw({'success': True, 'data': {'itemNewId': '888999'}}),
    )
    page.context = _Ctx()
    result = await BrowserSubmitAdapter(
        form_mapper=_map_title, gate=UploadGate()
    ).execute_publish(page, _state(), auto_solve_slider=True)
    assert result.status == 'published'
    assert result.item_new_id == '888999'
    assert len(punish_calls) == 1
    assert 'x5secdata=abc' in punish_calls[0][1]
    assert page.context.tabs[0].closed is True


async def test_rehost_auto_solve_slider_captures_raw_body_and_retries(
    monkeypatch,
):
    punish_calls = []

    class _Tab:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    class _Ctx(FakeContext):
        def __init__(self):
            super().__init__()
            self.tabs = []

        async def new_page(self):
            tab = _Tab()
            self.tabs.append(tab)
            return tab

    async def fake_recover(punish_page, *, punish_url=None):
        punish_calls.append((punish_page, punish_url))
        return {'cleared': True}

    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    monkeypatch.setattr(browser_submit, 'recover_punish', fake_recover)
    hosted = '//img.alicdn.com/example/hosted.jpg'
    page = FakePage(
        {
            'status': 500,
            'body': '/_____tmd_____/punish?x5secdata=upload_token_123',
        },
        _raw({
            'success': True,
            'status': 0,
            'object': {
                'url': hosted,
                'pix': '800x800',
                'fileName': 'a.jpg',
                'size': 6,
                'fileId': '1',
            },
        }),
        _raw({'success': True, 'data': {'itemNewId': '777111'}}),
    )
    page.context = _Ctx()

    async def loader(_url):
        return ImageFile('a.jpg', b'abcdef', 'image/jpeg')

    result = await BrowserSubmitAdapter(
        form_mapper=_map_title,
        external_image_loader=loader,
        gate=UploadGate(),
    ).execute_publish(
        page,
        _state(mainImage=['https://example.com/a.jpg']),
        auto_solve_slider=True,
    )
    assert result.status == 'published'
    assert result.item_new_id == '777111'
    assert len(punish_calls) == 1
    assert 'x5secdata=upload_token_123' in punish_calls[0][1]
    assert page.context.tabs[0].closed is True


async def test_default_auto_solve_slider_never_drags(monkeypatch):
    punish_calls = []

    async def fake_recover(punish_page, *, punish_url=None):
        punish_calls.append((punish_page, punish_url))
        return {'cleared': True}

    monkeypatch.delenv('CAPTCHA_AUTO_SOLVE', raising=False)
    monkeypatch.setattr(browser_submit, 'recover_punish', fake_recover)
    page = FakePage({
        'body': 'https://item.upload.taobao.com/_____tmd_____/punish?x5secdata=abc',
        'status': 200,
    })
    result = await BrowserSubmitAdapter(
        form_mapper=_map_title, gate=UploadGate()
    ).execute_publish(page, _state())
    assert result.status == 'gate_required'
    assert result.gate_code == GateCode.SLIDER_REQUIRED
    assert punish_calls == []


async def test_explicit_auto_solve_true_does_not_drag_when_global_off(
    monkeypatch,
):
    punish_calls = []

    class _Tab:
        async def close(self):
            return None

    class _Ctx(FakeContext):
        async def new_page(self):
            return _Tab()

    async def fake_recover(punish_page, *, punish_url=None):
        punish_calls.append((punish_page, punish_url))
        return {'cleared': True}

    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'false')
    monkeypatch.setattr(browser_submit, 'recover_punish', fake_recover)
    monkeypatch.setattr(browser_submit, 'upload_gate', UploadGate())

    page = FakePage({
        'body': 'https://item.upload.taobao.com/_____tmd_____/punish?x5secdata=abc',
        'status': 200,
    })
    page.context = _Ctx()
    adapter = BrowserSubmitAdapter(form_mapper=_map_title, gate=UploadGate())
    result = await adapter.execute_publish(
        page, _state(), auto_solve_slider=True
    )
    assert result.status == 'gate_required'
    assert result.gate_code == GateCode.SLIDER_REQUIRED
    assert punish_calls == []

    # Direct _try_solve_slider and _rehost must also refuse while global off.
    assert (
        await adapter._try_solve_slider(
            page,
            'https://item.upload.taobao.com/_____tmd_____/punish?x5secdata=abc',
        )
        is False
    )
    assert punish_calls == []

    async def loader(_url):
        return ImageFile('a.jpg', b'abcdef', 'image/jpeg')

    rehost_page = FakePage({
        'status': 500,
        'body': '/_____tmd_____/punish?x5secdata=upload_token_123',
    })
    rehost_page.context = _Ctx()
    rehost_adapter = BrowserSubmitAdapter(
        form_mapper=_map_title,
        external_image_loader=loader,
        gate=UploadGate(),
    )
    with pytest.raises(browser_submit.QianniuHttpError):
        await rehost_adapter._rehost(
            rehost_page,
            'https://example.com/a.jpg',
            auto_solve_slider=True,
        )
    assert punish_calls == []


async def test_none_auto_solve_resolves_from_global_captcha_helper(
    monkeypatch,
):
    punish_calls = []

    class _Tab:
        async def close(self):
            return None

    class _Ctx(FakeContext):
        async def new_page(self):
            return _Tab()

    async def fake_recover(punish_page, *, punish_url=None):
        punish_calls.append(punish_url)
        return {'cleared': True}

    monkeypatch.setenv('CAPTCHA_AUTO_SOLVE', 'true')
    monkeypatch.setattr(browser_submit, 'recover_punish', fake_recover)
    page = FakePage(
        {
            'body': 'https://item.upload.taobao.com/_____tmd_____/punish?x5secdata=abc',
            'status': 200,
        },
        _raw({'success': True, 'data': {'itemNewId': '789'}}),
    )
    page.context = _Ctx()
    req = browser_submit.PublishExecutionRequest(_state())
    assert req.auto_solve_slider is None
    result = await BrowserSubmitAdapter(
        form_mapper=_map_title, gate=UploadGate()
    ).execute_publish(page, _state())
    assert result.status == 'published'
    assert len(punish_calls) == 1
