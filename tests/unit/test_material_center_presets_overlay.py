"""Offline API-to-storage checks for optional material presets and typography."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import random
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from PIL import Image, ImageChops
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import get_current_user
from app.database import get_db
from app.main_3_4 import text_overlay
from app.main_3_4.key_info_extraction import KEY_INFO_EXTRACTION_PROMPT
from app.material_center import prompts, reviewer, service
from app.material_center.spec import MATERIAL_MAX_BYTES
from app.models.base import Base
from app.models.material_center import MaterialCenterItem
from app.models.store import Store
from app.routers.material_center import router

pytestmark = pytest.mark.unit
ROOT = '/api/stores/acme/material-center'
GENERATE = f'{ROOT}/items/100000000001/generate'
LEGACY_INSTRUCTION = (
    'You are writing an image-editing brief to produce a Taobao scene material '
    'image (1:1).\n'
    'Recommended 1440×1440; minimum 750×750; ≤3MB.\n'
    'Step 1: identify ONLY the physical product (shape, color, texture, and '
    'its own packaging label) from the reference image(s).\n'
    'Step 2: place the intact product naturally inside one cohesive, realistic '
    'studio/lifestyle setting suited to the product category with balanced lighting.\n'
    'Step 3: explicitly FORBID split-screen collages, pasted borders, white '
    'margins, floating promotional copy, price tags, stickers, and distorted '
    'human body parts. Keep the composition clean and full-bleed.\n'
    'Rules: English, 2 to 4 plain sentences, no markdown, no quotes.'
)


def _image_bytes(color=(180, 190, 200), *, size=(800, 800)) -> bytes:
    image = Image.new('RGB', size, color)
    stream = io.BytesIO()
    image.save(stream, format='PNG')
    return stream.getvalue()


@pytest.fixture
async def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        db.add(Store(
            id='acme', name='Sample Store', browser_backend='chrome',
            platforms='["taobao"]',
        ))
        db.add(MaterialCenterItem(
            store_id='acme', item_id='100000000001', title='示例陶瓷杯',
            reference_images=[
                {'slot': 1, 'url': 'https://example.com/ref.jpg'},
                {'slot': 2, 'url': 'https://example.com/detail.jpg'},
            ],
            copy_draft={
                'short_title': '日常陶瓷杯', 'sell_point_1': '握持舒适',
                'sell_point_2': '简约造型', 'recommend_reason': '陪伴日常茶饮',
            },
        ))
        await db.commit()

    state = SimpleNamespace(
        brief_inputs=[], generation_inputs=[], review_inputs=[],
        extraction_inputs=[], extraction_error=None, reference_fetches=[],
        profile_reply='```json\n' + json.dumps({
            '商品基础身份': {'商品品类': '带耳陶瓷杯'},
            '视觉特征描述': {'纹理细节': '杯身纵向浅纹'},
            '使用场景联想': {
                '主要使用场景': '阳台茶几', '次要使用场景': ['办公桌', '茶水间'],
            },
            '痛点与实测动作': '镜头跟随杯柄握持动作',
            '结构分层解析': '杯沿与外露釉面',
            '比例参照物': ['木质茶匙', '棉布杯垫'],
            '风格与调性': {'设计风格': '素雅陶艺风'},
            '核心规格参数': {
                '尺寸规格': '直径37厘米（推断）',
                '材质成分': '抗菌认证纳米涂层（推断）',
            },
        }, ensure_ascii=False) + '\n```',
        review_checks={'same_product': True, 'compliance_and_safety': True},
        compliance_issues=[], source=_image_bytes(),
        detail=_image_bytes((120, 110, 115)),
    )

    async def fetch_reference(_fetcher, url):
        state.reference_fetches.append(url)
        return state.detail if url.endswith('detail.jpg') else state.source

    async def gateway_send(_client, request, **_kwargs):
        assert str(request.url) == 'https://example.com/v1/chat/completions'
        body = json.loads(request.content)
        parts = body['messages'][0]['content']
        instruction = parts[0]['text']
        if KEY_INFO_EXTRACTION_PROMPT in instruction:
            state.extraction_inputs.append({'model': body['model'], 'content_parts': parts})
            if state.extraction_error:
                raise state.extraction_error
            reply = state.profile_reply
        else:
            state.brief_inputs.append(instruction)
            reply = 'A ceramic cup in a softly lit studio.'
        return httpx.Response(200, request=request, json={
            'choices': [{'message': {'content': reply}}],
        })

    async def generate_image(**kwargs):
        state.generation_inputs.append(kwargs)
        return state.source

    class ReviewClient:
        async def post(self, _url, **kwargs):
            state.review_inputs.append(kwargs['json'])
            return httpx.Response(200, json={
                'usage': {'prompt_tokens': 3000},
                'choices': [{'message': {'content': json.dumps({
                    'verdict': 'pass', 'observed_subject': '陶瓷杯',
                    'checks': state.review_checks,
                    'compliance_issues': state.compliance_issues,
                    'reasons': [],
                })}}],
            })

    async def review_with_fake_transport(**kwargs):
        return await reviewer.review_material_candidate(
            **kwargs, client=ReviewClient(),
            base_url='https://example.com', api_key='test-key',
        )

    async def reference_urls(_references):
        return []

    monkeypatch.setattr(httpx.AsyncClient, 'send', gateway_send)
    monkeypatch.setattr(
        'app.main_3_4.source_fetcher.HttpSourceImageFetcher.fetch',
        fetch_reference,
    )
    monkeypatch.setattr(
        prompts, '_resolve_brief_gateway',
        lambda model: ('https://example.com', 'test-key', model),
    )
    monkeypatch.setattr(service.vision, 'generate_image', generate_image)
    monkeypatch.setattr(service, 'review_material_candidate', review_with_fake_transport)
    monkeypatch.setattr(reviewer, '_resolve_reference_image_urls', reference_urls)
    monkeypatch.setattr(service, 'DOWNLOADS_DIR', tmp_path / 'downloads')
    monkeypatch.setattr(
        service, '_resolve_generation_provider',
        lambda _model: ('fake-image', 'fake-image', 'magpie'),
    )

    def no_qianniu_transport(*_args, **_kwargs):
        pytest.fail('An unapproved candidate reached the Qianniu transport')

    monkeypatch.setattr(
        'app.material_center.qianniu_writeback.BrowserYinheWritebackTransport',
        no_qianniu_transport,
    )

    async def get_test_db():
        db = sessions()
        try:
            yield db
        finally:
            await db.close()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = get_test_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id='tester')
    with TestClient(app) as client:
        yield client, state
    await engine.dispose()


def _generate(client, **options):
    return client.post(GENERATE, json={
        'material_type': 'scene', 'reference_slots': [1],
        'review_model': 'auto/qwen4-max', **options,
    })


def _download(client, response):
    assert response.status_code == 200, response.text
    candidate = response.json()['candidate']
    result = client.get(candidate['image_url'])
    assert result.status_code == 200
    return candidate, result.content


def test_default_and_none_preserve_legacy_prompt_and_exact_image(api):
    client, state = api
    first, raw = _download(client, _generate(client))
    second, raw_none = _download(client, _generate(client, text_mode='none'))
    expected = io.BytesIO()
    Image.open(io.BytesIO(state.source)).save(
        expected, format='JPEG', quality=92, optimize=True,
    )
    assert raw == raw_none == expected.getvalue()
    assert state.brief_inputs == [LEGACY_INSTRUCTION, LEGACY_INSTRUCTION]
    expected_brief = (
        'A ceramic cup in a softly lit studio.\n'
        'Output specification (not visible text): '
        'Recommended 1440×1440; minimum 750×750; ≤3MB.'
    )
    assert [r['prompt'] for r in state.generation_inputs] == [
        expected_brief, expected_brief,
    ]
    assert not state.extraction_inputs
    assert len(state.review_inputs) == 2
    assert first['generation_method'] == second['generation_method'] == 'ai'


@pytest.mark.parametrize(('slot', 'context', 'expected'), [
    ('main_04', {'primary_scene': '书房茶桌', 'props_str': '书本'}, ['书房茶桌', '书本']),
    ('main_02', {}, ['握持舒适', '简约造型']),
    ('main_01', {'style': '生活场景实拍风'}, ['生活场景实拍风']),
    ('detail_02', {'pain_test': '展示杯盖开合'}, ['展示杯盖开合']),
    ('detail_03', {'layers': '可见陶瓷杯壁'}, ['可见陶瓷杯壁']),
    ('detail_05', {'scenes_str': '书房与餐桌'}, ['书房与餐桌']),
])
def test_preset_variables_reach_brief_model(api, slot, context, expected):
    client, state = api
    response = _generate(client, preset_slot_id=slot, preset_context=context)
    assert response.status_code == 200, response.text
    instruction = state.brief_inputs[0]
    assert all(value in instruction for value in expected)
    if slot not in ('detail_02', 'detail_03'):
        assert '示例陶瓷杯' in instruction
    assert '{prod_name}' not in instruction
    assert '高端品质生活垫' not in instruction
    assert len(state.generation_inputs) == 1


def test_sku_white_preset_uses_white_brief_and_purified_output(api):
    client, state = api
    state.source = _image_bytes((250, 250, 250), size=(1440, 1440))
    response = _generate(
        client, material_type='white_bg', preset_slot_id='sku_01',
        preset_context={'prod_name': '样品杯'},
        text_mode='overlay',
        text_blocks=[{'type': 'title', 'text': '不应出现'}],
    )
    assert response.status_code == 400
    assert '不叠加文字' in response.json()['detail']
    assert not state.extraction_inputs and not state.generation_inputs

    response = _generate(
        client, material_type='white_bg', preset_slot_id='sku_01',
        preset_context={'prod_name': '样品杯'}, custom_prompt='只要正面',
    )
    candidate, raw = _download(client, response)
    assert candidate['generation_method'] == 'ai'
    assert candidate['target_aspect'] == '1:1'
    with Image.open(io.BytesIO(raw)) as image:
        assert image.format == 'JPEG'
        assert image.size == (1440, 1440)
        assert image.getpixel((4, 4)) == (255, 255, 255)
    assert len(state.extraction_inputs) == 1
    instruction = state.brief_inputs[0]
    assert 'white-background' in instruction
    assert 'sku_01' in instruction and '样品杯' in instruction
    assert '只要正面' in instruction and '握持舒适' in instruction
    assert '示例陶瓷杯' not in instruction
    assert '不应出现' not in instruction
    prompt = state.generation_inputs[0]['prompt']
    assert '不要生成任何文字' not in prompt
    assert state.generation_inputs[0]['aspect_ratio'] == '1:1'


def test_unknown_preset_is_400_before_model_calls(api):
    client, state = api
    response = _generate(client, preset_slot_id='missing_slot')
    assert response.status_code == 400
    assert 'missing_slot' in response.text
    assert not state.extraction_inputs
    assert not state.brief_inputs and not state.generation_inputs


@pytest.mark.parametrize(('aspect', 'source_size', 'size'), [
    ('1:1', (1600, 1600), (1440, 1440)),
    ('3:4', (1536, 2048), (1440, 1920)),
    ('3:4', (1086, 1448), (1086, 1448)),
])
def test_overlay_changes_pixels_and_final_image_is_reviewed(
    api, aspect, source_size, size,
):
    client, state = api
    state.source = _image_bytes(size=source_size)
    response = _generate(client, text_mode='overlay', target_aspect=aspect)
    candidate, raw = _download(client, response)
    with Image.open(io.BytesIO(raw)) as image:
        assert image.format == 'JPEG'
        assert image.size == size
        assert ImageChops.difference(
            image.convert('RGB'), Image.new('RGB', size, (180, 190, 200)),
        ).getbbox() is not None
        assert image.getpixel((size[0] // 2, size[1] - 10))[0] < 120
    assert len(raw) == candidate['size_bytes'] <= MATERIAL_MAX_BYTES
    assert (candidate['width'], candidate['height']) == size
    assert candidate['generation_method'] == 'ai_overlay'
    assert candidate['ai_review']['verdict'] == 'pass'
    assert candidate['human_review'] is None
    assert response.json()['item']['status'] == 'pending_human_review'
    for prompt in (state.brief_inputs[0], state.generation_inputs[0]['prompt']):
        assert '只保留包装原有印字' in prompt
        assert '底部留约三分之一干净背景' in prompt
        assert '不要生成任何文字' not in prompt
    assert '日常陶瓷杯' in candidate['generation_note']
    assert not state.extraction_inputs
    parts = state.review_inputs[0]['messages'][0]['content']
    reviewed = base64.b64decode(parts[-1]['image_url']['url'].split(',', 1)[1])
    assert reviewed == raw
    blocked = client.post(f'{ROOT}/items/100000000001/writeback', json={
        'material_types': ['scene'], 'include_copy': False,
    })
    assert blocked.status_code == 409
    assert '人工' in blocked.text


@pytest.mark.parametrize(('source', 'expected'), [
    ((1086, 1448), (1086, 1448)), ((1536, 2048), (1440, 1920)),
])
def test_scene_native_dimensions_survive_download_and_db_reload(
    api, source, expected,
):
    client, state = api
    state.source = _image_bytes(size=source)
    candidate, data = _download(client, _generate(client, target_aspect='3:4'))
    persisted = client.get(f'{ROOT}/items').json()['items'][0]['candidates'][0]
    for row in (candidate, persisted):
        assert (row['width'], row['height']) == expected
        assert row['size_bytes'] == len(data)
    with Image.open(io.BytesIO(data)) as image:
        assert image.size == expected
    review = state.review_inputs[0]['messages'][0]['content'][0]['text']
    for hint in ('推荐 1440×1920', '最低 750×1000', '≤3MB'):
        assert hint in review


@pytest.mark.parametrize(('kind', 'size', 'expected_aspect'), [
    ('scene', (750, 1000), '3:4'), ('white_bg', (750, 750), '1:1'),
])
def test_legacy_upload_preserves_original_bytes_and_shape(
    api, kind, size, expected_aspect,
):
    client, _state = api
    source = _image_bytes((255, 255, 255), size=size)
    result = client.post(GENERATE.replace('/generate', '/upload'), data={
        'material_type': kind, 'target_aspect': '3:4', 'auto_review': 'false',
    }, files={'file': ('legacy.png', source, 'image/png')})
    candidate, saved = _download(client, result)
    assert saved == source and candidate['size_bytes'] == len(source)
    assert (candidate['width'], candidate['height']) == size
    assert candidate['target_aspect'] == expected_aspect


def test_scene_does_not_repair_wrong_ratio_or_undersized_output(api):
    client, state = api
    for size in ((900, 900), (747, 996)):
        state.source = _image_bytes(size=size)
        res = _generate(client, target_aspect='3:4', auto_review=False)
        assert res.status_code == 400
        assert f'{size[0]}×{size[1]}' in res.json()['detail']
    assert not client.get(f'{ROOT}/items').json()['items'][0]['candidates']


def test_scene_lowers_jpeg_quality_not_resolution_to_meet_3mb(api):
    client, state = api
    w, h = 1440, 1920
    noise = random.Random(7).randbytes(w * h * 3)
    image = Image.frombytes('RGB', (w, h), noise).point(
        [255 * (x >= 128) for x in range(256)] * 3
    )
    high = io.BytesIO()
    image.save(high, format='JPEG', quality=92)
    assert len(high.getvalue()) > MATERIAL_MAX_BYTES
    raw = io.BytesIO()
    image.save(raw, format='PNG')
    state.source = raw.getvalue()
    candidate, saved = _download(client, _generate(
        client, target_aspect='3:4', auto_review=False,
    ))
    assert len(saved) == candidate['size_bytes'] <= MATERIAL_MAX_BYTES
    with Image.open(high) as first, Image.open(io.BytesIO(saved)) as actual:
        assert actual.format == 'JPEG' and actual.size == (w, h)
        assert sum(actual.quantization[0]) > sum(first.quantization[0])


def test_uncompressible_transparent_png_fails_before_save(api, tmp_path):
    client, state = api
    size = (1440, 1440)
    noise = random.Random(11).randbytes(1440 * 1440 * 4)
    image = Image.frombytes('RGBA', size, noise)
    raw = io.BytesIO()
    image.save(raw, format='PNG', optimize=True)
    state.source = raw.getvalue()
    assert len(state.source) > MATERIAL_MAX_BYTES
    res = _generate(client, material_type='transparent', auto_review=False)
    assert res.status_code == 400
    for message in ('PNG', 'Alpha', '3MB'):
        assert message in res.json()['detail']
    assert not client.get(f'{ROOT}/items').json()['items'][0]['candidates']
    assert not list((tmp_path / 'downloads').rglob('*.png'))


def test_explicit_text_blocks_enable_overlay_without_mode(api):
    client, state = api
    response = _generate(client, text_blocks=[
        {'type': 'title', 'text': '春日茶饮'},
        {'type': 'subtitle', 'text': '午后慢时光'},
        {'type': 'tags', 'text': '陶瓷 / 日常'},
    ])
    candidate, _raw = _download(client, response)
    assert candidate['generation_method'] == 'ai_overlay'
    assert '春日茶饮' in candidate['generation_note']
    assert '午后慢时光' in candidate['generation_note']
    assert '春日茶饮' not in state.generation_inputs[0]['prompt']


def test_none_does_not_infer_overlay_from_prompt_keywords(api):
    client, state = api
    response = _generate(client, text_mode='none', custom_prompt='海报\n标题：春日茶饮')
    candidate, raw = _download(client, response)
    assert candidate['generation_method'] == 'ai'
    assert '程序后期叠加' not in state.generation_inputs[0]['prompt']
    with Image.open(io.BytesIO(raw)) as image:
        assert image.getpixel((400, 790))[0] >= 175


def test_overlay_cannot_override_compliance_rejection(api):
    client, state = api
    state.review_checks['compliance_and_safety'] = False
    state.compliance_issues = ['出现极限词：全网第一']
    response = _generate(client, text_mode='overlay', text_blocks=[
        {'type': 'title', 'text': '全网第一'},
    ])
    assert response.status_code == 200, response.text
    candidate = response.json()['candidate']
    assert candidate['ai_review']['verdict'] == 'reject'
    assert 'compliance_and_safety' in candidate['ai_review']['reasons']
    assert response.json()['item']['status'] == 'ai_rejected'
    assert candidate['human_review'] is None


def test_overlay_missing_compliance_check_needs_human(api):
    client, state = api
    state.review_checks = {'same_product': True}
    response = _generate(client, text_mode='overlay')
    assert response.status_code == 200, response.text
    assert response.json()['candidate']['ai_review']['verdict'] == 'needs_human'


def test_disabled_auto_review_keeps_overlay_unapproved(api):
    client, state = api
    response = _generate(client, text_mode='overlay', auto_review=False)
    candidate, _raw = _download(client, response)
    assert candidate['generation_method'] == 'ai_overlay'
    assert candidate['ai_review'] is None
    assert candidate['human_review'] is None
    assert not state.review_inputs


@pytest.mark.parametrize('material_type', ['white_bg', 'transparent'])
def test_scene_options_rejected_for_other_materials(api, material_type):
    client, state = api
    response = _generate(client, material_type=material_type, text_mode='overlay')
    assert response.status_code == 400
    assert not state.generation_inputs


def test_missing_cjk_font_is_a_business_error(api, monkeypatch):
    client, _state = api
    monkeypatch.setattr(text_overlay, 'find_cjk_font', lambda: None)
    response = _generate(client, text_mode='overlay')
    assert response.status_code == 400
    assert 'CJK' in response.text or '中文字体' in response.text


def test_changing_only_chinese_title_changes_glyph_pixels(api):
    client, _state = api
    images = []
    for char in ('春', '秋'):
        _, raw = _download(client, _generate(client, text_blocks=[
            {'type': 'title', 'text': char},
        ]))
        with Image.open(io.BytesIO(raw)) as image:
            images.append(image.convert('RGB'))
    # Same base, panel, position and character count. A gradient without
    # glyphs (or the same missing-glyph box twice) gives no difference.
    bbox = ImageChops.difference(*images).getbbox()
    assert bbox is not None and bbox[1] > 400


def test_deferred_review_uses_frozen_copy_and_both_approval_gates(api):
    client, state = api
    candidate, raw = _download(
        client, _generate(client, text_mode='overlay', auto_review=False),
    )
    item_url = GENERATE.removesuffix('/generate')
    cid = candidate['candidate_id']
    url = f'{item_url}/candidates/{cid}'
    assert client.post(f'{url}/human-review', json={
        'decision': 'approve',
    }).status_code == 409
    assert client.put(f'{item_url}/copy', json={
        'short_title': '另一份文案',
    }).status_code == 200
    review = client.post(f'{url}/review', json={'review_model': 'auto/qwen4-max'})
    assert review.status_code == 200, review.text
    parts = state.review_inputs[-1]['messages'][0]['content']
    for copy in ('日常陶瓷杯', '陪伴日常茶饮', '握持舒适', '简约造型'):
        assert copy in parts[0]['text']
    assert '另一份文案' not in parts[0]['text']
    assert base64.b64decode(parts[-1]['image_url']['url'].split(',')[1]) == raw
    approved = client.post(f'{url}/human-review', json={'decision': 'approve'})
    assert approved.status_code == 200 and approved.json()['status'] == 'ready'

    # A subsequent rejection must not leave a stale approval writeable.
    state.compliance_issues = ['未经证实的宣传']
    again = client.post(f'{url}/review', json={'review_model': 'auto/qwen4-max'})
    assert again.json()['candidate']['ai_review']['verdict'] == 'reject'
    assert client.post(f'{item_url}/writeback', json={
        'material_types': ['scene'], 'candidate_ids': {'scene': cid},
        'include_copy': False,
    }).status_code == 409


def test_empty_draft_never_renders_an_empty_field_label_as_copy(api):
    client, state = api
    item_url = GENERATE.removesuffix('/generate')
    assert client.put(f'{item_url}/copy', json={}).status_code == 200
    candidate, _ = _download(client, _generate(client, text_mode='overlay'))
    assert '示例陶瓷杯' in candidate['generation_note']
    review_text = state.review_inputs[0]['messages'][0]['content'][0]['text']
    assert '示例陶瓷杯' in review_text
    assert '卖点：' not in candidate['generation_note']


def test_preset_and_overlay_compose_without_passing_copy_to_base_model(api):
    client, state = api
    candidate, _ = _download(client, _generate(
        client, preset_slot_id='main_04',
        preset_context={'primary_scene': '窗边茶席'},
        custom_prompt='暖色调\n标题：不应由模型画字',
        text_blocks=[{'type': 'title', 'text': '春季新品'}],
    ))
    brief = state.brief_inputs[0]
    assert '窗边茶席' in brief and '暖色调' in brief
    prompt = state.generation_inputs[0]['prompt']
    for model_input in (brief, prompt):
        assert '不应由模型画字' not in model_input
        assert '春季新品' not in model_input
        assert '只保留包装原有印字' in model_input
    assert '春季新品' in candidate['generation_note']
    assert len(state.brief_inputs) == len(state.generation_inputs) == 1


@pytest.mark.parametrize(('slot', 'expected'), [
    ('main_04', ('阳台茶几（推断）', '木质茶匙、棉布杯垫')),
    ('detail_02', ('镜头跟随杯柄握持动作（推断）',)),
    ('detail_03', ('杯沿与外露釉面',)),
    ('detail_05', ('阳台茶几（推断）', '办公桌、茶水间')),
    ('main_01', ('素雅陶艺风（推断）',)),
])
def test_preset_uses_selected_images_and_extracted_product_info(api, slot, expected):
    client, state = api
    response = _generate(client, preset_slot_id=slot, reference_slots=[2, 1])
    assert response.status_code == 200, response.text
    assert len(state.extraction_inputs) == 1
    request = state.extraction_inputs[0]
    assert request['model'] == 'auto/qwen4-max'
    text, *images = request['content_parts']
    for value in ('示例陶瓷杯', '握持舒适', '简约造型'):
        assert value in text['text']
    assert [base64.b64decode(p['image_url']['url'].split(',')[1]) for p in images] == [
        state.detail, state.source,
    ]
    assert all(p['image_url']['url'].startswith('data:image/png;') for p in images)
    assert len(state.brief_inputs) == len(state.generation_inputs) == 1
    instruction = state.brief_inputs[0]
    for value in expected:
        assert value in instruction
    assert '37厘米' not in instruction and '抗菌认证纳米涂层' not in instruction


def test_seller_preset_context_replaces_only_overridden_extraction(api):
    client, state = api
    response = _generate(client, preset_slot_id='main_04', preset_context={
        'primary_scene': '卖家茶室', 'prod_name': '样品杯',
    })
    assert response.status_code == 200, response.text
    brief = state.brief_inputs[0]
    assert '卖家茶室' in brief and '阳台茶几' not in brief
    assert '样品杯' in brief and '木质茶匙、棉布杯垫' in brief


@pytest.mark.parametrize('reply', ['不是 JSON', '{}', '{"未知字段": [123]}'])
def test_unusable_extraction_stops_before_brief_and_generation(api, reply):
    client, state = api
    state.profile_reply = reply
    response = _generate(client, preset_slot_id='main_04')
    assert response.status_code == 400
    assert '提取' in response.json()['detail']
    assert len(state.extraction_inputs) == 1
    assert not (state.brief_inputs or state.generation_inputs or state.review_inputs)
    item = client.get(f'{ROOT}/items').json()['items'][0]
    assert item['candidates'] == []


@pytest.mark.parametrize('error', [TimeoutError(), httpx.ConnectError('offline')])
def test_extraction_gateway_failure_is_explicit(api, error):
    client, state = api
    state.extraction_error = error
    response = _generate(client, preset_slot_id='main_04')
    assert response.status_code == 400
    assert '提取' in response.json()['detail']
    assert not (state.brief_inputs or state.generation_inputs or state.review_inputs)


def test_missing_visible_structure_requires_evidence_or_explicit_context(api):
    client, state = api
    state.profile_reply = json.dumps({
        '商品基础身份': {'商品品类': '杯子'},
        '结构分层解析': '抗菌认证夹层，直径37厘米（推断）',
    }, ensure_ascii=False)
    response = _generate(client, preset_slot_id='detail_03')
    assert response.status_code == 400
    assert 'layers' in response.json()['detail']
    assert not state.generation_inputs
    override = _generate(client, preset_slot_id='detail_03', preset_context={
        'layers': '只展示现有杯耳连接处',
    })
    assert override.status_code == 200, override.text
    assert '只展示现有杯耳连接处' in state.brief_inputs[0]
    assert '抗菌认证' not in state.brief_inputs[0]


def test_invalid_overlay_options_still_fail_before_fetch_or_extraction(api):
    client, state = api
    response = _generate(client, preset_slot_id='main_04', text_blocks=[
        {'type': 'title', 'text': '春'}, {'type': 'title', 'text': '秋'},
    ])
    assert response.status_code == 400
    assert not state.reference_fetches and not state.extraction_inputs


def test_misconfigured_profile_gateway_is_a_business_error(api, monkeypatch):
    client, state = api

    def invalid_gateway(_model):
        raise prompts.vision.VisionConfigError('invalid base url')

    monkeypatch.setattr(prompts, '_resolve_brief_gateway', invalid_gateway)
    response = _generate(client, preset_slot_id='main_04')
    assert response.status_code == 400
    assert '提取' in response.json()['detail']
    assert not state.brief_inputs and not state.generation_inputs
