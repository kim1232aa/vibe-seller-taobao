"""F1 类目核对与合规建议的离线单元测试（禁止错放绕过）。"""

import pytest

from app.taobao_publish.category_fallback import (
    GRANT_ERROR_MESSAGES,
    RISK_NOTICE,
    CategoryFallbackConfig,
    apply_category_fallback,
    check_category,
    matched_keywords,
    parse_grant_brands,
    parse_grant_categories,
    product_text_from_state,
)
from app.taobao_publish.fixes import FixConfig, apply_fix_chain
from app.taobao_publish.payload_dto import GoodsState

pytestmark = pytest.mark.unit


def _whitelist() -> list[dict]:
    return [
        {'cat_id': '50008888', 'cat_name': '半身裙', 'leaf': True},
        {'cat_id': '50009999', 'cat_name': '女包', 'leaf': True},
        {'cat_id': '50007777', 'cat_name': '女装大类', 'leaf': False},
    ]


def _config(**extra) -> CategoryFallbackConfig:
    return CategoryFallbackConfig.model_validate({
        'enabled': True,
        'whitelist': _whitelist(),
        **extra,
    })


def _state(cate_id='50012345', title='示例纯棉半身裙') -> GoodsState:
    return GoodsState(sourceId='100000000001', title=title, cateId=cate_id)


def test_default_off_is_noop():
    state = _state()
    assert apply_category_fallback(state, None) is state
    off = CategoryFallbackConfig()
    assert apply_category_fallback(state, off) is state
    assert check_category('50012345', off).rule == 'disabled'


def test_authorized_and_matching_keeps_category():
    decision = check_category(
        '50008888', _config(), product_text='示例纯棉半身裙'
    )
    assert decision.rule == 'ok'
    assert decision.authorized
    assert not decision.applied
    assert '半身裙' in decision.matched_keywords


def test_authorized_but_mismatch_flags_for_human():
    decision = check_category(
        '50009999', _config(), product_text='示例纯棉半身裙'
    )
    assert decision.rule == 'authorized_mismatch'
    assert decision.authorized
    assert not decision.applied
    assert decision.replacement_cat_id is None
    assert decision.guidance


def test_unauthorized_suggests_matching_authorized_only():
    decision = check_category(
        '50012345', _config(), product_text='示例纯棉半身裙'
    )
    assert decision.rule == 'suggest'
    assert decision.suggested
    assert not decision.applied
    assert decision.replacement_cat_id == '50008888'
    assert decision.candidate_count == 1


def test_suggestion_does_not_rewrite_category_until_confirmed():
    state = _state()
    config = _config()
    updated = apply_category_fallback(state, config)
    decision = updated.model_dump()['categoryFallback']
    assert decision['rule'] == 'suggest'
    assert updated.cateId == '50012345'


def test_best_match_is_deterministic_not_random():
    whitelist = [
        {'cat_id': '50008888', 'cat_name': '半身裙', 'leaf': True,
         'keywords': ['裙', '半身裙']},
        {'cat_id': '50009999', 'cat_name': '裙装', 'leaf': True,
         'keywords': ['裙']},
    ]
    config = CategoryFallbackConfig.model_validate({
        'enabled': True, 'whitelist': whitelist,
    })
    for _ in range(5):
        decision = check_category(
            '50012345', config, product_text='示例半身裙'
        )
        assert decision.replacement_cat_id == '50008888'
        assert len(decision.matched_keywords) == 2


def test_no_matching_candidate_gives_guidance_not_misplace():
    decision = check_category(
        '50012345', _config(), product_text='示例不锈钢螺丝'
    )
    assert decision.rule == 'no_match'
    assert not decision.applied
    assert decision.replacement_cat_id is None
    assert '纠正' in decision.guidance
    assert '申请' in decision.guidance
    assert '不相干' in decision.guidance


def test_selected_cat_must_be_authorized_and_matching():
    ok = check_category(
        '50012345', _config(selected_cat_id='50008888'),
        product_text='示例纯棉半身裙',
    )
    assert ok.rule == 'confirmed'
    assert ok.applied
    mismatch = check_category(
        '50012345', _config(selected_cat_id='50009999'),
        product_text='示例纯棉半身裙',
    )
    assert mismatch.rule == 'mismatch'
    assert not mismatch.applied
    outside = check_category(
        '50012345', _config(selected_cat_id='50000001'),
        product_text='示例纯棉半身裙',
    )
    assert outside.rule == 'not_granted'
    assert not outside.applied


def test_preset_must_be_authorized_and_matching():
    ok = check_category(
        '50012345',
        _config(presets=[{'target_cat_id': '50012345', 'r_cat_id': '50008888'}]),
        product_text='示例纯棉半身裙',
    )
    assert ok.rule == 'preset'
    assert ok.applied
    mismatch = check_category(
        '50012345',
        _config(presets=[{'target_cat_id': '50012345', 'r_cat_id': '50009999'}]),
        product_text='示例纯棉半身裙',
    )
    assert mismatch.rule == 'mismatch'
    assert not mismatch.applied
    outside = check_category(
        '50012345',
        _config(presets=[{'target_cat_id': '50012345', 'r_cat_id': '50000001'}]),
        product_text='示例纯棉半身裙',
    )
    assert outside.rule == 'not_granted'


def test_brand_not_granted():
    config = _config(
        brand_id='9003', brands=[{'brand_id': '9001', 'brand_name': 'acme'}]
    )
    decision = check_category('50012345', config, product_text='示例半身裙')
    assert decision.rule == 'not_granted'
    assert '错放无权限' in decision.reason


def test_empty_whitelist_and_bad_target():
    empty = CategoryFallbackConfig(enabled=True)
    assert check_category('50012345', empty).rule == 'no_whitelist'
    bad = check_category('abc', _config())
    assert bad.rule == 'invalid_target'
    assert bad.error_code == '40007'
    assert GRANT_ERROR_MESSAGES['40007'] == '传入指定类目错误'
    assert check_category(None, _config()).rule == 'invalid_target'


def test_parse_grant_categories_tolerates_unknown_shape():
    data = {'data': {'result': {'grantCats': [
        {'catId': 50008888, 'catName': '半身裙', 'isLeaf': 1,
         'catNamePath': '女装/半身裙', 'brandId': '9001',
         'keywords': ['裙', '半身裙']},
        {'catId': 50008888, 'catName': '重复行', 'isLeaf': 1,
         'brandId': '9001'},
        {'catName': '无 ID 行'},
    ]}}}
    rows = parse_grant_categories(data)
    assert len(rows) == 1
    assert rows[0].cat_id == '50008888'
    assert rows[0].leaf is True
    assert rows[0].keywords == ['裙', '半身裙']
    assert parse_grant_categories(None) == []


def test_parse_grant_brands_shapes():
    data = {'data': {'brands': [
        {'brandId': '9001', 'brandName': 'acme', 'grantType': 1},
        {'brand_id': 9002, 'brand_name': 'widget'},
    ]}}
    rows = parse_grant_brands(data)
    assert [row.brand_id for row in rows] == ['9001', '9002']


def test_product_text_from_state():
    state = GoodsState(
        sourceId='100000000001', title='示例半身裙',
        paramsArr=[{'key': '面料', 'val': '棉'}],
        source_detail={'category_name': '女装'},
    )
    text = product_text_from_state(state)
    assert '示例半身裙' in text
    assert '棉' in text
    assert '女装' in text


def test_matched_keywords_heuristic():
    entry = parse_grant_categories(
        {'data': [{'catId': '50008888', 'catName': '半身裙',
                   'catNamePath': '女装/半身裙'}]}
    )[0]
    assert matched_keywords(entry, '示例纯棉半身裙') == ['半身裙']
    assert matched_keywords(entry, '示例螺丝') == []
    assert matched_keywords(entry, '') == []


def test_fix_chain_confirmed_rewrites_cate():
    state = _state()
    config = FixConfig.model_validate({
        'categoryFallback': {
            'enabled': True, 'whitelist': _whitelist(),
            'selected_cat_id': '50008888',
        },
    })
    result = apply_fix_chain(state, config)
    decision = result.state.model_dump()['categoryFallback']
    assert decision['rule'] == 'confirmed'
    assert result.state.cateId == '50008888'
    assert result.payload['baseInfo']['cateId'] == '50008888'
    assert 'fixCatFallback' in result.applied
    assert 'categoryFallback' not in result.payload


def test_fix_chain_suggest_keeps_cate():
    state = _state()
    config = FixConfig.model_validate({
        'categoryFallback': {'enabled': True, 'whitelist': _whitelist()},
    })
    result = apply_fix_chain(state, config)
    decision = result.state.model_dump()['categoryFallback']
    assert decision['rule'] == 'suggest'
    assert result.state.cateId == '50012345'
    assert result.payload['baseInfo']['cateId'] == '50012345'


def test_fix_chain_default_off_unchanged():
    state = _state()
    result = apply_fix_chain(state, FixConfig())
    assert result.state.cateId == '50012345'
    assert 'categoryFallback' not in result.state.model_dump()
    assert 'fixCatFallback' not in result.applied


def test_risk_notice_forbids_misplacement():
    assert '不相干' in RISK_NOTICE
    assert '绕过' in RISK_NOTICE
    assert '一级类目商品数有上限' in RISK_NOTICE
