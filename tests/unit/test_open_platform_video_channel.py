"""Offline direct-upload integration and no-fallback contracts."""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from app.open_platform import video_channel
from app.taobao_publish import video_upload as upload
from app.video_studio import (
    VideoStudioError,
    qianniu_video_spec as spec,
    qianniu_video_writeback,
    storage,
)
from app.video_studio.qianniu_video_spec import (
    QianniuVideoItemSnapshot,
    VideoBindReceipt,
    VideoReadbackResult,
    VideoSubmitReceipt,
)
from app.video_studio.schemas import (
    ConfirmOutputRequest,
    CreateProjectRequest,
    MediaMetadataOut,
    PublishVideoRequest,
)
from app.video_studio.service import confirm_output_for_project

pytestmark = pytest.mark.unit


@dataclass
class Policy:
    slice_size: int = 3
    slice_num: int = 2
    concurrent_slice_num: int = 1
    slice_retry_count: int = 1
    support_second_transfer: bool = False
    syn_compute_md5: bool = True


class Wire:
    def __init__(self, *, second_hit=False, status='done'):
        self.policy = Policy(support_second_transfer=second_hit)
        self.status = status
        self.events = []

    async def init(self, url, source):
        self.events.append(('init', source.name, source.size))
        return upload.VideoInit(
            'example-upload',
            'example-file',
            'example-public',
            'example-req',
            (
                upload.PresignedPart(1, 'https://example.com/part-1'),
                upload.PresignedPart(2, 'https://example.com/part-2'),
            ),
            self.policy,
        )

    async def second_upload(self, url, init, digest):
        self.events.append(('second', await digest))
        return upload.SecondUpload(
            'example-file', True, 'https://example.com/v'
        )

    async def query(self, url, file_id):
        self.events.append(('query', file_id))
        return upload.VideoQuery(
            status=self.status,
            play_url='https://example.com/v',
            has_music_risk=False,
            operate_security_status='approved',
        )


def adapter_for(wire):
    async def put(url, data):
        wire.events.append(('put', url, data))
        return upload.PutReceipt(200)

    async def finalize(url, init, parts):
        wire.events.append(('finalize', len(parts)))

    return video_channel.DirectVideoAdapter(
        endpoints=upload.VideoEndpointConfig(
            init_url='https://example.com/init',
            second_upload_url='https://example.com/second',
            query_url='https://example.com/query',
            finalize_url='https://example.com/finalize',
            slice_origins=frozenset({'https://example.com'}),
        ),
        wire=wire,
        put=put,
        finalize=finalize,
        status_mapping=upload.VideoStatusMapping(
            {'done': upload.VideoState.READY}, {'approved': 'approved'}
        ),
        video_id_for_result=lambda result: '900000000001',
        max_polls=2,
        interval=0,
    )


@pytest.mark.parametrize('second_hit', [False, True])
async def test_direct_adapter_runs_engine_and_returns_verified_video_identity(
    tmp_path, second_hit
):
    path = tmp_path / 'merged-video.mp4'
    path.write_bytes(b'abcdef')
    wire = Wire(second_hit=second_hit)
    result = await video_channel.upload_direct_video(path, adapter_for(wire))
    assert result.video_id == '900000000001'
    assert result.upload.state == upload.VideoState.READY
    assert result.upload.second_upload_hit is second_hit
    puts = [event for event in wire.events if event[0] == 'put']
    if second_hit:
        assert puts == []
        assert wire.events[1] == ('second', 'e80b5017098950fc58aad83c8c14978e')
    else:
        assert [event[2] for event in puts] == [b'abc', b'def']
        assert ('finalize', 2) in wire.events


async def test_unmapped_status_never_becomes_bindable(tmp_path):
    path = tmp_path / 'merged-video.mp4'
    path.write_bytes(b'abcdef')
    with pytest.raises(VideoStudioError) as caught:
        await video_channel.upload_direct_video(
            path, adapter_for(Wire(status='undocumented'))
        )
    assert caught.value.code == 'DIRECT_VIDEO_UPLOAD_FAILED'
    assert caught.value.detail_extra['upload_state'] == 'unknown'


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_HOME', str(tmp_path))
    monkeypatch.delenv('VIDEO_STUDIO_DIR', raising=False)
    monkeypatch.setattr(
        qianniu_video_writeback,
        'probe_media_sync',
        lambda _path: MediaMetadataOut(
            width=720,
            height=720,
            duration=6,
            size_bytes=6,
        ),
    )
    project = storage.create_project_sync(
        CreateProjectRequest(
            title='widget-006',
            product_name='widget-006',
            store_id='example-store',
            item_id='100000000001',
        )
    )
    rel_path = 'stage7/merged-video.mp4'
    path = storage.project_dir(project.id) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'abcdef')
    storage.update_project_sync(
        project.id,
        lambda p: p.model_copy(
            update={
                'video': p.video.model_copy(update={'rel_path': rel_path}),
            }
        ),
    )
    return project.id


class ItemTransport:
    def __init__(self):
        self.events = []

    async def read_item_video_state(self, item_id):
        self.events.append('read')
        return QianniuVideoItemSnapshot(item_id=item_id)

    async def upload_and_bind_video(self, item_id, path, *, before):
        self.events.append('page_upload')
        return VideoBindReceipt(staged_video_id='900000000001')

    async def submit_item_edit(self, item_id):
        self.events.append('submit')
        return VideoSubmitReceipt(submitted=True)

    async def readback_verify(self, item_id, *, before, bind_receipt):
        self.events.append('readback')
        return VideoReadbackResult(
            matched=True,
            observed_video_ids=('900000000001',),
            new_video_ids=('900000000001',),
        )


async def test_default_channel_keeps_existing_page_sequence(prepared):
    await confirm_output_for_project(
        prepared,
        ConfirmOutputRequest(
            confirm_video=True,
            confirm_draft=False,
        ),
    )
    transport = ItemTransport()
    result = await qianniu_video_writeback.writeback_project_video(
        prepared,
        PublishVideoRequest(),
        transport=transport,
    )
    assert result.writeback.status == 'succeeded'
    assert transport.events == ['read', 'page_upload', 'submit', 'readback']


async def test_direct_failure_is_persisted_without_page_fallback(
    prepared, monkeypatch
):
    await confirm_output_for_project(
        prepared,
        ConfirmOutputRequest(
            confirm_video=True,
            confirm_draft=False,
        ),
    )
    transport = ItemTransport()

    def forbidden_page(*_args):
        pytest.fail('direct failure must not fall back to page upload')

    def direct_factory(*_args):
        raise VideoStudioError(
            'DIRECT_VIDEO_UNCONFIGURED', '直连协议未验证', status_code=503
        )

    store = SimpleNamespace(
        id='example-store',
        platforms='["taobao"]',
        platform_countries='{"taobao":["CN"]}',
    )

    class Db:
        async def get(self, _model, _id):
            return store

    monkeypatch.setattr(
        qianniu_video_writeback,
        'default_direct_video_transport_factory',
        direct_factory,
    )
    with pytest.raises(VideoStudioError) as caught:
        await qianniu_video_writeback.writeback_project_video(
            prepared,
            PublishVideoRequest(),
            db=Db(),
            upload_channel='direct',
            transport_factory=forbidden_page,
        )
    assert caught.value.code == 'DIRECT_VIDEO_UNCONFIGURED'
    state = storage.get_project_sync(prepared).writeback
    assert state.status == 'failed'
    assert state.error_code == 'DIRECT_VIDEO_UNCONFIGURED'
    assert transport.events == []


async def test_direct_transport_reuses_binding_and_calls_engine(tmp_path):
    path = tmp_path / 'merged-video.mp4'
    path.write_bytes(b'abcdef')
    wire = Wire()

    @asynccontextmanager
    async def factory(_store, _manager):
        yield adapter_for(wire)

    transport = video_channel.DirectQianniuVideoTransport(
        SimpleNamespace(id='example-store'),
        None,
        adapter_factory=factory,
    )
    async with transport:
        await transport._attach_video_file(None, None, path)
        assert transport.uploaded_video_id == '900000000001'
    assert [event[0] for event in wire.events] == [
        'init',
        'put',
        'put',
        'finalize',
        'query',
    ]


def test_missing_adapter_fails_explicitly():
    with pytest.raises(VideoStudioError) as caught:
        video_channel.default_direct_video_transport_factory(
            SimpleNamespace(id='example-store'),
            None,
        )
    assert caught.value.code == 'DIRECT_VIDEO_UNCONFIGURED'


class Browser:
    def __init__(self, wire, *, staged_id='900000000001'):
        self.wire = wire
        self.staged_id = staged_id
        self.events = []
        self.selected = False
        self.dialog = False
        self.staged = []
        self.committed = []
        self.page = self
        self.keyboard = self
        self.frames = [self.frame()]
        self.url = 'https://example.com/edit'

    def frame(self):
        browser = self

        class Frame:
            url = 'https://sucai.wangpu.taobao.com/videoSelector.htm'

            async def wait_for_load_state(self, *_args, **_kwargs):
                pass

            async def evaluate(self, script):
                if script == spec.CHECK_FRAME_STATE_JS:
                    return {}
                assert script == spec.READ_VIDEO_CARDS_JS
                if any(event[0] == 'query' for event in browser.wire.events):
                    return [
                        {
                            'index': 0,
                            'title': 'merged-video',
                            'text': 'merged-video ID: 900000000001',
                        }
                    ]
                return []

            def locator(self, selector):
                assert selector in (
                    spec.VIDEO_SEARCH_INPUT_SELECTOR,
                    spec.VIDEO_CARD_SELECTOR,
                    spec.CONFIRM_UPLOAD_BTN_SELECTOR,
                ), 'page file upload must never be used by direct transport'
                return Locator(browser, selector)

        return Frame()

    async def open_page(self, url):
        self.url = url
        self.staged = list(self.committed)
        self.events.append('open')

    async def wait_for_selector(self, *_args, **_kwargs):
        pass

    async def press(self, _key):
        pass

    def locator(self, selector):
        return Locator(self, selector)

    def get_by_text(self, text):
        return Locator(self, text)

    async def evaluate(self, script):
        if script == spec.CHECK_FRAME_STATE_JS:
            return {}
        if script == spec.PREP_SUBMIT_JS:
            return {'found': True}
        assert script == spec.READ_AUCTION_VIDEOS_JS
        return {
            'foundField': True,
            'filledSlots': len(self.staged),
            'emptySlots': 5 - len(self.staged),
            'maxItems': 5,
            'videos': [{'videoId': vid} for vid in self.staged],
        }


class Locator:
    def __init__(self, browser, selector):
        self.browser = browser
        self.selector = selector
        self.first = self.last = self

    def nth(self, _index):
        return self

    async def count(self):
        return int(self.selector != spec.SMART_CUT_SKIP_TEXT)

    async def wait_for(self, *, state, **_kwargs):
        if state == 'hidden':
            assert self.browser.dialog is False

    async def scroll_into_view_if_needed(self, **_kwargs):
        pass

    async def fill(self, value):
        assert self.selector == spec.VIDEO_SEARCH_INPUT_SELECTOR
        assert value == '900000000001'
        self.browser.events.append('search_exact_video_id')

    async def press(self, key):
        assert key == 'Enter'

    async def inner_text(self):
        return '确认上传(1)'

    async def is_disabled(self):
        return False

    async def click(self, **_kwargs):
        browser = self.browser
        if self.selector == spec.EMPTY_VIDEO_SLOT_SELECTOR:
            browser.dialog = True
        elif self.selector == spec.VIDEO_CARD_SELECTOR:
            browser.selected = True
        elif self.selector == spec.CONFIRM_UPLOAD_BTN_SELECTOR:
            assert browser.selected
            browser.staged.append(browser.staged_id)
            browser.dialog = False
            browser.events.append('bind')
        elif self.selector == spec.SUBMIT_ITEM_BTN_SELECTOR:
            browser.committed = list(browser.staged)
            browser.url = (
                'https://example.com/success.htm?primaryId=100000000001'
            )
            browser.events.append('submit')
        else:
            raise AssertionError(f'Unexpected selector: {self.selector}')


@pytest.mark.parametrize('staged_id', ['900000000001', '900000000002'])
async def test_full_direct_flow_binds_exact_id_then_submits_and_reads_back(
    prepared, monkeypatch, staged_id
):
    await confirm_output_for_project(
        prepared,
        ConfirmOutputRequest(
            confirm_video=True,
            confirm_draft=False,
        ),
    )
    wire = Wire()
    browser = Browser(wire, staged_id=staged_id)

    @asynccontextmanager
    async def adapter_factory(_store, _manager):
        yield adapter_for(wire)

    store = SimpleNamespace(
        id='example-store',
        platforms='["taobao"]',
        platform_countries='{"taobao":["CN"]}',
    )

    class Db:
        async def get(self, _model, _id):
            return store

        async def execute(self, _statement):
            return SimpleNamespace(scalar_one_or_none=lambda: None)

        async def commit(self):
            return None

    def direct_factory(store, manager):
        transport = video_channel.DirectQianniuVideoTransport(
            store,
            manager,
            adapter_factory=adapter_factory,
        )
        transport._opened = SimpleNamespace(driver=browser)
        return transport

    monkeypatch.setattr(
        qianniu_video_writeback,
        'default_direct_video_transport_factory',
        direct_factory,
    )
    if staged_id == '900000000001':
        result = await qianniu_video_writeback.writeback_project_video(
            prepared,
            PublishVideoRequest(),
            db=Db(),
            upload_channel='direct',
        )
        assert result.writeback.readback_verified is True
        assert result.writeback.video_id == '900000000001'
        assert browser.committed == ['900000000001']
        assert browser.events == [
            'open',
            'search_exact_video_id',
            'bind',
            'submit',
            'open',
        ]
    else:
        with pytest.raises(VideoStudioError) as caught:
            await qianniu_video_writeback.writeback_project_video(
                prepared,
                PublishVideoRequest(),
                db=Db(),
                upload_channel='direct',
            )
        assert caught.value.code == 'DIRECT_VIDEO_BIND_MISMATCH'
        assert browser.committed == []
        assert 'submit' not in browser.events
    assert [event[0] for event in wire.events] == [
        'init',
        'put',
        'put',
        'finalize',
        'query',
    ]


async def test_invalid_channel_cannot_silently_choose_page(prepared):
    with pytest.raises(VideoStudioError) as caught:
        await qianniu_video_writeback.writeback_project_video(
            prepared,
            PublishVideoRequest(),
            upload_channel='typo',
        )
    assert caught.value.code == 'INVALID_UPLOAD_CHANNEL'
