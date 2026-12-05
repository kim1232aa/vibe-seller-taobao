"""Unit tests for Free Studio G2 reference control & size/tier filtering."""

from __future__ import annotations

import pytest

from app.free_studio import FreeStudioError
from app.free_studio.reference_control import (
    DEFAULT_REFERENCE_STRENGTHS,
    VALID_REFERENCE_USAGES,
    build_reference_instruction,
    get_reference_strength_tone,
    get_reference_usage_label,
    inject_reference_instruction,
    normalize_reference_strengths,
    normalize_reference_usage,
)
from app.free_studio.sizes import (
    get_model_capabilities,
    validate_model_size_selection,
)

pytestmark = pytest.mark.unit


def test_reference_usage_labels_and_normalization():
    assert VALID_REFERENCE_USAGES == (
        'general',
        'person',
        'style',
        'pose',
        'composition',
        'product',
    )
    assert get_reference_usage_label('person') == '人物参考'
    assert get_reference_usage_label('style') == '风格参考'
    assert get_reference_usage_label('pose') == '姿势参考'
    assert get_reference_usage_label('composition') == '构图参考'
    assert get_reference_usage_label('product') == '产品参考'
    assert get_reference_usage_label('general') == '通用参考'
    assert get_reference_usage_label('unknown') == '通用参考'
    assert get_reference_usage_label('product', short=True) == '产品'
    assert normalize_reference_usage(' PERSON ') == 'person'
    assert normalize_reference_usage(123) == 'general'


def test_reference_strengths_clamping_and_tones():
    norm = normalize_reference_strengths({
        'person': 120,
        'style': -10,
        'pose': 54.6,
        'composition': 'bad',
        'product': True,
    })
    assert norm == {
        'person': 100,
        'style': 0,
        'pose': 55,
        'composition': DEFAULT_REFERENCE_STRENGTHS['composition'],
        'product': DEFAULT_REFERENCE_STRENGTHS['product'],
        'general': DEFAULT_REFERENCE_STRENGTHS['general'],
    }
    assert get_reference_strength_tone(80) == '强一致，尽量贴近参考图'
    assert get_reference_strength_tone(55) == '中等参考，保留主要特征'
    assert get_reference_strength_tone(25) == '轻度参考，只取关键方向'
    assert get_reference_strength_tone(24) == '弱参考，优先服从文字描述'


def test_build_and_inject_reference_instruction():
    assert build_reference_instruction([], None) == ''
    assert inject_reference_instruction('  纯文生图  ', []) == '纯文生图'

    refs = [
        {'name': 'model.png', 'usage': 'person'},
        {'name': 'bag.png', 'usage': 'product'},
        {'name': 'bg.png', 'usage': 'style'},
    ]
    strengths = {
        'person': 95,
        'style': 40,
        'pose': 60,
        'composition': 15,
        'product': 90,
        'general': 75,
    }
    text = build_reference_instruction(refs, strengths)
    assert '[参考图控制]' in text
    assert '1. 人物参考（model.png）' in text
    assert '2. 产品参考（bag.png）' in text
    assert '3. 风格参考（bg.png）' in text
    assert '[人物一致性] 95/100，强一致，尽量贴近参考图' in text
    assert '[风格相似度] 40/100，轻度参考，只取关键方向' in text
    assert '[姿势相似度] 60/100，中等参考，保留主要特征' in text
    assert '[构图相似度] 15/100，弱参考，优先服从文字描述' in text
    assert '[产品一致性] 90/100，强一致，尽量贴近参考图' in text
    assert '[通用参考度] 75/100，中等参考，保留主要特征' in text

    combined = inject_reference_instruction('换到海边阳光场景', refs, strengths)
    assert combined.startswith('[参考图控制]')
    assert combined.endswith('换到海边阳光场景')


def test_size_filtering_matches_model_image_sizes_contract():
    # Seedream 4.5 allows 2K and 4K, rejects 1K, and 4K rejects 3:4
    caps_45 = get_model_capabilities('doubao-seedream-4-5')
    assert [r['value'] for r in caps_45['resolutions']] == ['2k', '4k']
    with pytest.raises(FreeStudioError) as err_1k:
        validate_model_size_selection('doubao-seedream-4-5', '1k', '1:1')
    assert err_1k.value.code == 'invalid_size_combination'
    with pytest.raises(FreeStudioError) as err_34:
        validate_model_size_selection('doubao-seedream-4-5', '4k', '3:4')
    assert err_34.value.code == 'invalid_size_combination'
    size, aspect, px = validate_model_size_selection(
        'doubao-seedream-4-5', '4k', '16:9'
    )
    assert (size, aspect, px) == ('4k', '16:9', (5404, 3040))

    # Seedream 5.0 Lite allows 2K and 3K only (1K/4K illegal)
    caps_5l = get_model_capabilities('example:doubao-seedream-5-0-lite-260128')
    assert [r['value'] for r in caps_5l['resolutions']] == ['2k', '3k']
    with pytest.raises(FreeStudioError):
        validate_model_size_selection('doubao-seedream-5-0-lite', '4k', '1:1')

    # Seedream 5 Pro 1K only supports 1:1
    with pytest.raises(FreeStudioError):
        validate_model_size_selection('seedream-5-pro', '1k', '16:9')
    assert validate_model_size_selection('seedream-5-pro', '1k', '1:1') == (
        '1k',
        '1:1',
        (1024, 1024),
    )

    # Qwen Image 2.0 allows official recommended ('rec') only
    caps_qwen = get_model_capabilities('external:qwen/qwen-image-2.0-pro')
    assert [r['value'] for r in caps_qwen['resolutions']] == ['rec']
    with pytest.raises(FreeStudioError):
        validate_model_size_selection('qwen/qwen-image-2.0-pro', '4k', '1:1')
    assert validate_model_size_selection('qwen/qwen-image-2.0-pro', 'rec', '3:4') == (
        'rec',
        '3:4',
        (1728, 2368),
    )

    # Seedance video model is rejected
    with pytest.raises(FreeStudioError) as err_vid:
        validate_model_size_selection('doubao_seedance_2_fast', '2k', '3:4')
    assert err_vid.value.code == 'video_model_unsupported'
