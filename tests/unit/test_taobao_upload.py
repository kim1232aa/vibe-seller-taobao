"""Offline contracts for the Taobao publish runtime."""

import asyncio
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default
from random import Random
import types

import aiohttp
import pytest

from app.taobao_publish import (
    submit_contract as submit,
    upload,
    video_upload as video,
)

pytestmark = pytest.mark.unit


class _Sink:
    def __init__(self):
        self.body = bytearray()

    async def write(self, data):
        self.body.extend(data)


class _ImageResponse:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def read(self):
        return b'opaque-provider-result'


class _ImageSession:
    def __init__(self, events, *, interrupted=False):
        self.events = events
        self.interrupted = interrupted
        self.form = None

    def post(self, url, *, data, allow_redirects):
        self.events.append(('post', url, allow_redirects))
        if self.interrupted:
            raise TimeoutError('response lost')
        self.form = data
        return _ImageResponse()


class _ImageWire:
    def __init__(self, events, *, rejected=(), url=None, fields=None):
        self.events = events
        self.rejected = rejected
        self.url = url or 'https://upload.example.test/prepared'
        self.fields = {'code': 'opaque', 'folderid': 12, **(fields or {})}

    async def prepare(self, route, url, request):
        self.events.append(('prepare', route, url, request.picture_type))
        if route in self.rejected:
            raise upload.ImageRouteRejected()
        return upload.PreparedImageUpload(
            self.url, 'bytes-from-prepare', self.fields
        )

    async def parse_result(self, route, response, request):
        self.events.append((
            'parse',
            route,
            await response.read(),
            request.item_id,
        ))
        return ('/picture-space/a', '/picture-space/b')


def _image_request():
    return upload.ImageUploadRequest(
        files=(
            upload.ImageFile('a.jpg', b'\x00\xffa', 'image/jpeg'),
            upload.ImageFile('b.jpg', b'\x00\xffb', 'image/jpeg'),
        ),
        picture_type='pc_desc',
        pic_upload_path='12',
        item_id='item-example',
    )


def _image_endpoints(routes):
    return upload.ImageEndpointConfig({
        route: upload.ImageEndpoint(
            f'https://prepare.example.test/configured/{route.value}',
            frozenset({'https://upload.example.test'}),
        )
        for route in routes
    })


@pytest.mark.parametrize(
    'name, value',
    [
        ('REGULAR', 1),
        ('BATCH', 2),
        ('MEDIA', 3),
        ('WANGPU_DECORATION', 4),
    ],
)
def test_explicit_image_route_matches_copy_enum(name, value):
    route = upload.ImageRoute[name]
    assert route.value == value
    assert upload.route_order(route, rng=Random(0)) == (route,)


def test_default_endpoints_cover_only_evidenced_routes():
    endpoints = upload.default_endpoints().routes

    assert set(endpoints) == {
        upload.ImageRoute.REGULAR,
        upload.ImageRoute.WANGPU_DECORATION,
    }
    for endpoint in endpoints.values():
        assert upload.http_origin(endpoint.prepare_url)
        assert endpoint.upload_origins
        assert upload.http_origin(endpoint.prepare_url)[1] in {
            upload.http_origin(origin)[1] for origin in endpoint.upload_origins
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'route', [upload.ImageRoute.BATCH, upload.ImageRoute.MEDIA]
)
async def test_default_endpoints_leave_unrecovered_routes_unconfigured(route):
    events = []
    with pytest.raises(upload.ImageUploadError) as error:
        await upload.upload_images(
            _image_request(),
            endpoints=upload.default_endpoints(),
            wire=_ImageWire(events),
            session=_ImageSession(events),
            route=route,
        )

    assert [attempt.stage for attempt in error.value.attempts] == [
        upload.ImageStage.CONFIGURE
    ]
    assert events == []


@pytest.mark.asyncio
async def test_image_prepare_post_parse_preserves_batch_and_item_binding():
    route = upload.ImageRoute.BATCH
    events = []
    session = _ImageSession(events)
    result = await upload.upload_images(
        _image_request(),
        endpoints=_image_endpoints([route]),
        wire=_ImageWire(events),
        session=session,
        route=route,
    )
    assert events == [
        (
            'prepare',
            route,
            'https://prepare.example.test/configured/2',
            'pc_desc',
        ),
        ('post', 'https://upload.example.test/prepared', False),
        ('parse', route, b'opaque-provider-result', 'item-example'),
    ]
    writer = session.form()
    sink = _Sink()
    await writer.write(sink)
    message = BytesParser(policy=default).parsebytes(
        f'Content-Type: {writer.headers["Content-Type"]}\r\n\r\n'.encode()
        + bytes(sink.body),
    )
    assert [
        (
            part.get_param('name', header='content-disposition'),
            part.get_filename(),
            part.get_payload(decode=True),
        )
        for part in message.iter_parts()
    ] == [
        ('code', None, b'opaque'),
        ('folderid', None, b'12'),
        ('item_id', None, b'item-example'),
        ('bytes-from-prepare', 'a.jpg', b'\x00\xffa'),
        ('bytes-from-prepare', 'b.jpg', b'\x00\xffb'),
    ]
    assert result.value == ('/picture-space/a', '/picture-space/b')
    assert [(a.route, a.stage, a.error) for a in result.attempts] == [
        (route, upload.ImageStage.COMPLETE, None),
    ]


@pytest.mark.asyncio
async def test_random_image_route_falls_back_without_repeating():
    media, regular, batch, wangpu = (
        upload.ImageRoute.MEDIA,
        upload.ImageRoute.REGULAR,
        upload.ImageRoute.BATCH,
        upload.ImageRoute.WANGPU_DECORATION,
    )
    events = []
    result = await upload.upload_images(
        _image_request(),
        endpoints=_image_endpoints([media, batch, wangpu]),
        wire=_ImageWire(events, rejected=(media, batch)),
        session=_ImageSession(events),
        rng=Random(0),
    )
    assert [(a.route, a.stage) for a in result.attempts] == [
        (media, upload.ImageStage.PREPARE),
        (regular, upload.ImageStage.CONFIGURE),
        (batch, upload.ImageStage.PREPARE),
        (wangpu, upload.ImageStage.COMPLETE),
    ]
    assert [event[0] for event in events] == [
        'prepare',
        'prepare',
        'prepare',
        'post',
        'parse',
    ]


@pytest.mark.asyncio
async def test_no_configured_image_endpoint_does_not_call_transport():
    events = []
    with pytest.raises(upload.ImageUploadError, match='configure') as error:
        await upload.upload_images(
            _image_request(),
            endpoints=upload.ImageEndpointConfig(),
            wire=_ImageWire(events),
            session=_ImageSession(events),
            route=upload.ImageRoute.WANGPU_DECORATION,
        )
    assert events == []
    assert [a.route for a in error.value.attempts] == [
        upload.ImageRoute.WANGPU_DECORATION,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'prepared',
    [
        {'url': 'https://outside.example.test/untrusted'},
        {'fields': {'item_id': 'wrong-item'}},
        {'fields': {'folderid': 99}},
    ],
)
async def test_invalid_preparation_never_posts_image_bytes(prepared):
    route = upload.ImageRoute.REGULAR
    events = []
    with pytest.raises(upload.ImageUploadError) as error:
        await upload.upload_images(
            _image_request(),
            endpoints=_image_endpoints([route]),
            wire=_ImageWire(events, **prepared),
            session=_ImageSession(events),
            route=route,
        )
    assert error.value.attempts[-1].stage == upload.ImageStage.PREPARE
    assert [event[0] for event in events] == ['prepare']


@pytest.mark.asyncio
async def test_indeterminate_multipart_post_does_not_fall_back():
    events = []
    with pytest.raises(upload.ImageUploadError) as error:
        await upload.upload_images(
            _image_request(),
            endpoints=_image_endpoints([
                upload.ImageRoute.MEDIA,
                upload.ImageRoute.REGULAR,
            ]),
            wire=_ImageWire(events),
            session=_ImageSession(events, interrupted=True),
            rng=Random(0),
        )
    assert [a.stage for a in error.value.attempts] == [
        upload.ImageStage.MULTIPART
    ]
    assert [event[0] for event in events] == ['prepare', 'post']


@dataclass(frozen=True)
class _Policy:
    slice_size: int = 4
    slice_num: int = 3
    concurrent_slice_num: int = 2
    slice_retry_count: int = 1
    support_second_transfer: bool = False
    syn_compute_md5: bool = False


_VIDEO_ENDPOINTS = 'https://control.example.test'


class _VideoWire:
    def __init__(self, *, policy=_Policy(), second=None, queries=()):
        self.policy, self.second, self.queries = policy, second, iter(queries)
        self.events = []

    async def init(self, url, source):
        self.events.append(('init', url, source.name, source.size))
        return video.VideoInit(
            'upload-example',
            'file-example',
            'public-example',
            'request-example',
            tuple(
                video.PresignedPart(
                    n, f'https://parts.example.test/{n}?opaque=x'
                )
                for n in (2, 0, 1)
            ),
            self.policy,
        )

    async def second_upload(self, url, init, digest):
        self.events.append((
            'second',
            url,
            init.file_id,
            digest.done(),
            await digest,
        ))
        return self.second

    async def query(self, url, file_id):
        self.events.append(('query', url, file_id))
        return next(self.queries)

    async def finalize(self, url, init, parts):
        self.events.append((
            'finalize',
            url,
            init.upload_id,
            tuple(
                (part.part_number, dict(part.receipt.headers)['ETag'])
                for part in parts
            ),
        ))


class _PutResponse(_ImageResponse):
    def __init__(self, status, headers):
        self.status = status
        self.headers = headers


class _PartSession:
    auth = None
    headers = {}
    trust_env = False

    def __init__(self, *, parallel=False, statuses=None):
        self.cookie_jar = aiohttp.DummyCookieJar()
        self.calls = []
        self.statuses = statuses or {}
        self.parallel = parallel
        self.active = 0
        self.peak = 0
        self.started = asyncio.Event()

    def put(self, url, *, data, allow_redirects, raise_for_status):
        self.calls.append((url, bytes(data), allow_redirects, raise_for_status))
        statuses = self.statuses.get(bytes(data), [])
        return _PartContext(self, statuses.pop(0) if statuses else 200)


class _PartContext(_PutResponse):
    def __init__(self, session, status):
        super().__init__(status, {'ETag': f'etag-{len(session.calls)}'})
        self.session = session

    async def __aenter__(self):
        self.session.active += 1
        self.session.peak = max(self.session.active, self.session.peak)
        if self.session.active == 2:
            self.session.started.set()
        if self.session.parallel:
            await self.session.started.wait()
        return self

    async def __aexit__(self, *_args):
        self.session.active -= 1
        return False


def _video_endpoints():
    return video.VideoEndpointConfig(
        init_url=f'{_VIDEO_ENDPOINTS}/init',
        second_upload_url=f'{_VIDEO_ENDPOINTS}/second',
        query_url=f'{_VIDEO_ENDPOINTS}/query',
        finalize_url=f'{_VIDEO_ENDPOINTS}/finalize',
        slice_origins=frozenset({'https://parts.example.test'}),
    )


def _video_status_mapping():
    return video.VideoStatusMapping(
        {
            'coded-pending': video.VideoState.PENDING,
            'coded-working': video.VideoState.PROCESSING,
            'coded-ready': video.VideoState.READY,
            'coded-failed': video.VideoState.FAILED,
        },
        {
            'approved-test': 'approved',
            'review-test': 'pending',
            'rejected-test': 'rejected',
        },
    )


@pytest.fixture
def video_file(tmp_path):
    path = tmp_path / 'example.mp4'
    path.write_bytes(b'abcdefghij')
    return path


@pytest.mark.asyncio
async def test_slices_follow_part_numbers_and_bound_concurrency_and_retries(
    video_file,
):
    wire = _VideoWire(
        queries=(
            video.VideoQuery(
                'coded-ready',
                'play-example',
                'snapshot-example',
                0.75,
                False,
                'approved-test',
            ),
        )
    )
    session = _PartSession(parallel=True, statuses={b'abcd': [502]})
    result = await asyncio.wait_for(
        video.upload_video(
            video_file,
            endpoints=_video_endpoints(),
            wire=wire,
            put=video.AiohttpSlicePut(session, url_for_put=lambda url: url),
            status_mapping=_video_status_mapping(),
            finalize=wire.finalize,
        ),
        5,
    )
    assert session.peak == 2
    assert sorted(session.calls) == [
        ('https://parts.example.test/0?opaque=x', b'abcd', False, False),
        ('https://parts.example.test/0?opaque=x', b'abcd', False, False),
        ('https://parts.example.test/1?opaque=x', b'efgh', False, False),
        ('https://parts.example.test/2?opaque=x', b'ij', False, False),
    ]
    assert [
        (a.part_number, a.attempt, a.status_code) for a in result.attempts
    ] == [
        (0, 1, 502),
        (0, 2, 200),
        (1, 1, 200),
        (2, 1, 200),
    ]
    assert [e[0] for e in wire.events] == ['init', 'finalize', 'query']
    assert [n for n, _ in wire.events[1][3]] == [0, 1, 2]
    assert all(etag.startswith('etag-') for _, etag in wire.events[1][3])
    assert result.state == video.VideoState.READY
    assert result.query.play_url == 'play-example'
    assert result.query.snapshot == 'snapshot-example'
    assert result.query.aspect_ratio == 0.75
    assert result.query.has_music_risk is False
    assert result.query.operate_security_status == 'approved-test'


@pytest.mark.parametrize('synchronous', [False, True])
@pytest.mark.asyncio
async def test_second_upload_checks_md5_before_put_and_still_polls(
    video_file, synchronous
):
    wire = _VideoWire(
        policy=_Policy(
            support_second_transfer=True, syn_compute_md5=synchronous
        ),
        second=video.SecondUpload('deduped-file', True, 'oss-example'),
        queries=(
            video.VideoQuery(
                'coded-ready',
                'play-example',
                has_music_risk=False,
                operate_security_status='approved-test',
            ),
        ),
    )
    session = _PartSession()
    result = await video.upload_video(
        video_file,
        endpoints=_video_endpoints(),
        wire=wire,
        put=video.AiohttpSlicePut(session, url_for_put=lambda url: url),
        status_mapping=_video_status_mapping(),
        finalize=wire.finalize,
    )
    assert wire.events == [
        ('init', f'{_VIDEO_ENDPOINTS}/init', 'example.mp4', 10),
        (
            'second',
            f'{_VIDEO_ENDPOINTS}/second',
            'file-example',
            synchronous,
            'a925576942e94b2ef57a066101b48876',
        ),
        ('query', f'{_VIDEO_ENDPOINTS}/query', 'deduped-file'),
    ]
    assert session.calls == []
    assert result.second_upload_hit and result.oss_url == 'oss-example'
    assert result.state == video.VideoState.READY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('statuses', 'already', 'state', 'attempt_codes'),
    [
        ({}, False, 'awaiting_finalize', [200, 200, 200]),
        ({b'abcd': [502, 502]}, False, 'slice_failed', [502, 502]),
        ({b'abcd': [409]}, True, 'already_uploaded', [409]),
    ],
)
async def test_no_query_or_success_before_finalization(
    video_file, statuses, already, state, attempt_codes
):
    wire = _VideoWire(policy=_Policy(concurrent_slice_num=1))
    session = _PartSession(statuses=statuses)

    async def is_already_uploaded(response):
        return already and response.status == 409

    result = await video.upload_video(
        video_file,
        endpoints=_video_endpoints(),
        wire=wire,
        put=video.AiohttpSlicePut(
            session,
            url_for_put=lambda url: url,
            is_already_uploaded=is_already_uploaded,
        ),
        status_mapping=_video_status_mapping(),
    )
    assert result.state == state
    assert [a.status_code for a in result.attempts] == attempt_codes
    assert [e[0] for e in wire.events] == ['init']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('last', 'state'),
    [
        (
            video.VideoQuery('coded-ready', 'play', has_music_risk=True),
            'rejected',
        ),
        (
            video.VideoQuery(
                'coded-ready',
                'play',
                has_music_risk=False,
                operate_security_status='rejected-test',
            ),
            'rejected',
        ),
        (video.VideoQuery('unmapped'), 'unknown'),
        (
            video.VideoQuery(
                'coded-ready',
                'play',
                has_music_risk=None,
                operate_security_status='approved-test',
            ),
            'unknown',
        ),
        (video.VideoQuery('coded-failed'), 'failed'),
        (
            video.VideoQuery(
                'coded-ready',
                'play',
                has_music_risk=False,
                operate_security_status='review-test',
            ),
            'poll_limit',
        ),
    ],
)
async def test_video_poll_waits_only_between_nonterminal_states(last, state):
    wire = _VideoWire(queries=(video.VideoQuery('coded-pending'), last))
    delays = []

    async def wait(delay):
        delays.append(delay)

    result = await video.poll_video(
        'file-example',
        endpoint=f'{_VIDEO_ENDPOINTS}/query',
        wire=wire,
        status_mapping=_video_status_mapping(),
        max_polls=2,
        interval=3,
        wait=wait,
    )
    assert result.state == state
    assert [p.state for p in result.polls] == [
        video.VideoState.PENDING,
        'processing' if state == 'poll_limit' else state,
    ]
    assert result.query == last
    assert delays == [3]


@pytest.mark.asyncio
async def test_video_rejects_inconsistent_policy_before_put(video_file):
    wire = _VideoWire(policy=_Policy(slice_num=4))
    session = _PartSession()
    with pytest.raises(ValueError, match='slice_num'):
        await video.upload_video(
            video_file,
            endpoints=_video_endpoints(),
            wire=wire,
            put=video.AiohttpSlicePut(session, url_for_put=lambda url: url),
            status_mapping=_video_status_mapping(),
        )
    assert session.calls == []


class _FakeLedger:
    """Structural M6 ledger: only the confirmed surface, and no import."""

    def __init__(self, plan_state='DESC_REWRITTEN', ok=True):
        self.state = 'DRAFT'
        self.item_new_id = None
        self.ok = ok
        self.plan_state = plan_state
        self.calls = []

    def precheck(self, draft):
        self.calls.append(('precheck', self.state))
        return types.SimpleNamespace(ok=self.ok)

    def record_item_created(self, item_new_id):
        self.calls.append(('created', item_new_id))
        self.state, self.item_new_id = 'ITEM_CREATED', item_new_id

    def plan_descriptions(self, request):
        self.calls.append(('plan', request['item_new_id']))
        return types.SimpleNamespace(state=self.plan_state)

    def mark_desc_backfill_needed(self):
        self.calls.append(('backfill-needed', self.state))
        self.state = 'NEEDS_DESC_BACKFILL'

    def mark_published(self):
        self.calls.append(('published', self.state))
        self.state = 'PUBLISHED'


class _FakeAdapter:
    def __init__(self, *, add_result='item-77', completed=None, edit_ok=True):
        self.add_result = add_result
        self.completed = completed or {'item_new_id': 'item-77', 'urls': {}}
        self.edit_ok = edit_ok
        self.calls = []

    async def goods_add(self, draft, headers):
        self.calls.append(('add', draft, headers.channel))
        return self.add_result

    async def upload_descriptions(self, item_new_id, desc_request):
        self.calls.append(('upload', item_new_id, dict(desc_request)))
        return self.completed

    async def goods_edit(self, draft, item_new_id, headers, plan):
        self.calls.append(('edit', item_new_id, headers.channel, plan))
        return (
            None
            if self.edit_ok
            else submit.RecoverableGate(
                submit.GateCode.HEADER_UNAVAILABLE,
                phase=submit.SubmitPhase.GOODS_EDIT,
            )
        )


def _contract(resolver=None):
    async def acquire(phase, draft):
        return submit.SubmitHeaders(channel=submit.SubmitChannel.TAOBAO_PLUGIN)

    return submit.SubmitGateContract(
        submit.SubmitChannel.TAOBAO_PLUGIN,
        acquire,
        resolver,
    )


def _desc_request():
    return {
        'item_new_id': 'item-77',
        'source_url': 'https://img.example.test/x',
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('edit_ok', 'want', 'want_state'),
    [
        (
            True,
            [
                ('precheck', 'DRAFT'),
                ('created', 'item-77'),
                ('plan', 'item-77'),
                ('published', 'ITEM_CREATED'),
            ],
            submit.LiteralishState.PUBLISHED,
        ),
        (
            False,
            [
                ('precheck', 'DRAFT'),
                ('created', 'item-77'),
                ('plan', 'item-77'),
                ('backfill-needed', 'ITEM_CREATED'),
            ],
            submit.LiteralishState.NEEDS_DESC_BACKFILL,
        ),
    ],
)
async def test_two_phase_submission_walks_the_ledger(edit_ok, want, want_state):
    ledger, adapter = _FakeLedger(), _FakeAdapter(edit_ok=edit_ok)
    outcome = await submit.submit_draft(
        'draft',
        ledger=ledger,
        contract=_contract(),
        adapter=adapter,
        desc_request=_desc_request(),
    )
    assert ledger.calls == want
    # Each authorized transport ran exactly once: no duplicate submissions.
    assert [call[0] for call in adapter.calls] == ['add', 'upload', 'edit']
    assert adapter.calls[0] == (
        'add',
        'draft',
        submit.SubmitChannel.TAOBAO_PLUGIN,
    )
    assert outcome.state == want_state and outcome.item_new_id == 'item-77'


@pytest.mark.asyncio
async def test_goods_add_gate_records_no_creation_and_surfaces_the_gate():
    gate = submit.RecoverableGate(
        submit.GateCode.HEADER_UNAVAILABLE,
        phase=submit.SubmitPhase.GOODS_ADD,
    )
    seen = []
    ledger, adapter = _FakeLedger(), _FakeAdapter(add_result=gate)
    outcome = await submit.submit_draft(
        'draft',
        ledger=ledger,
        contract=_contract(),
        adapter=adapter,
        desc_request=_desc_request(),
        on_gate=lambda g: seen.append(g) or asyncio.sleep(0),
    )
    assert ledger.calls == [('precheck', 'DRAFT')]
    assert ledger.item_new_id is None
    assert [call[0] for call in adapter.calls] == ['add']
    assert [g.code for g in seen] == [submit.GateCode.HEADER_UNAVAILABLE]
    assert outcome.state == submit.LiteralishState.DRAFT
    assert outcome.gates == (gate,)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('side', 'resolver', 'want'),
    [
        ('none', None, submit.GateResolution.HUMAN_REQUIRED),
        ('declined', lambda: False, submit.GateResolution.HUMAN_REQUIRED),
        ('resolved', lambda: True, submit.GateResolution.RESOLVED),
    ],
)
async def test_slider_gate_is_a_resolvable_state(side, resolver, want):
    resolver_coro = (
        None
        if resolver is None
        else lambda: asyncio.sleep(0, result=resolver())
    )
    contract = _contract(resolver_coro)
    gate = submit.RecoverableGate(
        submit.GateCode.SLIDER_REQUIRED, phase='goods_add'
    )
    resolution, returned = await contract.resolve_slider(gate)
    assert (resolution, returned is gate) == (want, True)


@pytest.mark.asyncio
async def test_rate_limit_gate_uses_the_callers_limit_marker():
    marker = '发布异常,页面无法访问'
    page = f'<html>前缀 {marker} 后缀</html>'
    assert submit.check_is_publish_page_limit(page, limited_marker=marker)
    assert not submit.check_is_publish_page_limit(
        '正常页面', limited_marker=marker
    )
    assert submit.rate_limited(page).page_html == page


@pytest.mark.asyncio
async def test_missing_header_and_x5_state_are_typed_gates():
    contract = submit.SubmitGateContract(
        submit.SubmitChannel.TAOBAO_PLUGIN,
        lambda phase, draft: asyncio.sleep(0, result=None),
    )
    gate = await contract.headers_for(submit.SubmitPhase.GOODS_ADD, 'draft')
    assert gate.code == submit.GateCode.HEADER_UNAVAILABLE
    assert gate.detail == 'ErrGetHeader' and gate.phase == 'goods_add'
    assert submit.x5_token_state(None) == submit.X5TokenState.REQUIRED
