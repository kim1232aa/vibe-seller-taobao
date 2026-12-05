"""Page-upload transport: reload picker iframe, find skip button in iframe,
and surface form validation text after submit."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.video_studio import (
    VideoStudioError,
    qianniu_video_spec as spec,
    qianniu_video_transport as transport_mod,
)
from app.video_studio.qianniu_video_transport import (
    BrowserQianniuVideoTransport,
)

pytestmark = pytest.mark.unit

PICKER_URL = 'https://sucai.wangpu.taobao.com/videoSelector.htm?x=1'


class FakeLocator:
    def __init__(self, owner, selector):
        self.owner = owner
        self.selector = selector
        self.first = self.last = self

    def nth(self, _index):
        return self

    async def count(self):
        if self.selector == spec.SMART_CUT_SKIP_TEXT:
            return int(self.owner.skip_visible and self.owner.is_frame)
        if self.selector == spec.VIDEO_SEARCH_INPUT_SELECTOR:
            return 0
        return 1

    async def wait_for(self, **_kwargs):
        return None

    async def scroll_into_view_if_needed(self, **_kwargs):
        return None

    async def inner_text(self):
        return '确认上传(1)'

    async def is_disabled(self):
        return False

    async def click(self, **_kwargs):
        world = self.owner.world
        if self.selector == spec.EMPTY_VIDEO_SLOT_SELECTOR:
            world.dialog = True
        elif self.selector == spec.VIDEO_CARD_SELECTOR:
            world.selected = True
        elif self.selector == spec.CONFIRM_UPLOAD_BTN_SELECTOR:
            world.events.append('confirm')
            world.skip_visible = True
        elif self.selector == spec.SMART_CUT_SKIP_TEXT:
            world.events.append(
                'skip_in_frame' if self.owner.is_frame else 'skip_in_page'
            )
            world.skip_visible = False
            world.staged = ['900000000001']
            world.dialog = False
        elif self.selector == spec.SUBMIT_ITEM_BTN_SELECTOR:
            world.events.append('submit')
        elif self.selector == spec.LOCAL_UPLOAD_BTN_SELECTOR:
            world.events.append('upload_clicked')
        else:
            raise AssertionError(self.selector)

    async def evaluate(self, _script):
        return None

    async def set_input_files(self, _path):
        self.owner.world.events.append('file_set')


class Surface:
    """Shared fake for both the page and the picker iframe."""

    def __init__(self, world, *, is_frame):
        self.world = world
        self.is_frame = is_frame
        self.url = (
            PICKER_URL
            if is_frame
            else 'https://item.upload.taobao.com/sell/v2/publish.htm'
        )

    @property
    def skip_visible(self):
        return self.world.skip_visible

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_text(self, text):
        return FakeLocator(self, text)

    async def wait_for_load_state(self, *_args, **_kwargs):
        return None

    async def reload(self, **_kwargs):
        self.world.events.append('reload_frame')
        self.world.reloaded = True

    async def evaluate(self, script, *_args):
        world = self.world
        if script == spec.CHECK_FRAME_STATE_JS:
            return {}
        if script == spec.READ_VIDEO_CARDS_JS:
            if world.reloaded:
                return [
                    {
                        'index': 0,
                        'title': 'merged-video',
                        'text': 'merged-video',
                    }
                ]
            return []
        if script == spec.READ_AUCTION_VIDEOS_JS:
            return {
                'foundField': True,
                'videos': [{'videoId': v} for v in world.staged],
                'filledSlots': len(world.staged),
                'emptySlots': 5 - len(world.staged),
                'maxItems': 5,
            }
        if script == spec.PREP_SUBMIT_JS:
            return {'found': True}
        if script == transport_mod.READ_FORM_ERRORS_JS:
            return world.form_errors
        if 'innerText' in script:
            return world.frame_text if self.is_frame else world.page_text
        return None

    async def expect_file_chooser(self, **_kwargs):
        raise RuntimeError('no chooser')


class World:
    def __init__(self):
        self.events = []
        self.reloaded = False
        self.skip_visible = False
        self.selected = False
        self.dialog = False
        self.staged = []
        self.frame_text = ''
        self.page_text = ''
        self.form_errors = []


def build(world):
    store = SimpleNamespace(id='store-1')
    transport = BrowserQianniuVideoTransport(store, None)
    page = Surface(world, is_frame=False)
    frame = Surface(world, is_frame=True)
    page.frames = [frame]
    page.keyboard = SimpleNamespace(press=lambda *_a, **_k: _noop())
    page.expect_file_chooser = _no_chooser
    page.driver = None
    transport._opened = SimpleNamespace(driver=SimpleNamespace(page=page))
    return transport, page, frame


async def _noop():
    return None


class _no_chooser:
    def __init__(self, **_kwargs):
        raise RuntimeError('no chooser')


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(transport_mod, 'POLL_INTERVAL_S', 0)
    monkeypatch.setattr(transport_mod, 'UPLOAD_TIMEOUT_S', 3.0)
    monkeypatch.setattr(transport_mod, 'RELOAD_INTERVAL_S', 0.0)


@pytest.fixture
def video(tmp_path: Path):
    path = tmp_path / 'merged-video.mp4'
    path.write_bytes(b'x' * 64)
    return path


def snapshot():
    return spec.QianniuVideoItemSnapshot(
        item_id='1',
        title='t',
        video_ids=(),
        filled_count=0,
        empty_slots=1,
        max_items=5,
    )


async def test_upload_reloads_picker_iframe_until_new_card_appears(video):
    world = World()
    transport, _page, _frame = build(world)
    receipt = await transport.upload_and_bind_video(
        '1', video, before=snapshot()
    )
    assert 'reload_frame' in world.events
    assert world.events.index('file_set') < world.events.index('reload_frame')
    assert receipt.staged_video_id == '900000000001'


async def test_skip_prompt_is_clicked_inside_the_picker_iframe(video):
    world = World()
    transport, _page, _frame = build(world)
    await transport.upload_and_bind_video('1', video, before=snapshot())
    assert 'skip_in_frame' in world.events
    assert 'skip_in_page' not in world.events


async def test_submit_reports_form_validation_text_instead_of_generic_timeout(
    monkeypatch,
):
    world = World()
    world.form_errors = ['使用场景 必填', '适用人群 必填']
    transport, page, _frame = build(world)
    page.url = 'https://item.upload.taobao.com/sell/v2/publish.htm'
    monkeypatch.setattr(transport_mod, 'STEP_TIMEOUT_MS', 800)
    with pytest.raises(VideoStudioError) as caught:
        await transport.submit_item_edit('1')
    assert caught.value.code == 'SUBMIT_FORM_INVALID'
    assert (
        '使用场景' in caught.value.message
        and '适用人群' in caught.value.message
    )
