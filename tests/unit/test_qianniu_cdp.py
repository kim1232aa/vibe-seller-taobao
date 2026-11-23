"""Exercise the Qianniu edit contract with synthetic browser observations."""

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / 'app/skills_v2/qianniu-shared/scripts/qianniu_cdp.py'
)
_ITEM = '100000000001'
_OTHER_ITEM = '100000000002'
_OLD = '示例商品旧标题'
_NEW = '示例商品新标题'
_SUCCESS = (
    'https://item.upload.taobao.com/sell/v2/success.htm'
    f'?catId=1&primaryId={_ITEM}&isEdit=true'
)
_MEDIA_URL = 'https://sucai.wangpu.taobao.com/video/picker'


@pytest.fixture(scope='module')
def cdp_helpers():
    spec = importlib.util.spec_from_file_location('qianniu_cdp', _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EditorHarness:
    """Stand-in only for the store wrapper and seller UI observations."""

    def __init__(self, helpers):
        self.helpers = helpers
        state = helpers.EditorState
        self.before = state(_ITEM, _OLD, document_token=1000.0)
        self.filled = state(
            _ITEM,
            _NEW,
            errors=0,
            title_count=60,
            document_token=1000.0,
        )
        self.reopened = state(_ITEM, _NEW, document_token=2000.0)
        self.result_url = _SUCCESS
        self.submit_point = [400, 500]
        self.confirmed_point = [400, 500]
        self.confirmed_token = 1000.0
        self.events = []
        self.opens = 0
        self.staged = False

    def open_editor(self):
        self.opens += 1
        self.events.append('open')

    def read_editor(self):
        self.events.append('read')
        if self.opens == 2:
            return self.reopened
        return self.filled if self.staged else self.before

    def stage(self):
        self.events.append('stage')
        self.staged = True
        return True

    def js(self, script):
        if script == self.helpers.SUBMIT_GUARD_JS:
            self.events.append('guard')
            return self.submit_point
        assert script == self.helpers.SUBMIT_HIT_JS
        self.events.append('recheck')
        if self.confirmed_point is None:
            return None
        return [*self.confirmed_point, self.confirmed_token]

    def click(self, x, y):
        self.events.append((x, y))

    def wait_for_result(self):
        self.events.append('wait')
        return self.result_url

    def run(self, helpers, **overrides):
        args = {
            'item_id': _ITEM,
            'old_title': _OLD,
            'new_title': _NEW,
            'open_editor': self.open_editor,
            'read_editor': self.read_editor,
            'stage': self.stage,
            'js': self.js,
            'click_at_xy': self.click,
            'wait_for_result': self.wait_for_result,
        }
        return helpers.guarded_edit(**(args | overrides))


def test_matched_edit_needs_a_second_open_to_be_verified(cdp_helpers):
    harness = EditorHarness(cdp_helpers)

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('POST', 'VERIFIED')
    assert harness.events == [
        'open',
        'read',
        'stage',
        'guard',
        'read',
        'recheck',
        (400, 500),
        'wait',
        'open',
        'read',
    ]


@pytest.mark.parametrize(
    ('item_id', 'title'),
    [(_OTHER_ITEM, _OLD), (_ITEM, ''), (_ITEM, _OLD + ' ')],
)
def test_pre_mismatch_does_not_stage(cdp_helpers, item_id, title):
    harness = EditorHarness(cdp_helpers)
    harness.before = cdp_helpers.EditorState(item_id, title)

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('PRE', 'SKIP')
    assert harness.events == ['open', 'read']


@pytest.mark.parametrize(
    ('item_id', 'title', 'errors', 'counter'),
    [
        (_OTHER_ITEM, _NEW, 0, 30),
        (_ITEM, _OLD, 0, 30),
        (_ITEM, _NEW, 1, 30),
        (_ITEM, _NEW, None, 30),
        (_ITEM, _NEW, False, 30),
        (_ITEM, _NEW, 0, None),
        (_ITEM, _NEW, 0, 0),
        (_ITEM, _NEW, 0, 61),
    ],
)
def test_fill_mismatch_never_clicks_submit(
    cdp_helpers, item_id, title, errors, counter
):
    harness = EditorHarness(cdp_helpers)
    harness.filled = cdp_helpers.EditorState(
        item_id,
        title,
        errors,
        counter,
        document_token=1000.0,
    )

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('FILL', 'SKIP')
    assert (400, 500) not in harness.events


def test_no_changed_value_does_not_open_editor(cdp_helpers):
    harness = EditorHarness(cdp_helpers)

    result = harness.run(cdp_helpers, new_title=_OLD)

    assert (result.phase, result.decision) == ('PRE', 'SKIP')
    assert harness.events == []


def test_missing_staged_field_is_not_submitted(cdp_helpers):
    harness = EditorHarness(cdp_helpers)

    result = harness.run(cdp_helpers, expected_fields={'video': 'sample-video'})

    assert (result.phase, result.decision) == ('FILL', 'SKIP')
    assert (400, 500) not in harness.events


def test_submit_guard_without_a_hit_does_not_submit(cdp_helpers):
    harness = EditorHarness(cdp_helpers)
    harness.submit_point = None

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('FILL', 'SKIP')
    assert 'wait' not in harness.events


@pytest.mark.parametrize('last_point', [None, [405, 510]])
def test_submit_moving_or_getting_occluded_after_fill_check_stops(
    cdp_helpers,
    last_point,
):
    harness = EditorHarness(cdp_helpers)
    harness.confirmed_point = last_point

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('FILL', 'SKIP')
    assert 'wait' not in harness.events


def test_same_submit_coordinates_in_a_new_document_are_not_clicked(cdp_helpers):
    harness = EditorHarness(cdp_helpers)
    harness.confirmed_token = 2000.0

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('FILL', 'SKIP')
    assert 'wait' not in harness.events


def test_edit_navigation_mid_fill_is_not_submitted(cdp_helpers):
    harness = EditorHarness(cdp_helpers)
    harness.filled = harness.filled._replace(document_token=2000.0)

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('FILL', 'SKIP')
    assert 'wait' not in harness.events


def test_post_checks_primary_id_before_reopening(cdp_helpers):
    harness = EditorHarness(cdp_helpers)
    harness.result_url = _SUCCESS.replace(_ITEM, _OTHER_ITEM)

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('POST', 'SKIP')
    assert harness.opens == 1
    assert harness.events.count((400, 500)) == 1


@pytest.mark.parametrize(
    ('item_id', 'title'), [(_ITEM, _OLD), (_OTHER_ITEM, _NEW)]
)
def test_success_url_is_not_proof_of_reload_readback(
    cdp_helpers, item_id, title
):
    harness = EditorHarness(cdp_helpers)
    harness.reopened = cdp_helpers.EditorState(
        item_id,
        title,
        document_token=2000.0,
    )

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('POST', 'SKIP')
    assert result.reason == 'readback-mismatch'
    assert harness.opens == 2


def test_reusing_pre_submit_document_is_not_verified(cdp_helpers):
    harness = EditorHarness(cdp_helpers)
    harness.reopened = harness.filled

    result = harness.run(cdp_helpers)

    assert (result.phase, result.decision) == ('POST', 'SKIP')
    assert result.reason == 'readback-mismatch'


def test_uncertain_submit_is_not_retried(cdp_helpers):
    harness = EditorHarness(cdp_helpers)

    def timed_out():
        raise TimeoutError

    result = harness.run(cdp_helpers, wait_for_result=timed_out)

    assert (result.phase, result.decision) == ('POST', 'SKIP')
    assert harness.events.count((400, 500)) == 1


def test_success_primary_id_parser(cdp_helpers):
    assert cdp_helpers.success_primary_id(_SUCCESS) == _ITEM


@pytest.mark.parametrize(
    'url',
    [
        '',
        _SUCCESS.replace('/success.htm', '/publish.htm'),
        _SUCCESS.replace('/success.htm', '/success.htm.css'),
        _SUCCESS.replace('https:', 'http:'),
        _SUCCESS.replace('taobao.com', 'taobao.com.example.com'),
        _SUCCESS.replace('taobao.com', 'taobao.com:8443'),
        _SUCCESS.replace('item.upload', 'fake@item.upload'),
        _SUCCESS.replace('primaryId', 'itemId'),
        _SUCCESS.replace(_ITEM, ''),
        _SUCCESS.replace(_ITEM, 'abc'),
        _SUCCESS + f'&primaryId={_ITEM}',
        _SUCCESS + '&primaryId=',
    ],
)
def test_rejects_invalid_or_ambiguous_success_urls(cdp_helpers, url):
    assert cdp_helpers.success_primary_id(url) is None


@pytest.mark.parametrize(
    ('platform', 'chord'),
    [('darwin', 'Meta+A'), ('win32', 'Control+A'), ('linux', 'Control+A')],
)
def test_select_all_chord(cdp_helpers, platform, chord):
    assert cdp_helpers.select_all_chord(platform=platform) == chord


@pytest.mark.parametrize(('platform', 'mask'), [('darwin', 4), ('win32', 2)])
def test_title_uses_trusted_insert_after_select_all(
    cdp_helpers, platform, mask
):
    events = []
    probes = iter(([120, 240], True))

    def click(x, y):
        events.append((x, y))

    def cdp(method, **params):
        events.append((method, params))

    assert cdp_helpers.stage_title(
        _NEW,
        js=lambda _: next(probes),
        click_at_xy=click,
        cdp=cdp,
        platform=platform,
    )
    select = {
        'key': 'a',
        'code': 'KeyA',
        'modifiers': mask,
        'windowsVirtualKeyCode': 65,
    }
    assert events == [
        (120, 240),
        (
            'Input.dispatchKeyEvent',
            dict(select, type='rawKeyDown', commands=['SelectAll']),
        ),
        ('Input.dispatchKeyEvent', dict(select, type='keyUp')),
        ('Input.insertText', {'text': _NEW}),
    ]


def test_title_does_not_insert_when_focus_or_selection_is_wrong(cdp_helpers):
    probes = iter(([120, 240], False))
    methods = []

    def cdp(method, **_params):
        methods.append(method)

    assert not cdp_helpers.stage_title(
        _NEW,
        js=lambda _: next(probes),
        click_at_xy=lambda x, y: None,
        cdp=cdp,
    )
    assert 'Input.insertText' not in methods


@pytest.mark.parametrize('option', [[250, 310], None])
def test_brand_clicks_the_observed_option_or_stops(cdp_helpers, option):
    probes = iter((True, option))
    events = []

    def fill(selector, text):
        events.append((selector, text))

    def click(x, y):
        events.append((x, y))

    result = cdp_helpers.stage_brand(
        '示例品牌',
        js=lambda _: next(probes),
        fill_input=fill,
        click_at_xy=click,
        timeout=0,
    )

    assert result is (option is not None)
    assert events == [('input[data-qianniu-brand]', '示例品牌')] + (
        [(250, 310)] if option else []
    )


def test_brand_rejects_line_breaks_before_interaction(cdp_helpers):
    def unexpected(*_args):
        pytest.fail('Brand containing an Enter-like character reached the UI')

    assert not cdp_helpers.stage_brand(
        '示例品牌\r',
        js=unexpected,
        fill_input=unexpected,
        click_at_xy=unexpected,
    )


def test_iframe_offsets_are_viewport_css_pixels(cdp_helpers):
    box = cdp_helpers.Box
    assert cdp_helpers.iframe_click_point(
        _MEDIA_URL,
        box(100.5, 200.25, 500, 400),
        box(20, 30, 51, 21),
        viewport=(1280, 720),
    ) == (146.0, 240.75)


@pytest.mark.parametrize(
    ('url', 'frame', 'target'),
    [
        ('https://sucai.wangpu.taobao.com.example.com', (100, 200), (20, 30)),
        (_MEDIA_URL.replace('https:', 'http:'), (100, 200), (20, 30)),
        (_MEDIA_URL, (100, 200), (495, 30)),
        (_MEDIA_URL, (100, 200), (-40, 30)),
        (_MEDIA_URL, (1250, 200), (25, 30)),
        (_MEDIA_URL, (100, 680), (20, 40)),
        (_MEDIA_URL, (100, 200), (float('nan'), 30)),
    ],
)
def test_iframe_refuses_untrusted_or_offscreen_targets(
    cdp_helpers, url, frame, target
):
    box = cdp_helpers.Box
    assert (
        cdp_helpers.iframe_click_point(
            url,
            box(*frame, 500, 400),
            box(*target, 20, 20),
            viewport=(1280, 720),
        )
        is None
    )


def test_media_binding_and_submit_run_before_reopening(cdp_helpers):
    harness = EditorHarness(cdp_helpers)
    state = cdp_helpers.EditorState
    harness.filled = state(
        _ITEM,
        _OLD,
        0,
        30,
        {'video': 'sample-video'},
        document_token=1000.0,
    )
    harness.reopened = state(
        _ITEM,
        _OLD,
        fields={'video': 'sample-video'},
        document_token=2000.0,
    )

    def locate_confirm():
        assert harness.events[-1] == (150, 250)
        harness.staged = True
        return (200, 300)

    result = harness.run(
        cdp_helpers,
        new_title=_OLD,
        expected_fields={'video': 'sample-video'},
        stage=lambda: cdp_helpers.stage_media(
            locate_asset=lambda: (150, 250),
            locate_confirm=locate_confirm,
            click_at_xy=harness.click,
        ),
    )

    assert result.decision == 'VERIFIED'
    assert harness.events == [
        'open',
        'read',
        (150, 250),
        (200, 300),
        'guard',
        'read',
        'recheck',
        (400, 500),
        'wait',
        'open',
        'read',
    ]


def test_detached_media_picker_stops_before_submit(cdp_helpers):
    harness = EditorHarness(cdp_helpers)

    result = harness.run(
        cdp_helpers,
        stage=lambda: cdp_helpers.stage_media(
            locate_asset=lambda: (150, 250),
            locate_confirm=lambda: None,
            click_at_xy=harness.click,
        ),
    )

    assert (result.phase, result.decision) == ('FILL', 'SKIP')
    assert harness.events == ['open', 'read', (150, 250)]


def test_bound_video_missing_after_reopen_is_not_verified(cdp_helpers):
    harness = EditorHarness(cdp_helpers)
    harness.filled = cdp_helpers.EditorState(
        _ITEM,
        _NEW,
        0,
        30,
        {'video': 'sample-video'},
        document_token=1000.0,
    )

    result = harness.run(cdp_helpers, expected_fields={'video': 'sample-video'})

    assert (result.phase, result.decision) == ('POST', 'SKIP')
    assert result.reason == 'readback-mismatch'


@pytest.mark.parametrize(
    ('inputs', 'matched'),
    [
        ([(140, 50), (280, 40), (400, 80)], 1),
        ([(340, 20)], 0),
        ([(341, 20)], None),
        ([(260, 20), (310, 20)], None),
        ([(300, 0)], None),
    ],
)
def test_sku_column_requires_one_input_center_within_50_css_px(
    cdp_helpers,
    inputs,
    matched,
):
    box = cdp_helpers.Box
    assert (
        cdp_helpers.sku_column_index(
            box(220, 20, 160, 20),
            [box(x, 80, w, 20) for x, w in inputs],
        )
        == matched
    )
