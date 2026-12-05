"""Offline unit tests for Detail Studio specs, planner, generator, and reviewer."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import httpx
from PIL import Image
import pytest

from app import vision, vision_magpie
from app.chatgpt_core.accounts import AccountService
from app.chatgpt_core.config import CoreConfig
from app.chatgpt_core.runtime import BridgeRuntime
from app.chatgpt_core.storage.memory import MemoryStorageBackend
from app.detail_studio import generator, planner, reviewer, storage
from app.detail_studio.schemas import DetailSlotOut
from app.detail_studio.spec import (
    DETAIL_SLOT_IDS,
    DETAIL_STAGE_DEFS,
    DetailStudioError,
)
from tests.unit.test_chatgpt_core_images import FakeImageBackend

pytestmark = pytest.mark.unit


def _png_bytes(size: tuple[int, int] = (900, 1200), color=(40, 120, 180)) -> bytes:
    img = Image.new('RGB', size, color)
    # Draw subtle gradient/block so solid-image check considers it non-blank
    for x in range(min(40, size[0])):
        for y in range(min(40, size[1])):
            img.putpixel((x, y), (220, 210, 190))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def test_fixed_seven_stages_and_spec_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        'app.main_3_4.ecommerce_presets.PRESET_PROMPTS_FILE',
        tmp_path / 'studio_preset_prompts.json',
    )
    assert len(DETAIL_STAGE_DEFS) == 7
    assert DETAIL_SLOT_IDS == (
        'detail_01',
        'detail_02',
        'detail_03',
        'detail_04',
        'detail_05',
        'detail_06',
        'detail_07',
    )
    assert [s.stage_name for s in DETAIL_STAGE_DEFS] == [
        '首屏海报',
        '机能实测',
        '3D 结构',
        '防污演示',
        '场景融入',
        '规格指南',
        '质检售后',
    ]
    slots = planner.build_adaptive_detail_slots(
        product_name='陶瓷茶杯',
        selling_points=['隔热防烫', '手绘釉面'],
        preset_style='现代极简商业风',
        user_hints='底部不要出现二维码',
    )
    assert len(slots) == 7
    for slot in slots:
        assert '{prod_name}' not in slot.prompt
        assert '{style}' not in slot.prompt
        assert '陶瓷茶杯' in slot.prompt or '现代极简商业风' in slot.prompt
        assert '底部不要出现二维码' in slot.prompt
        assert '【拍摄风格最高优先约束' in slot.prompt


def test_custom_preset_override_and_preserve_edited_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override_file = tmp_path / 'studio_preset_prompts.json'
    override_file.write_text(
        json.dumps(
            {
                'detail_01': {
                    'template': '自定义首屏 {prod_name} 极简展示',
                    'kind': 'detail',
                    'title': '详情01_自定义头图',
                }
            },
            ensure_ascii=False,
        ),
        encoding='utf-8',
    )
    monkeypatch.setattr(
        'app.main_3_4.ecommerce_presets.PRESET_PROMPTS_FILE',
        override_file,
    )
    existing = [
        DetailSlotOut(
            slot_id='detail_02',
            index=2,
            stage_name='机能实测',
            title='t2',
            desc='d2',
            prompt='商家手工微调后的槽位二提示词',
        )
    ]
    slots = planner.build_adaptive_detail_slots(
        product_name='示例保温杯',
        existing_slots=existing,
        preserve_edited_prompts=True,
    )
    assert slots[0].is_custom is True
    assert '自定义首屏 示例保温杯 极简展示' in slots[0].prompt
    assert slots[1].prompt == '商家手工微调后的槽位二提示词'


def test_finalize_detail_image_downscales_and_never_upscales() -> None:
    hi_res = _png_bytes((1500, 2000))
    out_bytes, w, h, rw, rh = generator.finalize_detail_image_sync(
        hi_res, target_width_px=750, expected_aspect='3:4'
    )
    assert (rw, rh) == (1500, 2000)
    assert (w, h) == (750, 1000)
    assert len(out_bytes) > 0

    # Never upscale: 720x960 stays 720x960 when target is 1440px
    mid_res = _png_bytes((720, 960))
    _, w2, h2, _, _ = generator.finalize_detail_image_sync(
        mid_res, target_width_px=1440, expected_aspect='3:4'
    )
    assert (w2, h2) == (720, 960)

    # Wrong aspect fails
    square = _png_bytes((1000, 1000))
    with pytest.raises(DetailStudioError) as exc_info:
        generator.finalize_detail_image_sync(
            square, target_width_px=750, expected_aspect='3:4'
        )
    assert exc_info.value.code == 'ASPECT_MISMATCH'

    # Too small fails
    tiny = _png_bytes((300, 400))
    with pytest.raises(DetailStudioError) as exc_small:
        generator.finalize_detail_image_sync(
            tiny, target_width_px=750, expected_aspect='3:4'
        )
    assert exc_small.value.code == 'GENERATED_TOO_SMALL'


async def test_generate_detail_slot_birdsun_uses_single_ref_and_blocks_codex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict] = []

    async def fake_gen(**kwargs):
        captured.append(kwargs)
        return _png_bytes((1440, 1920))

    monkeypatch.setattr(
        'app.vision_gateways.resolve_workbench_generation_route',
        lambda m: (m.split(':', 1)[1], 'birdsun')
        if m.startswith('birdsun:')
        else (m, 'magpie'),
    )

    res = await generator.generate_detail_slot_image(
        prompt='详情首屏',
        stage_name='首屏海报',
        product_name='测试杯子',
        reference_bytes=[_png_bytes((800, 800)), _png_bytes((800, 800))],
        primary_ref_index=1,
        aspect_ratio='3:4',
        target_width_px=620,
        model='birdsun:gpt-image-2.5-sunburst',
        revision_feedback='背景用原木色',
        generate_image_fn=fake_gen,
    )
    assert res['width'] == 620
    assert res['height'] == 827
    assert len(captured) == 1
    request = captured[0]
    assert request['provider'] == 'birdsun'
    assert len(request['reference_images']) == 1
    assert request['aspect_ratio'] == '3:4'
    assert request['size'] == '1440x1920'
    assert request['resolution'] == '2K'
    assert '详情首屏' in request['prompt']
    assert '背景用原木色' in request['prompt']
    assert 'Output specification' not in request['prompt']
    assert '620px' not in request['prompt']

    with pytest.raises(DetailStudioError) as exc_codex:
        await generator.generate_detail_slot_image(
            prompt='test',
            stage_name='首屏海报',
            product_name='测试',
            reference_bytes=[_png_bytes((800, 800))],
            model='codex/gpt-image-2',
            generate_image_fn=fake_gen,
        )
    assert exc_codex.value.code == 'RATIO_NONCOMPLIANT_MODEL'


async def test_reviewer_honesty_and_compliance_rules() -> None:
    cand = _png_bytes((750, 1000))
    ref = _png_bytes((800, 800))

    # 1) Low prompt tokens -> needs_human (never PASS)
    async def low_tok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            request=request,
            json={
                'usage': {'prompt_tokens': 120},
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'verdict': 'pass',
                                    'observed_subject': '杯子',
                                    'checks': {'same_product': True},
                                }
                            )
                        }
                    }
                ],
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(low_tok_handler)
    ) as client:
        out_low = await reviewer.review_detail_candidate(
            product_name='陶瓷杯',
            stage_name='首屏海报',
            slot_title='详情01',
            candidate_bytes=cand,
            reference_bytes_list=[ref],
            target_width_px=750,
            expected_aspect='3:4',
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )
    assert out_low.verdict == 'needs_human'
    assert 'image_not_ingested' in out_low.reasons

    # 2) Compliance violation -> reject even if verdict said pass
    async def compliance_fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            request=request,
            json={
                'usage': {'prompt_tokens': 1800},
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'verdict': 'pass',
                                    'observed_subject': '陶瓷杯',
                                    'checks': {
                                        'same_product': True,
                                        'compliance_and_safety': False,
                                    },
                                    'compliance_issues': ['出现全网第一极限词'],
                                }
                            )
                        }
                    }
                ],
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(compliance_fail_handler)
    ) as client:
        out_rej = await reviewer.review_detail_candidate(
            product_name='陶瓷杯',
            stage_name='首屏海报',
            slot_title='详情01',
            candidate_bytes=cand,
            reference_bytes_list=[ref],
            target_width_px=750,
            expected_aspect='3:4',
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )
    assert out_rej.verdict == 'reject'
    assert '出现全网第一极限词' in out_rej.reasons

    # 3) Valid pass
    async def pass_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            request=request,
            json={
                'usage': {'prompt_tokens': 2400},
                'choices': [
                    {
                        'message': {
                            'content': json.dumps(
                                {
                                    'verdict': 'pass',
                                    'observed_subject': '浅蓝陶瓷杯',
                                    'reasons': [],
                                    'checks': {
                                        'same_product': True,
                                        'layout_and_section_fit': True,
                                        'no_garbled_text': True,
                                        'no_collage_artifacts': True,
                                        'compliance_and_safety': True,
                                    },
                                    'compliance_issues': [],
                                }
                            )
                        }
                    }
                ],
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(pass_handler)
    ) as client:
        out_ok = await reviewer.review_detail_candidate(
            product_name='陶瓷杯',
            stage_name='首屏海报',
            slot_title='详情01',
            candidate_bytes=cand,
            reference_bytes_list=[ref],
            target_width_px=750,
            expected_aspect='3:4',
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )
    assert out_ok.verdict == 'pass'


def test_storage_isolation_and_path_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('DETAIL_STUDIO_DIR', str(tmp_path / 'detail_studio'))
    proj = storage.create_project_sync(
        store_id='acme',
        store_name='Acme Shop',
        product_name='示例商品',
    )
    main_34_dir = tmp_path / 'main_3_4'
    assert not main_34_dir.exists()
    assert (tmp_path / 'detail_studio' / 'acme-shop' / 'projects' / proj.id).is_dir()

    with pytest.raises(DetailStudioError):
        storage.resolve_project_asset_sync(proj.id, 'outputs', '../secret.jpg')
    with pytest.raises(DetailStudioError):
        storage.sanitize_id('../bad', label='ID')


async def test_extract_and_refine_with_mock_gateway() -> None:
    ref = _png_bytes((800, 800))

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        text = body['messages'][0]['content'][0]['text']
        if '商品基础身份' in text:
            reply = json.dumps(
                {
                    '商品基础身份': {'商品全称': '釉面陶瓷杯', '商品品类': '陶瓷杯'},
                    '核心规格参数': {'材质成分': '高温白瓷'},
                    '视觉特征描述': {'纹理细节': '磨砂竖纹'},
                    '使用场景联想': {
                        '主要使用场景': '书桌茶台',
                        '次要使用场景': ['餐桌', '茶水间'],
                    },
                    '痛点与实测动作': '倒置盛水不烫手对比',
                    '结构分层解析': '双层杯壁与防滑底座',
                    '比例参照物': ['木质杯垫'],
                    '风格与调性': {'设计风格': '现代极简'},
                },
                ensure_ascii=False,
            )
        else:
            reply = '优化后的详情首屏提示词：保留顶部35%留白'
        return httpx.Response(
            200,
            request=request,
            json={'choices': [{'message': {'content': reply}}]},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        info, profile = await planner.extract_detail_product_info(
            title='陶瓷杯',
            selling_points=['隔热'],
            reference_bytes=[ref],
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )
        assert info['product_name'] == '釉面陶瓷杯'
        assert profile.primary_scene == '书桌茶台（推断）'
        assert profile.layer_structure == '双层杯壁与防滑底座'

        slot = DetailSlotOut(
            slot_id='detail_01',
            index=1,
            stage_name='首屏海报',
            title='详情01',
            desc='desc',
            prompt='原始提示词',
        )
        refined = await planner.refine_slot_prompt_with_ai(
            slot=slot,
            product_name='釉面陶瓷杯',
            feedback='顶部留白多一些',
            reference_bytes=[ref],
            review_model='auto/gemini-4-hydrogen',
            client=client,
            base_url='https://example.com',
            api_key='sk-test',
        )
        assert refined == '优化后的详情首屏提示词：保留顶部35%留白'


async def test_real_gateway_dispatch_forwards_per_slot_resolution_and_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.delenv('VISION_FAKE', raising=False)
    vision.save_vision_config(
        magpie_api_key='sk-mag-test',
        magpie_base_url='https://magpie.example',
        extra={
            'nano_banana_key': 'sk-nano-test',
            'nano_banana_base': 'https://nano.example',
        },
    )

    ref = _png_bytes((800, 800))

    # 1) Magpie Seedream 4.5 @ 4K + 16:9 sends exact 5404x3040
    magpie_calls: list[dict] = []

    async def magpie_handler(request: httpx.Request) -> httpx.Response:
        magpie_calls.append(
            {'url': str(request.url), 'json': json.loads(request.content)}
        )
        return httpx.Response(
            200,
            request=request,
            json={
                'data': [
                    {
                        'b64_json': base64.b64encode(
                            _png_bytes((1600, 900))
                        ).decode('ascii')
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(magpie_handler)
    ) as client:
        out_mag = await generator.generate_detail_slot_image(
            prompt='高精海报',
            stage_name='首屏海报',
            product_name='陶瓷杯',
            reference_bytes=[ref],
            aspect_ratio='16:9',
            resolution='4K',
            target_width_px=750,
            model='doubao-seedream-4-5',
            client=client,
        )
    assert out_mag['resolution_used'] == '4K'
    assert out_mag['requested_size'] == '5404x3040'
    assert magpie_calls[0]['url'] == 'https://magpie.example/v1/images/generations'
    assert magpie_calls[0]['json']['size'] == '5404x3040'
    assert magpie_calls[0]['json']['aspect_ratio'] == '16:9'

    # 2) Nano-banana @ 4K + 3:4 sends imageConfig.imageSize='4K' and aspectRatio='3:4'
    nano_calls: list[dict] = []

    async def nano_handler(request: httpx.Request) -> httpx.Response:
        nano_calls.append(
            {'url': str(request.url), 'json': json.loads(request.content)}
        )
        return httpx.Response(
            200,
            request=request,
            json={
                'candidates': [
                    {
                        'content': {
                            'parts': [
                                {
                                    'inlineData': {
                                        'mimeType': 'image/png',
                                        'data': base64.b64encode(
                                            _png_bytes((1200, 1600))
                                        ).decode('ascii'),
                                    }
                                }
                            ]
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(nano_handler)
    ) as client:
        out_nano = await generator.generate_detail_slot_image(
            prompt='3D解构',
            stage_name='3D 结构',
            product_name='陶瓷杯',
            reference_bytes=[ref],
            aspect_ratio='3:4',
            resolution='4K',
            target_width_px=750,
            model='nano:gemini-nano-banana-2.1',
            client=client,
        )
    assert out_nano['resolution_used'] == '4K'
    img_cfg = nano_calls[0]['json']['generationConfig']['imageConfig']
    assert img_cfg == {'aspectRatio': '3:4', 'imageSize': '4K'}

    # 3) ChatGPT pool @ 4K + 1:1 forwards output_size='4k' and aspect_ratio='1:1'
    captured_prepare: list[tuple[str | None, str | None]] = []

    def capture_prepare(data, output_size=None, aspect_ratio=None):
        captured_prepare.append((output_size, aspect_ratio))
        return data

    class _PoolSquareBackend(FakeImageBackend):
        def download_image_bytes(self, urls):
            return [_png_bytes((1024, 1024))]

    monkeypatch.setattr(
        'app.buyershow.same_conv.ChatGPTSameConvAdapter.availability',
        lambda _self: (True, ''),
    )
    monkeypatch.setattr(
        'app.chatgpt_core.protocol.images.prepare_image_bytes',
        capture_prepare,
    )
    accounts = AccountService(MemoryStorageBackend(), config=CoreConfig())
    accounts.add_account_items([
        {'access_token': 'pool-cred', 'quota': 3, 'type': 'Plus'},
    ])
    runtime = BridgeRuntime(
        CoreConfig(enabled=True),
        accounts,
        backend_factory=_PoolSquareBackend,
    )
    out_pool = await generator.generate_detail_slot_image(
        prompt='号池方块',
        stage_name='场景融入',
        product_name='陶瓷杯',
        reference_bytes=[ref],
        aspect_ratio='1:1',
        resolution='4K',
        target_width_px=750,
        model='chatgpt-pool/gpt-image-2',
        pool_runtime=runtime,
    )
    assert out_pool['resolution_used'] == '4K'
    assert captured_prepare == [('4k', '1:1')]

    # Keep vision_magpie referenced cleanly
    assert vision_magpie.MAGPIE_GENERATION_TIMEOUT_S > 0
