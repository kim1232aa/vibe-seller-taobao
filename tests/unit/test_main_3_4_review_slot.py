"""Unit tests for per-slot two-image AI review, original-vs-added rules, and honesty guards."""

from __future__ import annotations

import base64
import io
import json

from PIL import Image, ImageDraw
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import vision
from app.main_3_4.ai_generator_prompts import AI_QC_CHECK_MAP
from app.main_3_4.review import (
    VISION_CHECK_KEYS,
    AIReviewVerdict as AV,
    VisionReviewInput,
    VisionReviewOutcome,
    parse_vision_response,
)
from app.main_3_4.state import WorkbenchItemStatus
from app.main_3_4.vision_reviewer import (
    IMAGE_INGEST_MIN_PROMPT_TOKENS,
    MagpieVisionReviewer,
    build_review_prompt,
)
from tests.unit.test_main_3_4_wiring_helpers import (
    CDN_BASE,
    ITEM_1,
    FakeFetcher,
    dep_overrides,
    isolate_env_and_network as isolate_env_and_network,
    make_square_png,
    mk_item,
    mk_store,
    ws_dir as ws_dir,
)

pytestmark = pytest.mark.unit
_KEY = 'sk-test-0000'
_BASE = 'https://magpie.test'
_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42m'
    'NkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
)


class _FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, ensure_ascii=False)
        )

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError('not json')
        return self._payload


class _FakeMagpieClient:
    def __init__(self, responses):
        self._responses = (
            list(responses) if isinstance(responses, list) else [responses]
        )
        self.calls: list[dict] = []

    async def post(self, url, headers=None, json=None):
        self.calls.append({'url': url, 'headers': headers or {}, 'json': json})
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return _FakeResp(self._responses[idx])


def _chat(content: str, prompt_tokens: int = 4252):
    return {
        'choices': [{'message': {'content': content}}],
        'usage': {'prompt_tokens': prompt_tokens},
    }


def test_build_review_prompt_comparison_and_strict_ai_toggle():
    ext_in = VisionReviewInput(
        item_id=ITEM_1,
        title='纯棉三条装',
        candidate_image_path='/tmp/1_100000000001_1.jpg',
        reference_images=('https://img.alicdn.test/orig_1.jpg',),
        slot_index=1,
        generation_method='extend',
        strict_text_check=False,
    )
    ext_prompt = build_review_prompt(ext_in, has_reference_image=True)
    single_prompt = build_review_prompt(ext_in, has_reference_image=False)

    # Paired comparison branches differently from single-image review and
    # binds slot/aspect + title metadata.
    assert ext_prompt != single_prompt
    assert 'Slot: #1 (3:4).' in ext_prompt
    assert f'Title: {ext_in.title}' in ext_prompt

    # Structured JSON schema keys and dataclass output fields replace brittle prose checks.
    for field in (
        'verdict',
        'reasons',
        'checks',
        'added_elements',
        'corrupted_original_text',
    ):
        assert field in VisionReviewOutcome.model_fields
        assert field in ext_prompt
    for key in (
        'original_subject',
        'candidate_subject',
        'subject_same',
        'original_text',
        'candidate_text',
        'text_same',
    ):
        assert key in ext_prompt
    # Consistency priority order: subject -> original/selling-point text -> added elements.
    assert ext_prompt.index('original_subject') < ext_prompt.index(
        'candidate_subject'
    )
    assert ext_prompt.index('original_text') < ext_prompt.index(
        'candidate_text'
    )
    assert (
        ext_prompt.index('subject_same')
        < ext_prompt.index('text_same')
        < ext_prompt.index('added_elements')
    )
    # Semantic exemption rules have no dedicated JSON/dataclass field in schema:
    # 1) 1:1->3:4 aspect/background/margin shifts are not treated as differences.
    # 2) Pre-existing text/watermarks/badges in the original are not additions.
    assert '不算差异' in ext_prompt
    assert '不算新增' in ext_prompt
    for key in VISION_CHECK_KEYS:
        assert ext_prompt.count(key) == 1

    # M37 AI candidate enables strict QC addendum without adding new check keys.
    ai_in = VisionReviewInput(
        item_id=ITEM_1,
        title='纯棉三条装',
        candidate_image_path='/tmp/1_100000000001_1_ai.jpg',
        reference_images=('https://img.alicdn.test/orig_1.jpg',),
        slot_index=1,
        generation_method='ai',
        strict_text_check=True,
    )
    ai_prompt = build_review_prompt(ai_in, has_reference_image=True)
    assert ai_prompt != ext_prompt
    ext_before_slot, ext_slot_tail = ext_prompt.split('Slot: #1 (3:4).', 1)
    ai_before_slot, ai_slot_tail = ai_prompt.split('Slot: #1 (3:4).', 1)
    assert ext_slot_tail == ai_slot_tail
    assert ai_before_slot.startswith(ext_before_slot.strip())
    strict_addendum = ai_before_slot[len(ext_before_slot.strip()) :].strip()
    assert strict_addendum
    mapped_qc_keys = {k for keys in AI_QC_CHECK_MAP.values() for k in keys}
    assert mapped_qc_keys == set(VISION_CHECK_KEYS)
    for key in mapped_qc_keys:
        assert key in strict_addendum
        assert ai_prompt.count(key) == 2

    # Either generation_method='ai' or strict_text_check=True selects the strict branch.
    ai_method_only = build_review_prompt(
        ext_in.model_copy(update={'generation_method': 'ai'}),
        has_reference_image=True,
    )
    strict_flag_only = build_review_prompt(
        ext_in.model_copy(update={'strict_text_check': True}),
        has_reference_image=True,
    )
    assert ai_method_only == ai_prompt
    assert strict_flag_only == ai_prompt


async def test_inspect_sends_two_images_original_first_then_candidate(tmp_path):
    """Request messages must carry [original_ref, candidate] in exact order."""
    cand_path = tmp_path / '1_100000000001_2.jpg'
    cand_path.write_bytes(_PNG)
    orig_url = 'https://img.alicdn.test/orig_slot_2.jpg'

    reply = {
        'verdict': 'pass',
        'text_seen': ['纯棉面料', '3条装'],
        'product': 'cotton 3-pack',
        'added_elements': [],
        'corrupted_original_text': [],
        'reasons': [],
        'checks': {k: True for k in VISION_CHECK_KEYS},
    }
    client = _FakeMagpieClient(_chat(json.dumps(reply, ensure_ascii=False)))
    reviewer = MagpieVisionReviewer(api_key=_KEY, base_url=_BASE, client=client)
    vin = VisionReviewInput(
        item_id=ITEM_1,
        title='纯棉三条装',
        candidate_image_path=str(cand_path),
        reference_images=(orig_url,),
        slot_index=2,
        generation_method='extend',
        strict_text_check=False,
    )
    out = await reviewer.inspect(vin)
    assert out.verdict is AV.PASS
    assert out.added_elements == ()
    assert out.corrupted_original_text == ()

    content = client.calls[0]['json']['messages'][0]['content']
    img_parts = [
        p['image_url']['url'] for p in content if p.get('type') == 'image_url'
    ]
    assert len(img_parts) == 2
    assert img_parts[0] == orig_url
    assert img_parts[1].startswith('data:image/jpeg;base64,')
    text_part = next(p['text'] for p in content if p.get('type') == 'text')
    assert text_part == build_review_prompt(
        vin, has_reference_image=True, reference_count=1
    )
    assert text_part != build_review_prompt(vin, has_reference_image=False)
    for key in (
        'verdict',
        'original_subject',
        'candidate_subject',
        'subject_same',
        'original_text',
        'candidate_text',
        'text_same',
        'added_elements',
        'corrupted_original_text',
    ):
        assert key in text_part
    assert f'Slot: #{vin.slot_index} ({vin.target_aspect}).' in text_part
    assert f'Title: {vin.title}' in text_part
    assert all(text_part.count(k) == 1 for k in VISION_CHECK_KEYS)


def test_parse_separates_added_elements_vs_corrupted_original_text():
    """Added text/elements and damaged original text are reported distinctly."""
    added_case = parse_vision_response({
        'verdict': 'reject',
        'text_seen': ['原图文字', '全网最低价'],
        'product': 'ceramic mug',
        'added_elements': ['全网最低价促销贴纸'],
        'corrupted_original_text': [],
        'reasons': ['新增了原图不存在的促销贴纸'],
        'checks': {
            'subject_intact': True,
            'same_product': True,
            'appearance_consistent': True,
            'text_matches_original': True,
            'no_extra_items': True,
            'no_prohibited_overlay': False,
            'no_artifacts': True,
        },
    })
    assert added_case.verdict is AV.REJECT
    assert added_case.added_elements == ('全网最低价促销贴纸',)
    assert added_case.corrupted_original_text == ()
    checks_map = {c.key: c.passed for c in added_case.checks}
    assert set(checks_map.keys()) == set(VISION_CHECK_KEYS)
    assert checks_map['no_prohibited_overlay'] is False
    assert checks_map['text_matches_original'] is True

    corrupted_case = parse_vision_response({
        'verdict': 'reject',
        'text_seen': ['了条装'],
        'product': 'cotton 3-pack',
        'added_elements': [],
        'corrupted_original_text': ['3条装 -> 了条装'],
        'reasons': ['原图文字被改坏为乱码'],
        'checks': {
            'subject_intact': True,
            'same_product': True,
            'appearance_consistent': True,
            'text_matches_original': False,
            'no_extra_items': True,
            'no_prohibited_overlay': True,
            'no_artifacts': True,
        },
    })
    assert corrupted_case.verdict is AV.REJECT
    assert corrupted_case.added_elements == ()
    assert corrupted_case.corrupted_original_text == ('3条装 -> 了条装',)
    checks_map2 = {c.key: c.passed for c in corrupted_case.checks}
    assert checks_map2['text_matches_original'] is False
    assert checks_map2['no_prohibited_overlay'] is True


async def test_paired_review_honesty_never_downgrades_to_pass(tmp_path):
    """With 2 images sent, blind/low-token/unparseable/empty outputs remain NEEDS_HUMAN."""
    cand_path = tmp_path / '1_100000000001_1.jpg'
    cand_path.write_bytes(_PNG)
    vin = VisionReviewInput(
        item_id=ITEM_1,
        title='Demo',
        candidate_image_path=str(cand_path),
        reference_images=('https://img.alicdn.test/orig_1.jpg',),
        slot_index=1,
    )

    # 1. Low prompt_tokens (< 500) -> NEEDS_HUMAN
    low_tok = _FakeMagpieClient(
        _chat(
            json.dumps({
                'verdict': 'pass',
                'text_seen': ['A'],
                'product': 'mug',
            }),
            prompt_tokens=IMAGE_INGEST_MIN_PROMPT_TOKENS - 1,
        )
    )
    out1 = await MagpieVisionReviewer(
        api_key=_KEY, base_url=_BASE, client=low_tok
    ).inspect(vin)
    assert out1.verdict is AV.NEEDS_HUMAN
    assert 'image_not_ingested' in out1.reasons

    # 2. Empty observations on PASS -> NEEDS_HUMAN
    empty_obs = _FakeMagpieClient(
        _chat(json.dumps({'verdict': 'pass', 'text_seen': [], 'product': ''}))
    )
    out2 = await MagpieVisionReviewer(
        api_key=_KEY, base_url=_BASE, client=empty_obs
    ).inspect(vin)
    assert out2.verdict is AV.NEEDS_HUMAN
    assert 'blind_empty_json' in out2.reasons

    # 3. Identity prefix + grounded REJECT (M30 + M33) still yields REJECT.
    prefixed_reject = 'Gemini is developed by Google.\n\n' + json.dumps(
        {
            'verdict': 'reject',
            'text_seen': [],
            'product': '',
            'added_elements': ['新增贴纸'],
            'corrupted_original_text': [],
            'reasons': ['Candidate added prohibited badge'],
        },
        ensure_ascii=False,
    )
    client3 = _FakeMagpieClient(_chat(prefixed_reject, prompt_tokens=4252))
    out3 = await MagpieVisionReviewer(
        api_key=_KEY, base_url=_BASE, client=client3
    ).inspect(vin)
    assert out3.verdict is AV.REJECT
    assert out3.added_elements == ('新增贴纸',)


async def test_endpoint_ai_review_reviews_every_slot_with_paired_reference(
    authenticated_client, async_db_session: AsyncSession, ws_dir, monkeypatch
):
    """POST /ai-review invokes MagpieVisionReviewer once per slot with 2 images each."""
    monkeypatch.setattr(vision, 'VISION_CONFIG_PATH', ws_dir / 'vision.json')
    store = await mk_store(async_db_session, name='acme-pair-api')
    urls = [f'{CDN_BASE}/pair_{i}.png' for i in range(1, 4)]
    await mk_item(
        async_db_session,
        store.id,
        item_id=ITEM_1,
        status=WorkbenchItemStatus.MISSING_3_4.value,
        source_images=urls,
    )
    fetcher = FakeFetcher({
        u: make_square_png(600, label=f'P{i}')
        for i, u in enumerate(urls, start=1)
    })

    async def _stub_brief(*_args, **_kwargs):
        return 'Recompose the product into a 3:4 frame.'

    async def _stub_gen(**_kwargs):
        img = Image.new('RGB', (1086, 1448), (242, 238, 232))
        draw = ImageDraw.Draw(img)
        draw.rectangle([220, 300, 866, 1148], fill=(45, 110, 190))
        draw.rectangle([280, 1200, 806, 1280], fill=(220, 90, 60))
        buf = io.BytesIO()
        img.save(buf, format='JPEG')
        return buf.getvalue()

    monkeypatch.setattr(
        'app.main_3_4.ai_generator.write_auto_brief', _stub_brief
    )
    monkeypatch.setattr(vision, 'generate_image', _stub_gen)
    responses = [
        _chat(
            json.dumps(
                {
                    'verdict': 'pass',
                    'text_seen': [f'原图字{i}'],
                    'product': f'item slot {i}',
                    'added_elements': [],
                    'corrupted_original_text': [],
                    'reasons': [],
                    'checks': {k: True for k in VISION_CHECK_KEYS},
                },
                ensure_ascii=False,
            )
        )
        for i in range(1, 4)
    ]
    fake_magpie = _FakeMagpieClient(responses)
    reviewer = MagpieVisionReviewer(
        api_key=_KEY, base_url=_BASE, client=fake_magpie
    )
    dispatched: list[tuple[int | None, tuple[str, ...]]] = []
    inspect = reviewer.inspect

    async def _recording_inspect(review_input):
        dispatched.append(
            (review_input.slot_index, review_input.reference_images)
        )
        return await inspect(review_input)

    monkeypatch.setattr(reviewer, 'inspect', _recording_inspect)

    with dep_overrides(
        get_source_fetcher=lambda: fetcher,
        get_vision_reviewer=lambda: reviewer,
    ):
        g = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/generate'
        )
        assert g.status_code == 200
        ar = await authenticated_client.post(
            f'/api/stores/{store.id}/main-3-4/items/{ITEM_1}/ai-review',
            json={},
        )
    assert ar.status_code == 200, ar.text
    body = ar.json()
    assert [r['verdict'] for r in body['reviews']] == ['pass', 'pass', 'pass'], body
    assert len(fake_magpie.calls) == 3, body
    assert dispatched == [(i, (urls[i - 1],)) for i in (1, 2, 3)]
    # Each request reads its candidate off-thread, so wire order can vary.
    sent_references = []
    for call in fake_magpie.calls:
        content = call['json']['messages'][0]['content']
        imgs = [
            p['image_url']['url']
            for p in content
            if p.get('type') == 'image_url'
        ]
        assert len(imgs) == 2
        sent_references.append(imgs[0])
        assert imgs[1].startswith('data:image/jpeg;base64,')
    assert sorted(sent_references) == urls

    assert [r['slot_index'] for r in body['reviews']] == [1, 2, 3]
    assert [r['verdict'] for r in body['reviews']] == ['pass', 'pass', 'pass']
    assert (
        body['item']['status'] == WorkbenchItemStatus.PENDING_HUMAN_REVIEW.value
    )


def _pair_reviewer(reply: dict, prompt_tokens: int = 4252):
    client = _FakeMagpieClient(
        _chat(json.dumps(reply, ensure_ascii=False), prompt_tokens)
    )
    return MagpieVisionReviewer(
        api_key=_KEY, base_url=_BASE, client=client
    ), client


async def test_pass_with_subject_changed_is_rejected_not_deferred(tmp_path):
    """A reported product change beats the model's own PASS verdict."""
    cand_path = tmp_path / '1_100000000001_1_ai.jpg'
    cand_path.write_bytes(_PNG)
    reviewer, _ = _pair_reviewer({
        'verdict': 'pass',
        'original_subject': 'three white briefs with bows',
        'candidate_subject': 'one white brief',
        'subject_same': False,
        'original_text': ['AAA级抗菌', '舞蹈考级'],
        'candidate_text': ['AAA级抗菌', '舞蹈考级'],
        'text_same': True,
        'added_elements': [],
        'corrupted_original_text': [],
        'reasons': [],
        'checks': {k: True for k in VISION_CHECK_KEYS},
    })
    out = await reviewer.inspect(
        VisionReviewInput(
            item_id=ITEM_1,
            title='纯棉三条装',
            candidate_image_path=str(cand_path),
            reference_images=('https://img.alicdn.test/orig_1.jpg',),
            slot_index=1,
            generation_method='ai',
            strict_text_check=True,
        )
    )
    assert out.verdict is AV.REJECT
    assert 'subject_changed' in out.reasons


async def test_pass_with_original_text_dropped_is_rejected(tmp_path):
    """A dropped selling point beats the model's own PASS verdict."""
    cand_path = tmp_path / '1_100000000001_4_ai.jpg'
    cand_path.write_bytes(_PNG)
    reviewer, _ = _pair_reviewer({
        'verdict': 'pass',
        'original_subject': 'white combed cotton fabric close-up',
        'candidate_subject': 'white combed cotton fabric close-up',
        'subject_same': True,
        'original_text': [
            '婴幼儿精梳棉',
            '第五代面料升级/40支精梳棉',
            '纯棉',
            '弹力',
        ],
        'candidate_text': ['纯棉', '弹力'],
        'text_same': False,
        'added_elements': [],
        'corrupted_original_text': [],
        'reasons': [],
        'checks': {k: True for k in VISION_CHECK_KEYS},
    })
    out = await reviewer.inspect(
        VisionReviewInput(
            item_id=ITEM_1,
            title='纯棉内裤',
            candidate_image_path=str(cand_path),
            reference_images=('https://img.alicdn.test/orig_4.jpg',),
            slot_index=4,
            generation_method='ai',
            strict_text_check=True,
        )
    )
    assert out.verdict is AV.REJECT
    assert 'original_text_missing_or_damaged' in out.reasons


async def test_consistent_pair_passes_on_new_schema(tmp_path):
    """The describe-then-compare reply shape is a valid, non-blind PASS."""
    cand_path = tmp_path / '1_100000000001_1_ai.jpg'
    cand_path.write_bytes(_PNG)
    reviewer, _ = _pair_reviewer({
        'verdict': 'pass',
        'original_subject': 'three white briefs with bows',
        'candidate_subject': 'three white briefs with bows',
        'subject_same': True,
        'original_text': ['不贵！很舒服', 'AAA级抗菌+无痕缝制', '舞蹈考级'],
        'candidate_text': ['不贵！很舒服', 'AAA级抗菌+无痕缝制', '舞蹈考级'],
        'text_same': True,
        'added_elements': [],
        'corrupted_original_text': [],
        'reasons': [],
        'checks': {k: True for k in VISION_CHECK_KEYS},
    })
    out = await reviewer.inspect(
        VisionReviewInput(
            item_id=ITEM_1,
            title='纯棉三条装',
            candidate_image_path=str(cand_path),
            reference_images=('https://img.alicdn.test/orig_1.jpg',),
            slot_index=1,
            generation_method='ai',
            strict_text_check=True,
        )
    )
    assert out.verdict is AV.PASS


async def test_needs_human_with_consistency_violation_is_rejected(tmp_path):
    """A blind-ish deferral cannot wave through a reported change."""
    cand_path = tmp_path / '1_100000000001_1_ai.jpg'
    cand_path.write_bytes(_PNG)
    reviewer, _ = _pair_reviewer({
        'verdict': 'needs_human',
        'original_subject': 'three white briefs with bows',
        'candidate_subject': 'three white briefs with bows',
        'subject_same': True,
        'original_text': ['舞蹈考级'],
        'candidate_text': ['舞蹈考级'],
        'text_same': False,
        'reasons': ['画面较暗，无法确认细节'],
        'checks': {k: True for k in VISION_CHECK_KEYS},
    })
    out = await reviewer.inspect(
        VisionReviewInput(
            item_id=ITEM_1,
            title='纯棉三条装',
            candidate_image_path=str(cand_path),
            reference_images=('https://img.alicdn.test/orig_1.jpg',),
            slot_index=1,
            generation_method='ai',
            strict_text_check=True,
        )
    )
    assert out.verdict is AV.REJECT


def test_known_text_only_model_is_refused():
    """A model that said it cannot see images never reaches the gateway."""
    from app.main_3_4.vision_reviewer import (  # noqa: PLC0415
        VERIFIED_REVIEW_MODEL_IDS,
    )

    assert 'auto/gpt-6.1-sol' not in VERIFIED_REVIEW_MODEL_IDS
    with pytest.raises(vision.VisionConfigError):
        MagpieVisionReviewer(
            api_key=_KEY, base_url=_BASE, model='auto/gpt-6.1-sol'
        )
