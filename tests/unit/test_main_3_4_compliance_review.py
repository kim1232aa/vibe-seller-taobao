"""Tests for image compliance review and complementary-shot deduplication."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw
import pytest

from app.main_3_4.review import (
    COMPLIANCE_CHECK_KEYS,
    VISION_CHECK_KEYS,
    AIReviewVerdict,
    VisionCheckItem,
    VisionReviewInput,
    VisionReviewOutcome,
    parse_vision_response,
)
from app.main_3_4.vision_reviewer import (
    MagpieVisionReviewer,
    build_review_prompt,
)
from app.material_center import reviewer as material_reviewer
from app.material_center.reviewer import review_material_candidate
from app.material_center.spec import MaterialType

pytestmark = pytest.mark.unit
_BASE_URL = 'https://magpie.test'
_COMPLIANCE_TERMS = (
    'ad_law_compliant',
    'platform_rule_compliant',
    'no_prohibited_hazardous',
    '广告法',
    '淘宝平台规则',
    '违禁与危险品',
)


def _input(**overrides) -> VisionReviewInput:
    values = {
        'item_id': 'example-item',
        'title': '示例商品',
        'candidate_image_path': 'candidate.png',
        'reference_images': ('https://example.com/reference.png',),
        'generation_method': 'extend',
    }
    values.update(overrides)
    return VisionReviewInput(**values)


@pytest.mark.parametrize(
    ('kwargs', 'has_reference', 'reference_count'),
    [
        ({}, True, 1),
        ({'reference_images': ()}, False, 0),
        ({'generation_method': 'ai', 'strict_text_check': True}, True, 1),
    ],
)
def test_prompt_includes_compliance_without_duplicating_vision_keys(
    kwargs, has_reference, reference_count
):
    """Deleting the shared compliance guidance must fail every review mode."""
    prompt = build_review_prompt(
        _input(**kwargs),
        has_reference_image=has_reference,
        reference_count=reference_count,
    )

    assert 'compliance_issues' in prompt
    assert all(term in prompt for term in _COMPLIANCE_TERMS)
    expected_count = 2 if kwargs.get('strict_text_check') else 1
    assert all(
        prompt.count(key) == expected_count for key in VISION_CHECK_KEYS
    )


@pytest.mark.parametrize(
    ('reference_count', 'target_aspect'),
    [(1, '1:1'), (2, '3:4'), (3, '1:1')],
)
def test_complementary_prompt_rejects_duplicate_compositions(
    reference_count, target_aspect
):
    """Removing the anti-duplicate rule must fail multi-reference/1:1 modes."""
    prompt = build_review_prompt(
        _input(target_aspect=target_aspect),
        has_reference_image=True,
        reference_count=reference_count,
    )

    assert all(term in prompt for term in _COMPLIANCE_TERMS)
    assert '互补' in prompt
    assert '雷同' in prompt
    assert '复制' in prompt or '克隆' in prompt
    duplicate_reason = (
        '候选图与参考原图构图几乎完全雷同，'
        '未形成新的互补主图'
    )
    assert duplicate_reason in prompt


def test_pair_prompt_retains_exemptions_but_not_for_legal_violations():
    prompt = build_review_prompt(_input(), has_reference_image=True)

    assert '不算差异' in prompt
    assert '不算新增' in prompt
    assert '原图已存在' in prompt
    assert '极限词' in prompt
    assert '联系方式导流' in prompt


def test_compliance_keys_are_separate_from_legacy_vision_keys():
    assert VISION_CHECK_KEYS == (
        'subject_intact',
        'same_product',
        'appearance_consistent',
        'text_matches_original',
        'no_extra_items',
        'no_prohibited_overlay',
        'no_artifacts',
    )
    assert COMPLIANCE_CHECK_KEYS == _COMPLIANCE_TERMS[:3]
    assert not set(COMPLIANCE_CHECK_KEYS) & set(VISION_CHECK_KEYS)


@pytest.mark.parametrize('verdict', ['pass', 'needs_human'])
def test_compliance_issues_force_reject_and_are_reported(verdict):
    """Trusting a model verdict over its compliance issue list must fail."""
    outcome = parse_vision_response({
        'verdict': verdict,
        'compliance_issues': ['出现绝对化功效承诺'],
        'reasons': ['画面文字待核对'],
        'checks': {key: True for key in VISION_CHECK_KEYS},
    })

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert outcome.compliance_issues == ('出现绝对化功效承诺',)
    assert '出现绝对化功效承诺' in outcome.reasons
    assert '画面文字待核对' in outcome.reasons


@pytest.mark.parametrize('failed_key', _COMPLIANCE_TERMS[:3])
def test_failed_compliance_check_forces_reject_with_reason(failed_key):
    """Omitting any one compliance key from server enforcement must fail."""
    outcome = parse_vision_response({
        'verdict': 'pass',
        'compliance_issues': [],
        'checks': {
            failed_key: {
                'passed': False,
                'reason': '发现对应合规问题',
            },
        },
    })

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert '发现对应合规问题' in outcome.reasons


def test_compliance_failure_reason_has_key_when_model_omits_reason():
    outcome = parse_vision_response({
        'verdict': 'pass',
        'checks': {'no_prohibited_hazardous': False},
    })

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert any(
        'no_prohibited_hazardous' in reason for reason in outcome.reasons
    )


@pytest.mark.parametrize('bad_verdict', [None, 'approve'])
def test_compliance_issues_force_reject_with_missing_or_invalid_verdict(
    bad_verdict,
):
    payload = {
        'compliance_issues': ['出现虚假权威认证'],
        'checks': {'ad_law_compliant': False},
    }
    if bad_verdict is not None:
        payload['verdict'] = bad_verdict

    outcome = parse_vision_response(payload)

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert outcome.compliance_issues == ('出现虚假权威认证',)
    assert '出现虚假权威认证' in outcome.reasons


def test_typed_compliance_issues_force_reject_and_survive_contradiction():
    raw = VisionReviewOutcome(
        verdict=AIReviewVerdict.PASS,
        checks=(VisionCheckItem(key='same_product', passed=False),),
        compliance_issues=('含站外导流联系方式',),
    )

    outcome = parse_vision_response(raw)

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert outcome.compliance_issues == ('含站外导流联系方式',)
    assert '含站外导流联系方式' in outcome.reasons
    assert 'vision_verdict_contradicts_failed_checks' in outcome.reasons


def test_typed_failed_compliance_check_cannot_be_downgraded_to_human():
    raw = VisionReviewOutcome(
        verdict=AIReviewVerdict.PASS,
        checks=(
            VisionCheckItem(
                key='ad_law_compliant',
                passed=False,
                reason='含极限词',
            ),
        ),
    )

    outcome = parse_vision_response(raw)

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert '含极限词' in outcome.reasons


class _Response:
    status_code = 200

    def __init__(self, reply):
        self._payload = {
            'choices': [{'message': {'content': json.dumps(reply)}}],
            'usage': {'prompt_tokens': 2000},
        }

    def json(self):
        return self._payload


class _Client:
    def __init__(self, reply):
        self.calls = []
        self._response = _Response(reply)

    async def post(self, url, headers=None, json=None):
        self.calls.append({'url': url, 'headers': headers, 'json': json})
        return self._response


def _write_image(path: Path, *, transparent: bool = False) -> None:
    mode = 'RGBA' if transparent else 'RGB'
    image = Image.new(mode, (800, 800), (255, 255, 255, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((200, 200, 600, 600), fill=(90, 120, 160, 255))
    image.save(path, format='PNG')


def _candidate(tmp_path: Path) -> Path:
    path = tmp_path / 'candidate.png'
    _write_image(path)
    return path


@pytest.mark.parametrize(
    'reply',
    [
        {
            'verdict': 'pass',
            'candidate_subject': '示例商品',
            'compliance_issues': ['含医疗功效违规宣称'],
            'checks': {},
        },
        {
            'verdict': 'pass',
            'candidate_subject': '示例商品',
            'compliance_issues': [],
            'checks': {'platform_rule_compliant': False},
        },
        {
            'verdict': 'pass',
            'compliance_issues': ['含管制刀具'],
            'checks': {},
        },
        {
            'verdict': 'pass',
            'compliance_issues': [],
            'checks': {'platform_rule_compliant': {'passed': False}},
        },
    ],
)
async def test_inspect_enforces_compliance_rejection(tmp_path, reply):
    """Discarding parsed compliance in _outcome_from_response must fail."""
    client = _Client(reply)
    reviewer = MagpieVisionReviewer(
        api_key='test-key',
        base_url=_BASE_URL,
        model='auto/gemini-4-hydrogen',
        client=client,
    )

    outcome = await reviewer.inspect(
        _input(candidate_image_path=str(_candidate(tmp_path)))
    )

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert outcome.compliance_issues == tuple(reply['compliance_issues'])
    if reply['compliance_issues']:
        assert reply['compliance_issues'][0] in outcome.reasons
    else:
        assert any(
            'platform_rule_compliant' in reason for reason in outcome.reasons
        )


@pytest.mark.parametrize('material_type', list(MaterialType))
def test_material_rubrics_include_compliance_check(material_type):
    rubric = material_reviewer._RUBRIC_BY_TYPE[material_type]

    assert '严格核对以下 6 项' in rubric
    assert '6) compliance_and_safety:' in rubric
    assert '广告法' in rubric
    assert '淘宝平台规范' in rubric
    assert '违禁/危险品' in rubric


@pytest.mark.parametrize(
    'reply',
    [
        {
            'verdict': 'pass',
            'observed_subject': '示例商品',
            'compliance_issues': ['含站外导流二维码'],
            'checks': {'compliance_and_safety': True},
        },
        {
            'verdict': 'pass',
            'observed_subject': '示例商品',
            'compliance_issues': [],
            'checks': {'compliance_and_safety': False},
        },
    ],
)
async def test_material_review_enforces_compliance_rejection(tmp_path, reply):
    """A material PASS must not override compliance issues or a false check."""
    client = _Client(reply)

    outcome = await review_material_candidate(
        item_id='example-item',
        title='示例商品',
        material_type=MaterialType.WHITE_BG,
        candidate_path=_candidate(tmp_path),
        reference_images=('https://example.com/reference.png',),
        model='auto/gemini-4-hydrogen',
        client=client,
        base_url=_BASE_URL,
        api_key='test-key',
    )

    assert outcome.verdict is AIReviewVerdict.REJECT
    assert outcome.checks['compliance_and_safety'] is reply['checks'][
        'compliance_and_safety'
    ]
    if reply['compliance_issues']:
        assert reply['compliance_issues'][0] in outcome.reasons
    else:
        assert 'compliance_and_safety' in outcome.reasons


async def test_material_prompt_requests_compliance_issues(tmp_path):
    client = _Client({
        'verdict': 'pass',
        'observed_subject': '示例商品',
        'compliance_issues': [],
        'checks': {'compliance_and_safety': True},
    })

    outcome = await review_material_candidate(
        item_id='example-item',
        title='示例商品',
        material_type=MaterialType.WHITE_BG,
        candidate_path=_candidate(tmp_path),
        reference_images=(),
        model='auto/gemini-4-hydrogen',
        client=client,
        base_url=_BASE_URL,
        api_key='test-key',
    )

    assert outcome.verdict is AIReviewVerdict.PASS
    prompt = client.calls[0]['json']['messages'][0]['content'][0]['text']
    assert 'compliance_issues' in prompt
    assert '对应6项布尔值' in prompt


async def test_complementary_square_review_allows_omitting_reference_slogans_but_rejects_garbled_text(
    tmp_path,
):
    refs = []
    for index in range(2):
        ref = tmp_path / f'ref_{index}.png'
        _write_image(ref)
        refs.append(str(ref))
    cand = _candidate(tmp_path)

    prompt = build_review_prompt(
        _input(
            candidate_image_path=str(cand),
            reference_images=tuple(refs),
            generation_method='ai',
            strict_text_check=True,
            target_aspect='1:1',
        ),
        has_reference_image=True,
        reference_count=2,
    )
    assert '允许不保留参考图中的悬浮营销文案' in prompt
    assert 'dropping floating marketing slogans' in prompt
    assert '额外严格核对' not in prompt
    assert all(
        prompt.count(key) == 1 for key in VISION_CHECK_KEYS
    )
    assert all(key in prompt for key in COMPLIANCE_CHECK_KEYS)

    clean_client = _Client({
        'verdict': 'pass',
        'original_subject': '示例粉饼',
        'candidate_subject': '同款示例粉饼',
        'subject_same': True,
        'original_text': ['ACME', '买一送一'],
        'candidate_text': ['ACME'],
        'text_same': False,
        'added_elements': [],
        'corrupted_original_text': [],
        'compliance_issues': [],
        'reasons': ['互补新角度且无悬浮营销文字'],
        'checks': {
            **{k: True for k in VISION_CHECK_KEYS},
            **{k: True for k in COMPLIANCE_CHECK_KEYS},
        },
    })
    reviewer = MagpieVisionReviewer(
        api_key='test-key',
        base_url=_BASE_URL,
        model='auto/qwen4-max',
        client=clean_client,
    )
    ok_out = await reviewer.inspect(
        _input(
            candidate_image_path=str(cand),
            reference_images=tuple(refs),
            generation_method='ai',
            strict_text_check=True,
            target_aspect='1:1',
        )
    )
    assert ok_out.verdict is AIReviewVerdict.PASS

    garbled_client = _Client({
        'verdict': 'pass',
        'original_subject': '示例粉饼',
        'candidate_subject': '同款示例粉饼',
        'subject_same': True,
        'original_text': ['ACME'],
        'candidate_text': ['ACN3'],
        'text_same': False,
        'added_elements': [],
        'corrupted_original_text': ['ACME 变成 ACN3'],
        'compliance_issues': [],
        'reasons': ['主体一致'],
        'checks': {
            **{k: True for k in VISION_CHECK_KEYS},
            **{k: True for k in COMPLIANCE_CHECK_KEYS},
        },
    })
    garbled_reviewer = MagpieVisionReviewer(
        api_key='test-key',
        base_url=_BASE_URL,
        model='auto/qwen4-max',
        client=garbled_client,
    )
    bad_out = await garbled_reviewer.inspect(
        _input(
            candidate_image_path=str(cand),
            reference_images=tuple(refs),
            generation_method='ai',
            strict_text_check=True,
            target_aspect='1:1',
        )
    )
    assert bad_out.verdict is AIReviewVerdict.REJECT
    assert 'original_text_damaged' in bad_out.reasons
