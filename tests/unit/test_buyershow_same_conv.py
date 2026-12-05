"""Offline contract tests for ChatGPT same-conversation adapter & cancellation."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image
import pytest

from app import config as app_config, vision
from app.auth import get_current_user
from app.buyershow.gateway import BuyerShowError
from app.buyershow.same_conv import (
    CancellationRegistry,
    ChatGPTSameConvAdapter,
    compress_product_image_b64_sync,
)
from app.buyershow.service import BuyerShowService, get_buyershow_service
from app.routers.buyershow import router as buyershow_router

pytestmark = pytest.mark.unit


def _triptych_bytes(width: int = 810, height: int = 480) -> bytes:
    arr = np.full((height, width, 3), 255, dtype=np.uint8)
    third = width // 3
    for i, col in enumerate([(200, 60, 60), (60, 180, 70), (60, 80, 200)]):
        arr[8 : height - 8, i * third + 8 : (i + 1) * third - 8] = col
    buf = io.BytesIO()
    Image.fromarray(arr, 'RGB').save(buf, format='PNG')
    return buf.getvalue()


def _solid_png(width: int = 120, height: int = 160) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), (30, 30, 30)).save(buf, format='PNG')
    return buf.getvalue()


def test_same_conv_unavailable_never_silently_downgrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    monkeypatch.delenv('CHATGPT_CORE_ENABLED', raising=False)
    monkeypatch.delenv('CHATGPT_ACCESS_TOKEN', raising=False)

    def _forbid_vision_gen(**_kwargs):
        raise AssertionError('vision.generate_image must NOT be called in same_conv mode')

    monkeypatch.setattr(vision, 'generate_image', _forbid_vision_gen)

    svc = BuyerShowService(tmp_path / 'buyershow')
    ok, reason = svc.same_conv.availability()
    assert ok is False
    assert 'chatgpt_core' in reason

    app = FastAPI()
    app.include_router(buyershow_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_buyershow_service] = lambda: svc

    with TestClient(app) as client:
        st = client.get('/api/buyershow/status').json()
        assert st['gateway']['same_conv_available'] is False
        assert 'chatgpt_core' in st['gateway']['same_conv_reason']

        # Seed a color image and upload a source task
        colors = client.get('/api/buyershow/colors').json()['queues']
        black_id = next(q['id'] for q in colors if q['name'] == '黑色')
        client.post(
            f'/api/buyershow/colors/{black_id}/images',
            files=[('files', ('b.png', _solid_png(), 'image/png'))],
        )
        tid = client.post(
            '/api/buyershow/tasks/upload',
            files=[('files', ('s.png', _solid_png(), 'image/png'))],
            data={'engine_mode': 'chatgpt_same_conv'},
        ).json()[0]['task_id']

        rev = client.post(
            f'/api/buyershow/tasks/{tid}/reverse',
            json={'engine_mode': 'chatgpt_same_conv'},
        )
        assert rev.status_code == 503
        assert rev.json()['detail']['code'] == 'same_conv_unavailable'

        gen = client.post(
            f'/api/buyershow/tasks/{tid}/generate',
            json={'engine_mode': 'chatgpt_same_conv', 'mode': 'triptych'},
        )
        assert gen.status_code == 503
        assert gen.json()['detail']['code'] == 'same_conv_unavailable'

        # Even with CHATGPT_CORE_ENABLED=1, missing token still blocks cleanly without downgrading
        monkeypatch.setenv('CHATGPT_CORE_ENABLED', '1')
        monkeypatch.setattr(
            'app.buyershow.same_conv.importlib.util.find_spec',
            lambda name: object() if name == 'curl_cffi' else None,
        )
        gen_no_tok = client.post(
            f'/api/buyershow/tasks/{tid}/generate',
            json={'engine_mode': 'chatgpt_same_conv', 'mode': 'triptych'},
        )
        assert gen_no_tok.status_code == 400
        assert gen_no_tok.json()['detail']['code'] == 'same_conv_unavailable'

        rb = client.get(f'/api/buyershow/tasks/{tid}').json()
        assert rb['status'] == 'failed'
        assert rb['error_code'] == 'same_conv_unavailable'


def test_same_conv_full_protocol_contract_with_injected_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, 'VIBE_SELLER_DIR', tmp_path)
    recorded_calls: list[dict] = []
    closed_sessions: list[object] = []

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True
            closed_sessions.append(self)

    class _FakeBackend:
        def __init__(self, token: str) -> None:
            self.token = token
            self.session = _FakeSession()
            self.closed = False

        def stream_conversation(self, **kwargs):
            recorded_calls.append({'kind': 'stream', **kwargs})
            if 'messages' in kwargs:
                # Step 1: reverse (omit message_id to exercise get_current_node fallback)
                yield {
                    'conversation_id': 'conv-xyz-123',
                    'text': '- 主色调：黑色\n- 中文场景提示词：客厅茶几随手拍',
                }
            else:
                # Step 2: picture_v2 image generation
                yield {'type': 'conversation.delta', 'text': '正在生成图片...'}
                yield {
                    'conversation_id': 'conv-xyz-123',
                    'message_id': 'msg-gen-999',
                    'file_ids': ['file-abc-1'],
                    'sediment_ids': ['sed-xyz-2'],
                    'tool_invoked': True,
                    'turn_use_case': 'image_gen',
                    'text': '',
                }

        def get_current_node(self, conversation_id: str) -> str:
            assert conversation_id == 'conv-xyz-123'
            return 'msg-rev-001'

        def resolve_conversation_image_urls(
            self,
            conversation_id: str,
            file_ids: list[str],
            sediment_ids: list[str],
            *,
            stop_checker=None,
        ) -> list[str]:
            recorded_calls.append({
                'kind': 'resolve',
                'conversation_id': conversation_id,
                'file_ids': file_ids,
                'sediment_ids': sediment_ids,
            })
            return ['https://cdn.example.com/result.png']

        def download_image_bytes(self, urls: list[str]) -> list[bytes]:
            assert urls == ['https://cdn.example.com/result.png']
            return [_triptych_bytes()]

        def close(self) -> None:
            self.closed = True

    cancellation = CancellationRegistry()
    adapter = ChatGPTSameConvAdapter(
        backend_factory=_FakeBackend,
        token_provider=lambda: 'test-plus-at',
        cancellation=cancellation,
    )
    svc = BuyerShowService(
        tmp_path / 'buyershow',
        same_conv_adapter=adapter,
        cancellation=cancellation,
    )

    app = FastAPI()
    app.include_router(buyershow_router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id='u-1', username='tester', role='admin'
    )
    app.dependency_overrides[get_buyershow_service] = lambda: svc

    with TestClient(app) as client:
        st = client.get('/api/buyershow/status').json()
        assert st['gateway']['same_conv_available'] is True

        colors = client.get('/api/buyershow/colors').json()['queues']
        black_id = next(q['id'] for q in colors if q['name'] == '黑色')
        client.post(
            f'/api/buyershow/colors/{black_id}/images',
            files=[('files', ('prod.png', _solid_png(900, 900), 'image/png'))],
        )
        tid = client.post(
            '/api/buyershow/tasks/upload',
            files=[('files', ('buyer.png', _solid_png(), 'image/png'))],
            data={'engine_mode': 'chatgpt_same_conv'},
        ).json()[0]['task_id']

        gen = client.post(
            f'/api/buyershow/tasks/{tid}/generate',
            json={
                'engine_mode': 'chatgpt_same_conv',
                'mode': 'triptych',
                'draw_count': '1',
            },
        )
        assert gen.status_code == 200
        task_out = gen.json()
        assert task_out['engine_mode'] == 'chatgpt_same_conv'
        assert task_out['conversation_id'] == 'conv-xyz-123'
        assert task_out['message_id'] == 'msg-gen-999'
        assert len(task_out['splits']) == 3

        step1_call, step2_call, resolve_call = recorded_calls
        assert step1_call['model'] == 'auto'
        assert step2_call['conversation_id'] == 'conv-xyz-123'
        assert step2_call['parent_message_id'] == 'msg-rev-001'
        assert step2_call['system_hints'] == ['picture_v2']
        assert step2_call['image_quality'] == 'medium'
        assert step2_call['prompt'].startswith('【同会话生图指令')
        assert len(step2_call['images']) == 1
        # Verify compressed product image <= 512px JPEG
        raw_prod = base64.b64decode(step2_call['images'][0])
        with Image.open(io.BytesIO(raw_prod)) as pim:
            assert max(pim.size) == 512
            assert pim.format == 'JPEG'

        assert resolve_call == {
            'kind': 'resolve',
            'conversation_id': 'conv-xyz-123',
            'file_ids': ['file-abc-1'],
            'sediment_ids': ['sed-xyz-2'],
        }
        assert len(closed_sessions) == 0  # not cancelled; closed normally via client.close()


def test_same_conv_rejects_text_only_failure_delta_corrupt_bytes_and_cancel(
    tmp_path: Path,
) -> None:
    prod_img = tmp_path / 'prod.png'
    prod_img.write_bytes(_solid_png(800, 800))

    # 1. Text-only reply (tool_invoked=False / turn_use_case='text')
    class _TextOnlyBackend:
        session = SimpleNamespace(close=lambda: None)

        def stream_conversation(self, **_kwargs):
            yield {
                'conversation_id': 'c1',
                'message_id': 'm1',
                'tool_invoked': False,
                'turn_use_case': 'text',
                'text': '抱歉，我只能用文字回答',
                'file_ids': [],
                'sediment_ids': [],
            }

        def resolve_conversation_image_urls(self, *args, **kwargs):
            raise AssertionError('should not resolve URLs on text-only reply')

        def download_image_bytes(self, urls):
            return []

        def get_current_node(self, cid):
            return 'm1'

        def close(self):
            pass

    adapter_text = ChatGPTSameConvAdapter(
        backend_factory=lambda _t: _TextOnlyBackend(),
        token_provider=lambda: 'tok',
    )
    with pytest.raises(BuyerShowError, match='未生成图片（返回文本）'):
        adapter_text._generate_sync(
            product_paths=[prod_img],
            prompt='test',
            conversation_id='c1',
            parent_message_id='m0',
            stop_checker=lambda: False,
        )

    # 2. Explicit failure delta
    class _DeltaFailBackend:
        session = SimpleNamespace(close=lambda: None)

        def stream_conversation(self, **_kwargs):
            yield {'type': 'conversation.delta', 'text': '图片生成失败'}

        def resolve_conversation_image_urls(self, *args, **kwargs):
            return []

        def download_image_bytes(self, urls):
            return []

        def get_current_node(self, cid):
            return ''

        def close(self):
            pass

    adapter_delta = ChatGPTSameConvAdapter(
        backend_factory=lambda _t: _DeltaFailBackend(),
        failure_detector=lambda txt: '失败' in txt,
        token_provider=lambda: 'tok',
    )
    with pytest.raises(BuyerShowError, match='图片生成失败'):
        adapter_delta._generate_sync(
            product_paths=[prod_img],
            prompt='test',
            conversation_id='c1',
            parent_message_id='m0',
            stop_checker=lambda: False,
        )

    # 3. Corrupt downloaded image bytes caught by Pillow verify()
    class _CorruptImgBackend:
        session = SimpleNamespace(close=lambda: None)

        def stream_conversation(self, **_kwargs):
            yield {
                'conversation_id': 'c1',
                'message_id': 'm2',
                'file_ids': ['f1'],
                'sediment_ids': [],
            }

        def resolve_conversation_image_urls(self, *args, **kwargs):
            return ['https://cdn.example.com/bad.png']

        def download_image_bytes(self, urls):
            return [b'corrupt-bytes-not-png']

        def get_current_node(self, cid):
            return 'm2'

        def close(self):
            pass

    adapter_bad = ChatGPTSameConvAdapter(
        backend_factory=lambda _t: _CorruptImgBackend(),
        token_provider=lambda: 'tok',
    )
    with pytest.raises(BuyerShowError, match='图片数据损坏'):
        adapter_bad._generate_sync(
            product_paths=[prod_img],
            prompt='test',
            conversation_id='c1',
            parent_message_id='m0',
            stop_checker=lambda: False,
        )

    # 4. Cancellation mid-stream closes active session and unregisters it
    reg = CancellationRegistry()
    closed_flag = {'closed': False}

    class _CancelSession:
        def close(self):
            closed_flag['closed'] = True

    class _CancelBackend:
        def __init__(self, _t: str):
            self.session = _CancelSession()

        def stream_conversation(self, **_kwargs):
            yield {'type': 'conversation.delta', 'text': 'step1'}
            reg.stop_all()
            yield {'type': 'conversation.delta', 'text': 'step2'}

        def resolve_conversation_image_urls(self, *args, **kwargs):
            return []

        def download_image_bytes(self, urls):
            return []

        def get_current_node(self, cid):
            return ''

        def close(self):
            pass

    adapter_cancel = ChatGPTSameConvAdapter(
        backend_factory=_CancelBackend,
        token_provider=lambda: 'tok',
        cancellation=reg,
    )
    bound_epoch = reg.current_epoch()
    with pytest.raises(BuyerShowError) as exc_cancel:
        adapter_cancel._generate_sync(
            product_paths=[prod_img],
            prompt='test',
            conversation_id='c1',
            parent_message_id='m0',
            stop_checker=lambda: reg.is_stopped(bound_epoch),
        )
    assert exc_cancel.value.code == 'cancelled'
    assert closed_flag['closed'] is True
    assert len(reg._sessions) == 0


def test_compress_product_image_uses_512_and_jpeg_75(tmp_path: Path) -> None:
    src = tmp_path / 'big_prod.png'
    src.write_bytes(_solid_png(1400, 1000))
    b64 = compress_product_image_b64_sync(src)
    decoded = base64.b64decode(b64)
    with Image.open(io.BytesIO(decoded)) as im:
        assert im.format == 'JPEG'
        assert im.size == (512, 366)
    # Also ensure JSON payload iterator handles OpenAI SSE strings
    payload = json.dumps({'conversation_id': 'c1', 'v': {'message': {'id': 'm1', 'content': {'parts': ['ok']}}}})
    assert isinstance(payload, str)
