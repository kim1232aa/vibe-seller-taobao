"""Offline Taobao publish-domain and in-task tool contracts."""

import json

from pydantic import ValidationError
import pytest

from app import mcp_server
from app.mcp_tool_schemas import TOOLS
from app.taobao_publish import media_probe, models, pipeline

pytestmark = pytest.mark.unit


def _pic(kind='main_1_1', name='cover', pixel='800x800', **values):
    return {
        'picture_type': kind,
        'picture_path': f'/{name}.jpg',
        'pixel': pixel,
        **values,
    }


def _draft(**main_images):
    return models.PublishDraft.model_validate({
        'main_images': {'main_1_1': [_pic()], **main_images},
    })


def _codes(issues):
    return {issue.code for issue in issues}


def _prop(pid='1', dst_pid='10', **overrides):
    return {
        'pid': pid,
        'dst_pid': dst_pid,
        'is_match': True,
        'has_image': True,
        'values': [_value()],
        **overrides,
    }


def _value(vid='2', dst_vid='20', **overrides):
    return {'vid': vid, 'dst_vid': dst_vid, 'is_match': True, **overrides}


def _sku_report(*props):
    draft = models.PublishDraft.model_validate({
        'main_images': {'main_1_1': [_pic()]},
        'sku_props': props,
    })
    return pipeline.validate_publish(draft)


def test_picture_space_metadata_and_pixel_dimensions():
    picture = models.TaoSoftPic.model_validate(
        _pic(
            'main_3_4',
            pixel=' 750 X 1000 ',
            picture_id='pic-1',
            picture_category_id='folder-1',
            referenced=True,
        )
    )
    assert picture.picture_type is models.PictureType.MAIN_3_4
    assert picture.picture_path == '/cover.jpg'
    assert picture.dimensions == (750, 1000)
    assert picture.picture_category_id == 'folder-1'


@pytest.mark.parametrize(
    'values',
    [
        {'pixel': '0x200'},
        {'width': 800},
        {'width': 800, 'height': 600},
        {'picture_path': ' '},
    ],
)
def test_picture_rejects_invalid_or_conflicting_measurements(values):
    with pytest.raises(ValidationError):
        models.TaoSoftPic.model_validate(_pic(**values))


def test_main_image_order_is_explicit_and_never_changed():
    draft = _draft(
        main_1_1=[_pic(name='second'), _pic(name='first')],
        cover_1_1='/first.jpg',
    )
    report = pipeline.validate_publish(draft)
    assert not report.ok
    assert _codes(report.errors) == {'cover_out_of_order'}
    assert [p.picture_path for p in draft.main_images.main_1_1] == [
        '/second.jpg',
        '/first.jpg',
    ]


@pytest.mark.parametrize(
    ('slot', 'error'),
    [
        ({'main_1_1': []}, 'main_1_1_missing'),
        ({'main_1_1': [_pic(), _pic()]}, 'duplicate_main_image'),
        (
            {'main_1_1': [_pic('protected_foreign_main')]},
            'protected_main_image',
        ),
        (
            {'main_1_1': [_pic('protected_occupied_main')]},
            'protected_main_image',
        ),
        ({'is_three_four_image': True}, 'main_3_4_missing'),
        (
            {'main_3_4': [_pic('main_3_4', pixel='750x1000')]},
            'main_3_4_disabled',
        ),
        (
            {'is_three_four_image': True, 'main_3_4': [_pic('main_3_4')]},
            'square_in_main_3_4',
        ),
        (
            {
                'is_three_four_image': True,
                'main_3_4': [_pic('main_3_4', pixel='1000x750')],
            },
            'wrong_main_ratio',
        ),
        (
            {
                'is_three_four_image': True,
                'main_3_4': [_pic('pc_desc', pixel='750x1000')],
            },
            'wrong_main_type',
        ),
        (
            {
                'is_three_four_image': True,
                'main_3_4': [_pic('main_3_4', pixel=None)],
            },
            'main_dimensions_missing',
        ),
    ],
)
def test_precheck_blocks_invalid_main_image_slots(slot, error):
    report = pipeline.validate_publish(_draft(**slot))
    assert not report.ok
    assert error in _codes(report.errors)


def test_square_fallback_requires_opt_in_and_correct_slot_type():
    report = pipeline.validate_publish(
        _draft(
            is_three_four_image=True,
            allow_square_fallback=True,
            main_3_4=[_pic('main_3_4')],
        )
    )
    assert report.ok
    assert _codes(report.warnings) == {'square_fallback_used'}
    wrong_type = pipeline.validate_publish(
        _draft(
            is_three_four_image=True,
            allow_square_fallback=True,
            main_3_4=[_pic('main_1_1')],
        )
    )
    assert not wrong_type.ok
    assert 'wrong_main_type' in _codes(wrong_type.errors)


def test_enabled_3_4_slot_accepts_measured_portrait_image():
    report = pipeline.validate_publish(
        _draft(
            is_three_four_image=True,
            main_3_4=[_pic('main_3_4', name='portrait', pixel='750x1000')],
        )
    )
    assert report.ok
    assert not report.warnings


def test_sku_images_are_bound_to_a_vid_within_its_pid():
    red = _value(image=_pic('color', 'red'))
    report = _sku_report(
        _prop(values=[red, _value('3', '30')]),
        _prop('4', '40', has_image=False, values=[_value()]),
    )
    assert report.ok  # the same Vid and DstVid in different Pids are valid


@pytest.mark.parametrize(
    ('props', 'error'),
    [
        ([_prop(), _prop('1', '11')], 'duplicate_source_pid'),
        ([_prop(), _prop('4', '10')], 'destination_pid_conflict'),
        ([_prop(values=[_value(), _value('2', '30')])], 'source_vid_conflict'),
        (
            [
                _prop(
                    values=[
                        _value(image=_pic('color', 'red')),
                        _value('3', '20', image=_pic('color', 'blue')),
                    ]
                )
            ],
            'destination_vid_conflict',
        ),
        ([_prop(is_match=False)], 'unmatched_sku_prop'),
        ([_prop(dst_pid=None)], 'unmatched_sku_prop'),
        ([_prop(values=[_value(is_match=False)])], 'unmatched_sku_value'),
        ([_prop(values=[_value(dst_vid=None)])], 'unmatched_sku_value'),
        (
            [_prop(has_image=False, values=[_value(image=_pic('sku'))])],
            'sku_image_not_allowed',
        ),
        (
            [_prop(values=[_value(image=_pic('pc_desc'))])],
            'sku_image_wrong_type',
        ),
    ],
)
def test_precheck_reports_sku_mapping_conflicts(props, error):
    report = _sku_report(*props)
    assert not report.ok
    assert error in _codes(report.errors)


def test_video_policy_is_typed_without_transfer_side_effects():
    values = {
        'slice_size': 1048576,
        'slice_num': 3,
        'concurrent_slice_num': 2,
        'slice_retry_count': 0,
        'support_second_transfer': True,
    }
    assert models.VideoUploadPolicy(**values).support_second_transfer
    with pytest.raises(ValidationError):
        models.VideoUploadPolicy(**{**values, 'slice_size': 0})


@pytest.mark.parametrize(
    ('state', 'error'),
    [
        ({'has_music_risk': True}, 'video_music_risk'),
        ({'has_music_risk': None}, 'video_music_risk_unknown'),
        ({'operate_security_status': 'pending'}, 'video_security_not_approved'),
        (
            {'operate_security_status': 'rejected'},
            'video_security_not_approved',
        ),
        ({'operate_security_status': 'unknown'}, 'video_security_not_approved'),
        ({'status': 'processing'}, 'video_not_ready'),
        ({'status': 'unknown'}, 'video_not_ready'),
    ],
)
def test_video_gate_is_fail_closed(state, error):
    video = {
        'status': 'ready',
        'has_music_risk': False,
        'operate_security_status': 'approved',
        'aspect_ratio': 1.7778,
    }
    report = pipeline.validate_publish(_draft(video={**video, **state}))
    assert not report.ok
    assert error in _codes(report.errors)


def test_video_can_be_ready_without_matching_the_main_image_ratio():
    draft = _draft(
        video={
            'status': 'ready',
            'has_music_risk': False,
            'operate_security_status': 'approved',
            'aspect_ratio': 1.7778,
        }
    )
    assert pipeline.validate_publish(draft).ok
    assert draft.main_images.video.aspect_ratio == 1.7778


_OLD_PC = 'https://img.example.com/old.jpg?a=1&b=2'
_NEW_PC = 'https://img.example.com/pc.jpg?a=1&b=2'
_OLD_MOBILE = 'https://img.example.com/old-mobile.jpg'
_NEW_MOBILE = '//img.example.com/mobile.jpg'


def _backfill(**overrides):
    return pipeline.DescBackfillRequest.model_validate({
        'item_new_id': 'item-1',
        'pc_description': (
            '<!-- <img src="untouched"> -->'
            '<p><IMG alt=\'text src="not-a-src"\' '
            'src="https://img.example.com/old.jpg?a=1&amp;b=2" /></p>'
        ),
        'jar_app_description': [
            {'kind': 'text', 'url': _OLD_MOBILE},
            {'kind': 'image', 'content': {'url': _OLD_MOBILE}},
            {'kind': 'image', 'content': {'url': _OLD_MOBILE}},
        ],
        'mobile_image_paths': ['[*].content.url', '[1].content.url'],
        'pc_image_urls': {_OLD_PC: _NEW_PC},
        'mobile_image_urls': {_OLD_MOBILE: _NEW_MOBILE},
        **overrides,
    })


def _created_ledger():
    ledger = pipeline.PublishLedger()
    assert ledger.precheck(_draft()).ok
    ledger.record_item_created('item-1')
    return ledger


def test_backfill_rewrites_only_pc_src_and_confirmed_mobile_paths():
    request = _backfill()
    plan = pipeline.plan_desc_backfill(request)
    assert plan.state == pipeline.PublishState.DESC_REWRITTEN
    assert plan.item_new_id == 'item-1'
    assert plan.pc_description == (
        '<!-- <img src="untouched"> -->'
        '<p><IMG alt=\'text src="not-a-src"\' '
        'src="https://img.example.com/pc.jpg?a=1&amp;b=2" /></p>'
    )
    assert plan.jar_app_description == [
        {'kind': 'text', 'url': _OLD_MOBILE},
        {'kind': 'image', 'content': {'url': _NEW_MOBILE}},
        {'kind': 'image', 'content': {'url': _NEW_MOBILE}},
    ]
    assert request.jar_app_description[1]['content']['url'] == _OLD_MOBILE
    assert plan.pc_replacements == 1
    assert plan.mobile_replacements == 2


def test_two_phase_ledger_requires_precheck_create_and_edit_in_order():
    ledger = pipeline.PublishLedger()
    assert ledger.state == pipeline.PublishState.DRAFT
    with pytest.raises(ValueError, match='PRECHECK_OK'):
        ledger.record_item_created('item-1')
    assert not ledger.precheck(_draft(main_1_1=[])).ok
    assert ledger.state == pipeline.PublishState.DRAFT
    assert ledger.precheck(_draft()).ok
    assert ledger.state == pipeline.PublishState.PRECHECK_OK
    with pytest.raises(ValueError, match='ITEM_CREATED'):
        ledger.plan_descriptions(_backfill())
    ledger.record_item_created('item-1')
    assert ledger.state == pipeline.PublishState.ITEM_CREATED
    with pytest.raises(ValueError, match='DESC_REWRITTEN'):
        ledger.mark_published()
    ledger.plan_descriptions(_backfill())
    assert ledger.state == pipeline.PublishState.DESC_REWRITTEN
    ledger.mark_published()
    assert ledger.state == pipeline.PublishState.PUBLISHED
    with pytest.raises(ValueError, match='ITEM_CREATED'):
        ledger.plan_descriptions(_backfill())


def test_backfill_recovery_keeps_the_original_item_and_requires_all_urls():
    ledger = _created_ledger()
    incomplete = ledger.plan_descriptions(_backfill(mobile_image_urls={}))
    assert incomplete.state == pipeline.PublishState.NEEDS_DESC_BACKFILL
    assert incomplete.unresolved_mobile_image_urls == (_OLD_MOBILE,)
    assert incomplete.pc_description is None  # do not submit half a plan
    assert incomplete.jar_app_description is None
    checkpoint = pipeline.PublishCheckpoint.model_validate_json(
        ledger.checkpoint.model_dump_json(),
    )
    ledger = pipeline.PublishLedger(checkpoint)
    with pytest.raises(ValueError, match='item_new_id'):
        ledger.plan_descriptions(_backfill(item_new_id='different-item'))
    assert ledger.item_new_id == 'item-1'
    with pytest.raises(ValueError, match='PRECHECK_OK'):
        ledger.record_item_created('item-2')
    ledger.plan_descriptions(_backfill())
    ledger.mark_desc_backfill_needed()  # GoodsEdit failed
    assert ledger.state == pipeline.PublishState.NEEDS_DESC_BACKFILL
    ledger.mark_desc_backfill_needed()  # a retry may fail before planning
    assert ledger.item_new_id == 'item-1'
    ledger.plan_descriptions(_backfill())
    ledger.mark_published()
    assert ledger.state == pipeline.PublishState.PUBLISHED
    assert ledger.item_new_id == 'item-1'


@pytest.mark.parametrize(
    'overrides',
    [
        {'item_new_id': ' '},
        {'pc_image_urls': {_OLD_PC: 'javascript:alert(1)'}},
        {
            'pc_image_urls': {
                _OLD_PC: 'https://img.example.com\\@alias.invalid/a'
            }
        },
        {'mobile_image_paths': ['[*]..url']},
        {'mobile_image_paths': None},
    ],
)
def test_backfill_rejects_unusable_inputs(overrides):
    with pytest.raises(ValidationError):
        _backfill(**overrides)


def test_backfill_reports_misspelled_explicit_paths():
    plan = pipeline.plan_desc_backfill(
        _backfill(
            mobile_image_paths=['[*].content.missing'],
        )
    )
    assert plan.state == pipeline.PublishState.NEEDS_DESC_BACKFILL
    assert _codes(plan.errors) == {'mobile_image_path_unresolved'}


@pytest.mark.parametrize(
    'html',
    [
        '<img src="first" src="second">',
        '<img src="unfinished.jpg"',
    ],
)
def test_backfill_refuses_an_img_with_ambiguous_or_incomplete_src(html):
    plan = pipeline.plan_desc_backfill(_backfill(pc_description=html))
    assert plan.state == pipeline.PublishState.NEEDS_DESC_BACKFILL
    assert _codes(plan.errors) == {'pc_image_src_invalid'}


def _collection(*dimensions, **diag):
    return media_probe.ImageCollection.model_validate({
        'images': [
            {
                'url': f'https://img.example.com/{index}.jpg',
                'width': width,
                'height': height,
                'sources': ['data-*'],
            }
            for index, (width, height) in enumerate(dimensions)
        ],
        'diag': diag,
    })


def test_no_portrait_diagnostic_preserves_probe_failure_counts():
    observed = _collection((800, 800), (1000, 750), load_timeouts=2)
    result = media_probe.classify_images(observed)
    assert [image.width for image in result.main_1_1] == [800]
    assert not result.main_3_4
    assert result.diag.status == 'missing_portrait'
    assert result.diag.other_ratio_count == 1
    assert result.diag.collection.load_timeouts == 2


def test_opt_in_fallback_uses_first_square_but_never_replaces_portrait():
    policy = media_probe.RatioPolicy(allow_square_fallback=True)
    without_portrait = media_probe.classify_images(
        _collection((800, 800), (600, 600)),
        policy,
    )
    assert [image.width for image in without_portrait.main_3_4] == [800]
    assert without_portrait.diag.status == 'square_fallback'
    assert without_portrait.diag.portrait_count == 0
    with_portrait = media_probe.classify_images(
        _collection((800, 800), (750, 1000)),
        policy,
    )
    assert [image.width for image in with_portrait.main_3_4] == [750]
    assert with_portrait.diag.status == 'portrait_found'


def test_ratio_tolerance_is_configurable_and_cannot_overlap_square():
    observed = _collection((785, 1000))
    assert media_probe.classify_images(observed).diag.status == 'portrait_found'
    tight = media_probe.RatioPolicy(ratio_tolerance=0.01)
    assert (
        media_probe.classify_images(observed, tight).diag.status
        == 'missing_portrait'
    )
    with pytest.raises(ValidationError):
        media_probe.RatioPolicy(ratio_tolerance=0.125)


@pytest.mark.parametrize(
    'options',
    [
        {'root_selector': ' '},
        {'max_candidates': 0},
        {'max_elements': True},
        {'timeout_ms': -1},
    ],
)
def test_collector_rejects_unbounded_or_unusable_options(options):
    with pytest.raises(ValidationError):
        media_probe.build_image_collector_js(**options)


def test_probe_gives_registered_sink_only_value_free_capture_shape():
    collected = []
    registry = media_probe.ProbeRegistry(
        structural_fields={'pictureType', 'body', 'videoMeta', 'Authorization'},
    )
    registry.register(media_probe.ProbeKind.PICTURE_UPLOAD, collected.append)
    capture = registry.record(
        media_probe.ProbeKind.PICTURE_UPLOAD,
        url='https://demo:credential@203.0.113.5/protected/store-demo?sig=sample',
        request={
            'Authorization': 'Bearer example-secret',
            'set-cookie': 'example-cookie',
            'pictureType': 'main_3_4',
            'body': {'store-demo': 95, 'unknownNestedField': [True]},
        },
        response={'videoMeta': {'token': 'nested-secret'}},
    )
    assert collected == [capture]
    assert capture.endpoint.model_dump() == {
        'scheme': 'https',
        'path_depth': 2,
        'has_query': True,
    }
    assert capture.request_shape['fields']['pictureType'] == 'string'
    assert capture.request_shape['fields']['body']['unnamed'] == [
        'number',
        {'type': 'array', 'length': 1, 'items': ['boolean']},
    ]
    stored = capture.model_dump_json()
    for raw in (
        'Authorization',
        'set-cookie',
        'example-secret',
        'example-cookie',
        'token',
        'nested-secret',
        'credential',
        'sample',
        'protected',
        'main_3_4',
        'store-demo',
        'unknownNestedField',
        '203.0.113.5',
    ):
        assert raw not in stored


def test_probe_does_not_call_sinks_for_other_capture_kinds():
    collected = []
    registry = media_probe.ProbeRegistry()
    registry.register(media_probe.ProbeKind.ITEM_CREATE, collected.append)
    capture = registry.record(
        media_probe.ProbeKind.VIDEO_QUERY, url='not a URL'
    )
    assert not collected
    assert capture.endpoint is None
    assert capture.response_shape == 'null'


def test_probe_sink_failure_does_not_break_publish_or_echo_payload(caplog):
    def fail(capture):
        raise RuntimeError('must-not-be-logged')

    registry = media_probe.ProbeRegistry()
    registry.register(media_probe.ProbeKind.ITEM_EDIT, fail)
    capture = registry.record(media_probe.ProbeKind.ITEM_EDIT)
    assert capture.kind == media_probe.ProbeKind.ITEM_EDIT
    assert 'must-not-be-logged' not in caplog.text
    assert 'item_edit' in caplog.text


def test_probe_bounds_shape_for_deep_and_cyclic_capture():
    loop = []
    loop.append(loop)
    capture = media_probe.ProbeRegistry().record(
        media_probe.ProbeKind.ITEM_EDIT,
        response=loop,
    )
    encoded = capture.model_dump_json()
    assert 'truncated' in encoded
    assert len(encoded) < 600


@pytest.fixture
def offline_mcp(monkeypatch):
    async def no_http(*args, **kwargs):
        pytest.fail('The publish tools must not call a backend')

    monkeypatch.setattr(mcp_server, 'call_api', no_http)


@pytest.mark.parametrize(
    ('name', 'required'),
    [
        ('vibe_seller_taobao_validate_publish', ['main_images']),
        ('vibe_seller_taobao_plan_desc_backfill', ['item_new_id']),
    ],
)
async def test_advertised_publish_tools_dispatch_local_input_errors(
    name,
    required,
    offline_mcp,
):
    tools = [tool for tool in TOOLS if tool['name'] == name]
    assert len(tools) == 1
    assert tools[0]['inputSchema']['type'] == 'object'
    assert tools[0]['inputSchema']['required'] == required
    result = json.loads(await mcp_server.handle_tool_call(name, {}))
    assert result['issues'][0]['path'] == required
    assert result['issues'][0]['type'] == 'missing'


async def test_mcp_precheck_reports_problem_path_without_http(offline_mcp):
    result = json.loads(
        await mcp_server.handle_tool_call(
            'vibe_seller_taobao_validate_publish',
            {
                'main_images': {
                    'main_1_1': [_pic()],
                    'is_three_four_image': True,
                }
            },
        )
    )
    assert not result['ok']
    assert result['errors'] == [
        {
            'code': 'main_3_4_missing',
            'path': 'main_images.main_3_4',
        }
    ]


async def test_mcp_plans_the_detail_edit_but_does_not_submit(offline_mcp):
    result = json.loads(
        await mcp_server.handle_tool_call(
            'vibe_seller_taobao_plan_desc_backfill',
            {
                'item_new_id': 'item-1',
                'pc_description': '<img src="old.jpg">',
                'pc_image_urls': {'old.jpg': _NEW_PC},
            },
        )
    )
    assert result['state'] == 'DESC_REWRITTEN'
    assert result['item_new_id'] == 'item-1'
    assert result['pc_description'] == (
        '<img src="https://img.example.com/pc.jpg?a=1&amp;b=2">'
    )


async def test_mcp_invalid_arguments_do_not_echo_the_submitted_value(
    offline_mcp,
):
    invalid_value = {'unrecognized': 'input-placeholder'}
    response = await mcp_server.handle_tool_call(
        'vibe_seller_taobao_validate_publish',
        {'main_images': {'main_1_1': [], 'is_three_four_image': invalid_value}},
    )
    assert 'input-placeholder' not in response
    assert json.loads(response)['issues'][0]['path'] == [
        'main_images',
        'is_three_four_image',
    ]
