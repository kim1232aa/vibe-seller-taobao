from decimal import Decimal
import json
from random import Random

import pytest

from app.taobao_publish.filters import (
    FilterConfig,
    FreightClue,
    parse_delivery_freight,
    run_filters,
)
from app.taobao_publish.fixes import (
    RESPONSE_FIXES,
    WORKER_FIXES,
    FixConfig,
    FixContext,
    FixPrice,
    apply_fix_chain,
)
from app.taobao_publish.payload_dto import (
    GoodsState,
    collected_detail_to_goods_state,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ('config', 'extra', 'reason'),
    [
        ({'black': ['示例']}, {}, '标题在黑名单中'),
        ({'brand': 'acme'}, {'brand': 'acme'}, '因为品牌[acme]被过滤'),
        ({'cat': ['9']}, {'root_category_id': '9'}, '因为类目[9]被过滤'),
        ({'cat': ['甲']}, {'category_name': '甲 > 乙'}, '因为类目[甲]被过滤'),
        ({'titleEng': {'max': 1}}, {}, '标题英文(3)大于(1)'),
        ({'jiJie': ['chun']}, {'season': '春季'}, '因为季节[春季]被过滤'),
        ({'noSku': True}, {}, '因为[没有sku]被过滤'),
        ({'notBaoYou': True}, {'free_shipping': False}, '因为[不包邮]被过滤'),
        ({'price': {'min': 11}}, {'price': 10}, '价格￥10.00命中条件'),
        (
            {'seller': '示例店'},
            {'shop_name': '示例店'},
            '因为店铺[示例店]被过滤',
        ),
        ({'title': 'ABC'}, {}, '标题含有[ABC]被过滤'),
        ({'titleMaxLen': 4}, {}, '标题过长'),
        ({'type': ['all']}, {'violation': True}, '因为[违规]被过滤'),
        (
            {'desc': '敏感词'},
            {'desc': {'html': '含敏感词'}},
            '描述含有[敏感词]被过滤',
        ),
        ({'kuCun': {'min': 3}}, {'stock': 2}, '总库存(2)少于(3)'),
        ({'sale': {'min': 3}}, {'sold': 2}, '销量(2)少于(3)'),
        ({'detailImg': {'min': 1}}, {}, '详情图数量(0)少于(1)'),
    ],
)
def test_goods_filters(config, extra, reason):
    state = GoodsState(sourceId='123', title='示例ABC', **extra)
    outcome = run_filters(state, FilterConfig(**config))
    assert not outcome.passed
    assert outcome.reasons == (reason,)
    assert outcome.filtered_state.sku == state.sku


def test_threshold_directions_and_row_filtering_are_not_interchanged():
    state = GoodsState(
        title='示例ABC',
        price='10',
        stock=3,
        sold=7,
        sku=[
            {'path': 'at-min', 'price': 10, 'store': 4},
            {'path': 'at-max', 'price': 20, 'store': 4},
            {'path': 'at-stock', 'price': 15, 'store': 3},
            {'path': 'bad-color', 'price': 15, 'store': 4},
            {'path': 'keep', 'price': 15, 'store': 4},
        ],
        description=['test-image'],
    )
    config = FilterConfig(
        price={'min': 10, 'max': 10},
        kuCun={'min': 3},
        sale={'min': 7},
        detailImg={'min': 1},
        titleEng={'max': 3},
        skuPrice={'min': 10, 'max': 20},
        skuKuCun={'min': 3},
        sku='bad',
    )
    outcome = run_filters(state, config)
    assert outcome.passed
    assert outcome.dropped_sku_paths == (
        'at-min',
        'at-max',
        'at-stock',
        'bad-color',
    )
    assert outcome.filtered_state.sku == [state.sku[-1]]
    assert len(state.sku) == 5
    assert 'sku[0]因价格(10.00)不满足(10.00)-(20.00)被过滤' in outcome.reasons
    assert 'sku含有关键字:bad' in outcome.reasons
    outcome = run_filters(state, FilterConfig(sku='bad', skuOption='goods'))
    assert not outcome.passed and outcome.dropped_sku_paths == ()
    assert not run_filters(
        state, FilterConfig(sku='-', skuOption='goods')
    ).passed
    outcome = run_filters(state, FilterConfig(skuPrice={'max': 10}))
    assert not outcome.passed and outcome.reasons[-1] == '因为[没有sku]被过滤'
    assert run_filters(GoodsState(sku=[{'path': 'a', 'store': 0}])).passed
    # Round-tripping FilterConfig defaults or full UI dict must not drop 0-value SKUs.
    round_trip = FilterConfig.model_validate(FilterConfig().model_dump())
    assert run_filters(
        GoodsState(sku=[{'path': 'a', 'price': 0, 'store': 0}]), round_trip
    ).passed
    # Season substring & brandName alias checks.
    assert not run_filters(
        GoodsState(
            title='示例',
            paramsArr=[{'key': '上市年份季节', 'val': '2025年春季'}],
        ),
        FilterConfig(jiJie=['chun']),
    ).passed


def test_sku_text_from_collector_and_blacklist_is_preserved():
    state = collected_detail_to_goods_state({
        'item_id': '123',
        'sku_props': [{'pid': '9', 'values': [{'vid': '8', 'name': '红色'}]}],
        'skus': [{'skuId': '456', 'propPath': '9:8', 'price': '4'}],
    })
    outcome = run_filters(state, FilterConfig(black='红色'))
    assert not outcome.passed and outcome.reasons == ('sku含有关键字:红色',)


def test_fixes_are_non_destructive_and_report_their_actual_evidence():
    state = GoodsState(
        sourceId='123',
        title='acme 【删除】 X9 绿 蓝 后缀',
        brand='acme',
        cateId='9',
        price='10.00',
        notes='keep',
        sku=[{'path': '红', 'price': 2000, 'store': 0, 'skuId': '456'}],
        mainImage=['//img.alicdn.com/imgextra/acme.jpg_800x800.jpg'],
        threeToFourImage=['https://example.com/a.jpg?required=1'],
        description=[{'type': 'image', 'url': '//img.alicdn.com/acme.jpg'}],
        paramsArr=[{'key': '品牌', 'val': 'acme'}],
    )
    config = FixConfig(
        formatTitle={
            'prefix': '新',
            'suffix': '尾',
            'replace': [{'old': '绿', 'new': '红'}],
            'delete': '后缀',
            'deleteType': ['brand', 'space', 'number', 'abc', '【】'],
        },
        taobaoNoBrand=1,
        category_map={'9': {'r_cat_id': '8'}},
        outer_id='SAMPLE',
        strip_cdn_suffix=True,
        editPrice={'add': '1.25'},
        sku_price_unit='fen',
        response_values={'FixLocation': {'send_city': '杭州'}},
    )
    result = apply_fix_chain(state, config)
    assert len(WORKER_FIXES) == 11 and len(RESPONSE_FIXES) == 25
    assert result.state.title == '新红蓝尾'
    assert result.state.cateId == '8' and result.state.huoHao == 'SAMPLE'
    assert result.state.price == '11.25'
    assert result.state.sku == [{**state.sku[0], 'price': '21.25'}]
    assert result.state.send_city == '杭州'
    assert result.payload['imageInfo'] == {
        'mainImage': ['https://img.alicdn.com/imgextra/acme.jpg'],
        'threeToFourImage': state.threeToFourImage,
        'threeToFourImages': state.threeToFourImage,
    }
    assert json.loads(result.payload['descInfo']['image'])[0]['url'].startswith(
        'https:'
    )
    assert json.loads(result.payload['baseInfo']['params']) == {
        '品牌': '无品牌'
    }
    assert state.cateId == '9' and state.paramsArr[0]['val'] == 'acme'
    assert any('FixLocation' in item for item in result.unverified)
    assert FixPrice('1.25', target_unit='fen') == 125


def test_fix_three_four_accepts_the_observed_plural_key():
    url = 'https://img.alicdn.com/vertical.jpg'
    state = GoodsState(threeToFourImages=[url])
    fixed = apply_fix_chain(state)
    assert fixed.state.threeToFourImage == [url]
    assert fixed.payload['imageInfo']['threeToFourImages'] == [url]
    assert 'FixThreeToFourImages' in fixed.applied
    assert any('FixBindProp' in note for note in fixed.unverified)
    assert not any('FixTm' in note for note in fixed.unverified)
    blocked = apply_fix_chain(state, {'release_images': {'IsThreeFourImage': False}})
    assert not blocked.state.threeToFourImage


def test_response_strategies_are_opt_in_and_title_randomness_is_injectable():
    state = GoodsState(title='abc', price=0, sku=[{'path': 'a', 'price': 0}])
    assert apply_fix_chain(state).state == state
    conf = FixConfig(formatTitle={'rand': 2, 'rand_chars': 'X'})
    context = FixContext(rng=Random(4))
    assert (
        apply_fix_chain(state, conf, context=context).state.title.count('X')
        == 2
    )
    bad = FixConfig(formatTitle={'rand': 2})
    result = apply_fix_chain(state, bad)
    assert result.state.title == 'abc'
    assert any('rand_chars' in message for message in result.unverified)
    assert FixPrice(' ￥12.50 ') == '12.50'
    brand_fix = apply_fix_chain(
        GoodsState(
            title='acme上衣', group_props=[{'name': '品牌', 'values': ['acme']}]
        ),
        FixConfig(
            brandName='强制设置为无品牌', formatTitle={'deleteType': ['brand']}
        ),
    )
    assert brand_fix.state.title == '上衣'
    assert (
        json.loads(brand_fix.payload['baseInfo']['params'])['品牌'] == '无品牌'
    )


@pytest.mark.parametrize(
    ('extra', 'expected_passed'),
    [
        # Explicit boolean priority over delivery.freight
        (
            {'free_shipping': False, 'delivery': {'freight': '快递: 免运费'}},
            False,
        ),
        ({'delivery': {'freeShipping': False, 'freight': '快递: 0.00'}}, False),
        ({'free_shipping': True, 'delivery': {'freight': '快递: 10.00'}}, True),
        ({'delivery': {'isBaoYou': True, 'freight': '不包邮'}}, True),
        ({'delivery': {'baoYou': True, 'freight': '运费15元'}}, True),
        (
            {
                'free_shipping': True,
                'delivery': {'freeShipping': False, 'freight': '快递: 免运费'},
            },
            False,
        ),
        (
            {
                'free_shipping': None,
                'delivery': {'isBaoYou': 'false', 'freight': '快递: 10.00'},
            },
            False,
        ),
        # Explicit freight amounts -> filtered
        ({'delivery': {'freight': '快递: 10.00'}}, False),
        ({'delivery': {'freight': '快递：¥12.50'}}, False),
        ({'delivery': {'freight': '运费 8 元'}}, False),
        ({'delivery': {'freight': 'EMS: 20.00'}}, False),
        ({'delivery': {'freight': '快递: 8.00 - 15.00'}}, False),
        ({'delivery': {'freight': '0.50'}}, False),
        ({'delivery': {'freight': 10}}, False),
        ({'delivery': {'freight': Decimal('12.50')}}, False),
        # Zero freight & explicit free shipping -> passed
        ({'delivery': {'freight': '快递: 0.00'}}, True),
        ({'delivery': {'freight': '快递: ¥0'}}, True),
        ({'delivery': {'freight': '0元'}}, True),
        ({'delivery': {'freight': '0'}}, True),
        ({'delivery': {'freight': 0}}, True),
        ({'delivery': {'freight': 0.0}}, True),
        ({'delivery': {'freight': '快递: 免运费'}}, True),
        ({'delivery': {'freight': '全场包邮'}}, True),
        ({'delivery': {'freight': '全国包邮'}}, True),
        ({'delivery': {'freight': '卖家承担运费'}}, True),
        # Explicit not-free-shipping text -> filtered
        ({'delivery': {'freight': '不包邮'}}, False),
        ({'delivery': {'freight': '快递: 不包邮'}}, False),
        ({'delivery': {'freight': '不免运费'}}, False),
        ({'delivery': {'freight': '运费到付'}}, False),
        ({'delivery': {'freight': '买家承担运费'}}, False),
        ({'delivery': {'freight': '运费另计'}}, False),
        # Conditional / regional -> not treated as charged -> passed
        ({'delivery': {'freight': '满99包邮'}}, True),
        ({'delivery': {'freight': '满88元免运费'}}, True),
        ({'delivery': {'freight': '满2件包邮'}}, True),
        ({'delivery': {'freight': '部分地区包邮'}}, True),
        ({'delivery': {'freight': '偏远地区不包邮'}}, True),
        ({'delivery': {'freight': '新疆西藏不包邮'}}, True),
        ({'delivery': {'freight': '免运费（偏远地区除外）'}}, True),
        ({'delivery': {'freight': '江浙沪包邮'}}, True),
        ({'delivery': {'freight': '按地区计费'}}, True),
        ({'delivery': {'freight': '快递: 0.00 - 15.00'}}, True),
        ({'delivery': {'freight': '快递: 免运费, EMS: 20.00'}}, True),
        # Unknown / missing / non-freight numbers -> not treated as charged
        ({}, True),
        ({'delivery': {}}, True),
        ({'delivery': {'freight': None}}, True),
        ({'delivery': {'freight': ''}}, True),
        ({'delivery': {'freight': '   '}}, True),
        ({'delivery': {'freight': '--'}}, True),
        ({'delivery': {'freight': '联系客服确认运费'}}, True),
        ({'delivery': {'freight': '48小时内发货'}}, True),
        ({'delivery': {'freight': '快递: -5.00'}}, True),
        ({'delivery': {'freight': True}}, True),
        ({'delivery': {'freight': False}}, True),
        ({'delivery': {'freight': float('nan')}}, True),
    ],
)
def test_filter_not_bao_you_uses_bool_priority_and_delivery_freight(
    extra, expected_passed
):
    state = GoodsState(sourceId='123', title='示例', **extra)
    outcome = run_filters(state, FilterConfig(notBaoYou=True))
    assert outcome.passed is expected_passed
    if expected_passed:
        assert outcome.reasons == ()
    else:
        assert outcome.reasons == ('因为[不包邮]被过滤',)


def test_filter_not_bao_you_disabled_and_collector_roundtrip():
    paid_state = collected_detail_to_goods_state({
        'item_id': '123',
        'title': '示例',
        'delivery': {'freight': '快递: 10.00'},
    })
    assert run_filters(paid_state, FilterConfig(notBaoYou=False)).passed
    assert run_filters(
        GoodsState(
            sourceId='123',
            title='示例',
            free_shipping=False,
            delivery={'freight': '不包邮'},
        ),
        FilterConfig(),
    ).passed
    paid_outcome = run_filters(paid_state, FilterConfig(notBaoYou=True))
    assert not paid_outcome.passed
    assert paid_outcome.reasons == ('因为[不包邮]被过滤',)

    # Buyer-page free freight clue only passes precheck; never invents yunFei.
    free_state = collected_detail_to_goods_state({
        'item_id': '124',
        'title': '示例',
        'delivery': {'freight': '快递: 免运费'},
    })
    free_outcome = run_filters(free_state, FilterConfig(notBaoYou=True))
    assert free_outcome.passed
    assert getattr(free_outcome.filtered_state, 'yunFei', None) is None
    fixed = apply_fix_chain(free_outcome.filtered_state)
    assert getattr(fixed.state, 'yunFei', None) is None
    assert 'yunFei' not in fixed.payload


@pytest.mark.parametrize(
    ('raw_freight', 'expected'),
    [
        # Explicit paid / not-free clues
        ('快递: 10.00', FreightClue.CHARGED),
        ('快递：¥12.50', FreightClue.CHARGED),
        ('运费10', FreightClue.CHARGED),
        ('EMS: 20.00', FreightClue.CHARGED),
        ('快递: 8.00 - 15.00', FreightClue.CHARGED),
        ('0.50', FreightClue.CHARGED),
        (10, FreightClue.CHARGED),
        (Decimal('12.50'), FreightClue.CHARGED),
        ('不包邮', FreightClue.CHARGED),
        ('快递: 不包邮', FreightClue.CHARGED),
        ('不免运费', FreightClue.CHARGED),
        ('非包邮', FreightClue.CHARGED),
        ('运费到付', FreightClue.CHARGED),
        ('买家承担运费', FreightClue.CHARGED),
        # Explicit free clues
        ('快递: 免运费', FreightClue.FREE),
        ('免运费', FreightClue.FREE),
        ('快递: 包邮', FreightClue.FREE),
        ('全场包邮', FreightClue.FREE),
        ('全国包邮', FreightClue.FREE),
        ('零运费', FreightClue.FREE),
        ('快递: 0.00', FreightClue.FREE),
        ('快递: ¥0', FreightClue.FREE),
        ('0元', FreightClue.FREE),
        ('0', FreightClue.FREE),
        (0, FreightClue.FREE),
        (0.0, FreightClue.FREE),
        (Decimal('0.00'), FreightClue.FREE),
        # Conditional / regional / unknown clues (never free, never charged)
        ('满99包邮', FreightClue.UNKNOWN),
        ('满88元免运费', FreightClue.UNKNOWN),
        ('2件起包邮', FreightClue.UNKNOWN),
        ('部分地区包邮', FreightClue.UNKNOWN),
        ('偏远地区不包邮', FreightClue.UNKNOWN),
        ('新疆西藏不包邮', FreightClue.UNKNOWN),
        ('免运费（偏远地区除外）', FreightClue.UNKNOWN),
        ('除港澳台外包邮', FreightClue.UNKNOWN),
        ('江浙沪包邮', FreightClue.UNKNOWN),
        ('按地区计费', FreightClue.UNKNOWN),
        ('有包邮及不包邮地区', FreightClue.UNKNOWN),
        ('快递: 0.00 - 15.00', FreightClue.UNKNOWN),
        ('快递: 免运费, EMS: 20.00', FreightClue.UNKNOWN),
        (None, FreightClue.UNKNOWN),
        ('', FreightClue.UNKNOWN),
        ('暂无运费信息', FreightClue.UNKNOWN),
        ('48小时内发货', FreightClue.UNKNOWN),
        ('快递: -5.00', FreightClue.UNKNOWN),
        (-5, FreightClue.UNKNOWN),
        (True, FreightClue.UNKNOWN),
        (False, FreightClue.UNKNOWN),
        (float('nan'), FreightClue.UNKNOWN),
        (float('inf'), FreightClue.UNKNOWN),
    ],
)
def test_parse_delivery_freight_tri_state(raw_freight, expected):
    assert parse_delivery_freight(raw_freight) is expected
