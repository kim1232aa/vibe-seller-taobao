"""Offline M34+M37 integration tests: real DB columns, paired AI review, mixed retry."""

from __future__ import annotations

import io
import json
from typing import Any

from PIL import Image, ImageDraw
import pytest

from app.main_3_4.ai_orchestration import generate_candidates_with_ai
from app.main_3_4.orchestrator import OrchestrationResult
from app.main_3_4.state import WorkbenchItemStatus
from app.main_3_4.vision_reviewer import MagpieVisionReviewer
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    FakeFetcher,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _white_square(size: int = 800, color=(40, 120, 210)) -> bytes:
    img = Image.new('RGB', (size, size), (255, 255, 255))
    ImageDraw.Draw(img).rectangle(
        [200, 200, size - 200, size - 200], fill=color
    )
    return _png_bytes(img)


def _ai_portrait(fill=(255, 255, 255)) -> bytes:
    img = Image.new('RGB', (1086, 1448), fill)
    ImageDraw.Draw(img).rectangle([260, 360, 826, 1088], fill=(95, 65, 165))
    return _png_bytes(img)


class _FakeChatResp:
    def __init__(self, payload: dict[str, Any], status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeVisionHttpClient:
    def __init__(self, replies: list[dict[str, Any]]):
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, headers=None, json=None):
        self.calls.append({'url': url, 'headers': headers, 'json': json})
        idx = min(len(self.calls) - 1, len(self._replies) - 1)
        return _FakeChatResp({
            'choices': [
                {'message': {'content': _json_dumps(self._replies[idx])}}
            ],
            'usage': {'prompt_tokens': 2800},
        })


def _json_dumps(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False)


async def test_m34_m37_real_db_columns_paired_strict_review_and_mixed_retry(
    authenticated_client, async_db_session, ws_dir
):
    store = await mk_store(async_db_session, name='acme-m34-m37')
    urls = [f'{CDN_BASE}/m34m37_1.png', f'{CDN_BASE}/m34m37_2.png']
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        urls[0]: _white_square(color=(200, 60, 60)),
        urls[1]: _white_square(color=(40, 120, 210)),
    })

    ai_gen_calls = 0

    async def _stub_brief(*_args, **_kwargs) -> str:
        return (
            'Recompose the product into a full-bleed 3:4 frame while '
            'preserving the product and all existing copy.'
        )

    async def _stub_vision_gen(**_kwargs):
        nonlocal ai_gen_calls
        ai_gen_calls += 1
        return _ai_portrait()

    async def _fake_candidate_generator(
        db, store_id, item_id, **kwargs
    ) -> OrchestrationResult:
        wrapped = await generate_candidates_with_ai(
            db,
            store_id,
            item_id,
            ai_generate_fn=_stub_vision_gen,
            brief_fn=_stub_brief,
            **kwargs,
        )
        return wrapped.result

    reject_body = {
        'verdict': 'reject',
        'text_seen': [],
        'product': 'demo product',
        'added_elements': [],
        'corrupted_original_text': [],
        'reasons': ['border artifact'],
        'checks': {'subject_intact': False},
    }
    pass_body = {
        'verdict': 'pass',
        'text_seen': [],
        'product': 'demo product',
        'added_elements': [],
        'corrupted_original_text': [],
        'reasons': [],
        'checks': {
            'subject_intact': True,
            'same_product': True,
            'appearance_consistent': True,
            'text_matches_original': True,
            'no_extra_items': True,
            'no_prohibited_overlay': True,
            'no_artifacts': True,
        },
    }
    vision_client = _FakeVisionHttpClient([
        reject_body,
        reject_body,
        pass_body,
        pass_body,
    ])
    reviewer = MagpieVisionReviewer(
        api_key='sk-test-0000',
        base_url='https://magpie.test',
        client=vision_client,
    )

    with dep_overrides(
        get_candidate_generator=lambda: _fake_candidate_generator,
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        # 1. Pure-AI per-slot generate persists real M34 DB columns.
        gen = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate',
            json={
                'generation_methods': {'1': 'ai', '2': 'ai'},
                'ai_modes': {'1': 'full_image', '2': 'full_image'},
                'ai_model': 'gptfree-pool/gpt-image-2.6',
            },
        )
        assert gen.status_code == 200
        body = gen.json()
        assert ai_gen_calls == 2
        cands = {c['slot_index']: c for c in body['candidates']}
        assert set(cands) == {1, 2}
        for slot in (1, 2):
            assert cands[slot]['generation_method'] == 'ai'
            assert cands[slot]['model'] == 'gptfree-pool/gpt-image-2.6'
            assert cands[slot]['risk'] == 'full_image_text_distortion'
            assert cands[slot]['width'] == 1086
            assert cands[slot]['height'] == 1448
            assert cands[slot]['image_path'].endswith(
                f'1_{ITEM_1}_{slot}_ai.jpg'
            )
            note = json.loads(cands[slot]['generation_note'])
            assert note['generation_method'] == 'ai'
            assert note['ai_mode'] == 'full_image'
            assert note['prompt_style'] == 'auto'

        # 2. Paired dual-image MagpieVisionReviewer receives strict QC prompt
        #    for both AI slots; auto_retry preserves both as ai with retry_count=1.
        rev1 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={'auto_retry': True},
        )
        assert rev1.status_code == 200
        r1 = rev1.json()
        assert r1['auto_retried'] is True
        assert len(vision_client.calls) == 2

        for idx in (0, 1):
            parts = vision_client.calls[idx]['json']['messages'][0]['content']
            img_parts = [p for p in parts if p['type'] == 'image_url']
            text = next(p['text'] for p in parts if p['type'] == 'text')
            assert len(img_parts) == 2
            assert img_parts[0]['image_url']['url'] == urls[idx]
            assert '额外严格核对（AI 生成候选）' in text

        retried_cands = {c['slot_index']: c for c in r1['item']['candidates']}
        for slot in (1, 2):
            assert retried_cands[slot]['generation_method'] == 'ai'
            assert retried_cands[slot]['retry_count'] == 1
            assert retried_cands[slot]['image_path'].endswith(
                f'1_{ITEM_1}_{slot}_ai.jpg'
            )
            note = json.loads(retried_cands[slot]['generation_note'])
            assert note['generation_method'] == 'ai'
            assert note['ai_mode'] == 'full_image'
            assert note['prompt_style'] == 'auto'
        assert ai_gen_calls == 4

        # 3. Pass review -> approve slot 1, reject slot 2 -> per-slot /retry
        #    without generation_method preserves slot 2 as ai & leaves slot 1.
        rev2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
        assert rev2.status_code == 200
        assert (
            rev2.json()['item']['status']
            == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
            json={
                'decision': 'approve',
                'candidate_ids': [retried_cands[1]['candidate_id']],
            },
        )
        await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/human-review',
            json={
                'decision': 'reject',
                'candidate_ids': [retried_cands[2]['candidate_id']],
                'note': 'regenerate slot 2',
            },
        )
        ret_slot2 = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/retry',
            json={'slot_indices': [2]},
        )
        assert ret_slot2.status_code == 200
        final_cands = {
            c['slot_index']: c for c in ret_slot2.json()['candidates']
        }
        assert (
            final_cands[1]['candidate_id'] == retried_cands[1]['candidate_id']
        )
        assert (
            final_cands[2]['candidate_id'] != retried_cands[2]['candidate_id']
        )
        assert final_cands[2]['generation_method'] == 'ai'
        final_note2 = json.loads(final_cands[2]['generation_note'])
        assert final_note2['generation_method'] == 'ai'
        assert final_note2['ai_mode'] == 'full_image'
        assert final_note2['prompt_style'] == 'auto'
        assert final_cands[2]['model'] == 'gptfree-pool/gpt-image-2.6'
        assert final_cands[2]['image_path'].endswith(f'1_{ITEM_1}_2_ai.jpg')
        assert ai_gen_calls == 5
