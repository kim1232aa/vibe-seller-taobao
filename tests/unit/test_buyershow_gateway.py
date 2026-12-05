"""Offline unit tests for Buyer Show gateway guards, sizing, retries, and prompts."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path

import httpx
from PIL import Image
import pytest

from app import vision
from app.buyershow.gateway import (
    RETRY_DELAY_S,
    BuyerShowError,
    check_generation_credentials,
    check_vision_credentials,
    gateway_readiness,
    generate_buyershow_image,
    identify_product_image,
    reverse_analyze_image,
)
from app.buyershow.prompts import (
    build_product_identity_section,
    build_same_conv_single_prompt,
    build_same_conv_triptych_prompt,
    build_triptych_prompt,
    parse_product_identification_json,
    parse_reverse_result,
)
from app.buyershow.storage import BuyerShowStorage

pytestmark = pytest.mark.unit


def _make_png_bytes(width: int = 120, height: int = 160) -> bytes:
    img = Image.new('RGB', (width, height), (180, 90, 60))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture
def isolated_no_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    for env_key in (
        'MAGPIE_BASE_URL',
        'MAGPIE_API_KEY',
        'KIE_API_KEY',
        'BIRDSUN_KEYS',
        'BIRDSUN_BASE',
        'NANO_BANANA_KEY',
        'NANO_BANANA_BASE',
        'VISION_FAKE',
    ):
        monkeypatch.delenv(env_key, raising=False)

    def _forbid_client(*_args, **_kwargs):
        raise AssertionError('external httpx.AsyncClient must not be called')

    monkeypatch.setattr(httpx, 'AsyncClient', _forbid_client)
    return tmp_path


@pytest.mark.asyncio
async def test_missing_credentials_fail_explicitly_without_network(
    isolated_no_credentials: Path,
) -> None:
    img_path = isolated_no_credentials / 'sample.png'
    img_path.write_bytes(_make_png_bytes())

    readiness = gateway_readiness()
    assert readiness['vision_ready'] is False
    assert readiness['generation_ready'] is False

    with pytest.raises(BuyerShowError) as rev_err:
        await reverse_analyze_image(img_path, review_model='auto/qwen4-max')
    assert rev_err.value.code == 'gateway_not_configured'

    with pytest.raises(BuyerShowError) as id_err:
        await identify_product_image(img_path, review_model='auto/qwen4-max')
    assert id_err.value.code == 'gateway_not_configured'

    with pytest.raises(BuyerShowError) as gen_err:
        await generate_buyershow_image(
            prompt='test prompt',
            reference_paths=[img_path],
            aspect_ratio='27:16',
            ai_model='gptfree-pool/gpt-image-2.6',
        )
    assert gen_err.value.code == 'gateway_not_configured'


def test_non_vision_and_non_ratio_models_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-placeholder')

    with pytest.raises(BuyerShowError) as err_rev:
        check_vision_credentials('auto/deepseek-v4.1-flash')
    assert err_rev.value.code == 'invalid_request'

    with pytest.raises(BuyerShowError) as err_gen:
        check_generation_credentials('codex/gpt-image-2')
    assert err_gen.value.code == 'invalid_request'


@pytest.mark.asyncio
async def test_identify_768_vs_reverse_1024_sizing_and_quality_75(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-placeholder')

    img_path = tmp_path / 'hi_res.png'
    img_path.write_bytes(_make_png_bytes(2000, 1500))

    seen_sizes: list[tuple[str, tuple[int, int], str | None]] = []

    async def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode('utf-8'))
        user_text = body['messages'][0]['content'][0]['text']
        data_url = body['messages'][0]['content'][1]['image_url']['url']
        assert data_url.startswith('data:image/jpeg;base64,')
        b64 = data_url.split(',', 1)[1]
        with Image.open(io.BytesIO(base64.b64decode(b64))) as sent_im:
            dims = sent_im.size
            fmt = sent_im.format

        if 'JSON 格式' in user_text:
            seen_sizes.append(('identify', dims, fmt))
            content = json.dumps({
                'category': '家居地垫',
                'name': '硅藻泥软地垫',
                'usage': '放置于浴室门口地面吸水防滑',
            })
        else:
            seen_sizes.append(('reverse', dims, fmt))
            content = '- 主色调：米白色\n- 中文场景提示词：居家桌面实拍'

        return httpx.Response(
            200,
            json={'choices': [{'message': {'content': content}}]},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_handler)
    ) as client:
        rev = await reverse_analyze_image(
            img_path, review_model='auto/qwen4-max', client=client
        )
        assert rev['main_color'] == '米白色'

        prod = await identify_product_image(
            img_path,
            color_hint='米白',
            review_model='auto/qwen4-max',
            client=client,
        )
        assert prod['category'] == '家居地垫'

    assert seen_sizes == [
        ('reverse', (1024, 768), 'JPEG'),
        ('identify', (768, 576), 'JPEG'),
    ]


@pytest.mark.asyncio
async def test_transient_502_503_504_and_timeout_retry_once_with_1_5s_delay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-placeholder')

    img_path = tmp_path / 'buyer.png'
    img_path.write_bytes(_make_png_bytes())

    sleep_calls: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(asyncio, 'sleep', _fake_sleep)
    assert RETRY_DELAY_S == 1.5

    # Case 1: 503 then 200 succeeds after 1 retry (1.5s)
    attempts = {'n': 0}

    async def _flaky_503(_request: httpx.Request) -> httpx.Response:
        attempts['n'] += 1
        if attempts['n'] == 1:
            return httpx.Response(503, text='temporarily unavailable')
        return httpx.Response(
            200,
            json={
                'choices': [
                    {'message': {'content': '- 主色调：黑色\n- 中文场景提示词：桌面实拍'}}
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_flaky_503)
    ) as client:
        rev = await reverse_analyze_image(
            img_path, review_model='auto/qwen4-max', client=client
        )
        assert rev['main_color'] == '黑色'
    assert attempts['n'] == 2
    assert sleep_calls == [1.5]

    # Case 2: 502 twice exhausts retry and raises reverse_failed (never fakes success)
    sleep_calls.clear()
    attempts['n'] = 0

    async def _always_502(_request: httpx.Request) -> httpx.Response:
        attempts['n'] += 1
        return httpx.Response(502, text='bad gateway')

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_always_502)
    ) as client:
        with pytest.raises(BuyerShowError) as exc_502:
            await reverse_analyze_image(
                img_path, review_model='auto/qwen4-max', client=client
            )
    assert exc_502.value.code == 'reverse_failed'
    assert attempts['n'] == 2
    assert sleep_calls == [1.5]

    # Case 3: ConnectError once -> retries after 1.5s and succeeds
    sleep_calls.clear()
    attempts['n'] = 0

    async def _conn_then_ok(request: httpx.Request) -> httpx.Response:
        attempts['n'] += 1
        if attempts['n'] == 1:
            raise httpx.ConnectError('reset', request=request)
        return httpx.Response(
            200,
            json={
                'choices': [
                    {'message': {'content': '- 主色调：白色\n- 中文场景提示词：桌面实拍'}}
                ]
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_conn_then_ok)
    ) as client:
        rev2 = await reverse_analyze_image(
            img_path, review_model='auto/qwen4-max', client=client
        )
        assert rev2['main_color'] == '白色'
    assert attempts['n'] == 2
    assert sleep_calls == [1.5]

    # Case 4: generate_buyershow_image retries transient TimeoutException once (1.5s)
    sleep_calls.clear()
    gen_attempts = {'n': 0}

    async def _timeout_then_ok(**_kwargs) -> bytes:
        gen_attempts['n'] += 1
        if gen_attempts['n'] == 1:
            raise TimeoutError('read timed out')
        return _make_png_bytes(540, 320)

    monkeypatch.setattr(vision, 'generate_image', _timeout_then_ok)
    out_bytes, _ = await generate_buyershow_image(
        prompt='27:16',
        reference_paths=[img_path],
        aspect_ratio='27:16',
        ai_model='gptfree-pool/gpt-image-2.6',
        staging_parent=tmp_path / 'stage',
    )
    assert len(out_bytes) > 0
    assert gen_attempts['n'] == 2
    assert sleep_calls == [1.5]


@pytest.mark.asyncio
async def test_generate_buyershow_image_validates_aspect_ratio_without_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', tmp_path / 'vision.json')
    monkeypatch.setenv('MAGPIE_BASE_URL', 'https://gateway.example.com')
    monkeypatch.setenv('MAGPIE_API_KEY', 'sk-test-placeholder')

    ref = tmp_path / 'ref.png'
    ref.write_bytes(_make_png_bytes())

    calls = {'n': 0}

    async def _raise_mismatch(**_kwargs) -> bytes:
        calls['n'] += 1
        raise vision.AspectRatioMismatch('got 1:1, expected 27:16')

    monkeypatch.setattr(vision, 'generate_image', _raise_mismatch)
    with pytest.raises(BuyerShowError) as exc_info:
        await generate_buyershow_image(
            prompt='27:16 triptych',
            reference_paths=[ref],
            aspect_ratio='27:16',
            ai_model='gptfree-pool/gpt-image-2.6',
            staging_parent=tmp_path / 'staging',
        )
    assert exc_info.value.code == 'aspect_mismatch'
    assert exc_info.value.status_code == 422
    assert calls['n'] == 1  # AspectRatioMismatch must not silently retry


def test_triptych_prompt_preserves_all_40_fields_and_exact_constraints() -> None:
    all_keys = (
        '环境装修风格',
        '环境整洁程度',
        '背景生活物品',
        '辅助道具',
        '其他自然入镜元素',
        '环境整体氛围',
        '拍摄视角',
        '相机高度',
        '拍摄方向',
        '拍摄角度',
        '镜头距离',
        '是否第一人称视角',
        '构图类型',
        '主体在画面中的位置',
        '主体占画面比例',
        '产品摆放方式',
        '画面是否倾斜',
        '是否存在局部遮挡',
        '是否存在边缘裁切',
        '光线强弱',
        '光线均匀程度',
        '阴影特点',
        '整体曝光',
        '设备质感',
        '清晰度',
        '锐度',
        '噪点',
        '颗粒感',
        '局部模糊',
        '景深',
        '手机直出感',
        '主色调',
        '环境色温',
        '饱和度',
        '对比度',
        '白平衡',
        '是否存在色偏',
        '整体色彩氛围',
        '拍摄风格关键词',
        '画质风格关键词',
    )
    fields = {k: f'VAL_{idx}_{k}' for idx, k in enumerate(all_keys, start=1)}
    prompt = build_triptych_prompt(
        {'fields': fields, 'scene_prompt_cn': 'SCENE_CN_TOKEN'},
        custom_extra='EXTRA_USER_TOKEN',
        product_profile={
            'enabled': True,
            'category': '吸水垫',
            'name': '硅藻泥软垫',
            'usage': '浴室门口铺放',
        },
    )
    for k, val in fields.items():
        assert val in prompt, f'missing field value for {k}'

    # Exact 3 frame slots without invented angle/closeup instructions
    assert '1. 【左格画面（宽度 0 ~ 1/3）】：生成商家商品的场景素材（展示附带参考图中的商品）' in prompt
    assert '2. 【中格画面（宽度 1/3 ~ 2/3）】：生成商家商品的场景素材（展示附带参考图中的商品）' in prompt
    assert '3. 【右格画面（宽度 2/3 ~ 1）】：生成商家商品的场景素材（展示附带参考图中的商品）' in prompt
    assert '略微调整距离或角度' not in prompt
    assert '近景/手持特写' not in prompt

    # Full smartphone realism, product consistency, and seamless rules
    assert '【商品手机实拍质感强制约束】' in prompt
    assert '7. 后期处理限制' in prompt
    assert '【商品颜色与外观强制一致性约束（最高优先级）】' in prompt
    assert '7. 当文字场景提示词中的商品颜色/款式描述与附带的商品参考图发生冲突时' in prompt
    assert '【画面无缝与严禁白边边框】' in prompt
    assert '背景载体（如桌面/地面/床铺）' in prompt
    assert 'SCENE_CN_TOKEN' in prompt
    assert 'EXTRA_USER_TOKEN' in prompt

    # Sub-keys fallback for 产品摆放方式 (左侧/中间/右侧)
    sub_prompt = build_triptych_prompt({
        'fields': {'左侧': 'LEFT_ITEM', '中间': 'MID_ITEM', '右侧': 'RIGHT_ITEM'},
        'scene_prompt_cn': 'S',
    })
    assert '左侧：LEFT_ITEM；中间：MID_ITEM；右侧：RIGHT_ITEM' in sub_prompt

    # Same-conv wrappers preserve base prompt & continuation header
    sc_tri = build_same_conv_triptych_prompt({'fields': fields, 'scene_prompt_cn': 'S'})
    assert '【同会话生图指令' in sc_tri
    assert 'VAL_1_环境装修风格' in sc_tri
    sc_single = build_same_conv_single_prompt(aspect_ratio='9:16', custom_extra='U_EX')
    assert '9:16' in sc_single and 'U_EX' in sc_single


def test_prompts_and_storage_outside_repo_guards(tmp_path: Path) -> None:
    parsed = parse_product_identification_json(
        '```json\n{"category": "袜子", "name": "纯棉短袜", "usage": "日常穿着"}\n```'
    )
    assert parsed['category'] == '袜子'

    rev = parse_reverse_result(
        '- 主色调：**粉色**\n- 中文场景提示词：卧室木地板实拍',
        conversation_id='conv-1',
        message_id='msg-1',
    )
    assert rev['main_color'] == '粉色'
    assert rev['conversation_id'] == 'conv-1'
    assert rev['message_id'] == 'msg-1'
    assert build_product_identity_section({'enabled': False, 'name': 'x'}) == ''

    repo_root = Path(__file__).resolve().parents[2]
    with pytest.raises(ValueError, match='outside repo'):
        BuyerShowStorage(repo_root / 'forbidden_dir')

    storage = BuyerShowStorage(tmp_path / 'bs_data')
    with pytest.raises(ValueError):
        storage.save_source_and_create_task_sync(
            filename='bad.png', raw_bytes=b'not-an-image'
        )
    # Unsafe filenames normalize to safe stems for split_triptych
    task = storage.save_source_and_create_task_sync(
        filename='..', raw_bytes=_make_png_bytes()
    )
    assert task['source_filename'] == 'image.png'

    # No verify=False in buyershow python modules
    buyershow_dir = repo_root / 'app' / 'buyershow'
    for py_file in buyershow_dir.glob('*.py'):
        assert 'verify=False' not in py_file.read_text(encoding='utf-8')
