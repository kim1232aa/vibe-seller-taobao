"""Structured missing category properties for the publish UI."""

from __future__ import annotations

from playwright.async_api import async_playwright
import pytest

from app.taobao_publish.cat_prop_matching import (
    FieldMatchError,
    match_cat_prop,
    prepare_create_fields,
    read_cat_prop_matches,
)
from app.taobao_publish.payload_dto import GoodsState

pytestmark = pytest.mark.unit


def _row(name, label, **extra):
    return {
        'name': name,
        'label': label,
        'required': True,
        'dataSource': [
            {'value': 1, 'text': '棉'},
            {'value': 2, 'text': '麻'},
        ],
        **extra,
    }


def test_required_option_field_is_structured():
    match = match_cat_prop([], [_row('p-1', '主体材质')], strict=False)
    assert match.missing
    prop = match.missing_props[0]
    assert prop['name'] == 'p-1'
    assert prop['label'] == '主体材质'
    assert prop['reason'] == 'choose_required'
    assert prop['options'] == [
        {'text': '棉', 'value': 1},
        {'text': '麻', 'value': 2},
    ]
    assert prop['multiple'] is False


def test_required_without_options_is_structured():
    row = _row('p-2', '原料成分')
    row['dataSource'] = []
    match = match_cat_prop([], [row], strict=False)
    prop = match.missing_props[0]
    assert prop['reason'] == 'required_empty'
    assert prop['options'] == []


def test_strict_error_keeps_structured_props():
    with pytest.raises(FieldMatchError) as info:
        match_cat_prop([], [_row('p-3', '适用人群')])
    prop = info.value.missing_props[0]
    assert prop['name'] == 'p-3'
    assert prop['reason'] == 'choose_required'


def test_explicit_choice_wins_across_label_and_field_id():
    row = _row('p-1', '材质', uiType='select')
    match = match_cat_prop(
        [{'key': '材质', 'val': '麻'}],
        [row],
        defaults={'材质': '麻'},
        overrides={'p-1': '棉'},
    )
    assert match.values['p-1'] == {'text': '棉', 'value': 1}
    assert not match.defaulted


@pytest.mark.parametrize(
    'collected',
    [
        [{'key': '材质', 'val': '棉'}, {'key': '材质', 'val': '麻'}],
        [{'key': '材质', 'val': '棉'}, {'key': 'p-1', 'val': '麻'}],
        [{'key': '材质', 'val': '目标类目没有这个材质'}],
    ],
)
def test_conflicting_or_unmatched_source_is_not_a_blank(collected):
    row = _row('p-1', '材质', uiType='select')
    match = match_cat_prop(
        collected, [row], defaults={'p-1': '棉'}, strict=False
    )
    assert not match.values
    assert match.missing_props[0]['name'] == 'p-1'
    assert match.missing_props[0]['reason'] == 'collected_unmatched'


@pytest.mark.parametrize('explicit', [False, True])
def test_distinct_labels_never_match_as_substrings(explicit):
    row = _row(
        'p-1',
        '材质',
        uiType='select',
        dataSource=[
            {'text': '棉麻', 'value': 11},
            {'text': '涤纶', 'value': 12},
        ],
    )
    match = match_cat_prop(
        [] if explicit else [{'key': '材质', 'val': '棉'}],
        [row],
        overrides={'p-1': '棉'} if explicit else None,
        strict=False,
    )
    assert not match.values
    assert match.missing_props[0]['reason'] == (
        'override_not_in_options' if explicit else 'collected_unmatched'
    )


def test_expired_optional_default_does_not_block_publish():
    row = _row('p-2', '里料', required=False, uiType='select')
    match = match_cat_prop([], [row], defaults={'p-2': '涤纶'})
    assert not match.values
    assert not match.missing_props


@pytest.mark.parametrize('flag', ['disabled', 'readonly'])
def test_locked_required_category_value_uses_live_page_or_explains_missing(
    flag,
):
    row = _row('p-1', '材质', uiType='select', **{flag: True})
    actual = {'text': '棉', 'value': 1, 'source': 'page'}
    valid = match_cat_prop([], [row], verified_values={'p-1': actual})
    assert valid.values == {'p-1': actual}
    for live, overrides in ((None, None), (actual, {'p-1': '麻'})):
        missing = match_cat_prop(
            [],
            [row],
            verified_values={'p-1': live},
            overrides=overrides,
            strict=False,
        )
        assert missing.missing_props[0]['reason'] == 'platform_locked'
        assert missing.missing_props[0]['options'] == []


def test_blank_source_uses_default_but_expired_option_is_not_guessed():
    row = _row(
        'p-1',
        '材质',
        uiType='select',
        dataSource=[{'text': '精梳棉', 'value': 1}],
    )
    match = match_cat_prop(
        [{'key': '材质', 'val': ' '}],
        [row],
        defaults={'p-1': '棉'},
        strict=False,
    )
    assert not match.values
    assert match.missing_props[0]['reason'] == 'default_not_in_options'


@pytest.mark.asyncio
@pytest.mark.parametrize('brand_preloaded', [False, True])
async def test_brand_selection_waits_for_the_dependent_product_name(brand_preloaded):
    source = GoodsState(paramsArr=[
        {'key': '品牌', 'val': ['acme/示例牌']},
        {'key': '品名', 'val': ['示例产品型号']},
    ])
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            children = [{
                'name': 'p-20000~1', 'parent': 'p-20000', 'label': '品名',
                'uiType': 'input', 'required': True,
            }]

            async def serve(route):
                if route.request.url.endswith('/publish.htm'):
                    await route.fulfill(content_type='text/html', body='<body></body>')
                elif route.request.method == 'POST':
                    await route.fulfill(json={
                        'icmp': {'components': {'catProp': {'props': {'dataSource': children}}}},
                    })
                else:
                    await route.abort()

            await page.route('https://example.test/sell/v2/**', serve)
            await page.goto(
                'https://example.test/sell/v2/publish.htm' + ('#preloaded' if brand_preloaded else '')
            )
            await page.set_content("""
                <div id="sell-field-catProp">
                  <div id="struct-p-20000">
                    <input id="brand" role="combobox" readonly>
                  </div>
                </div>
                <div class="sell-o-select-popup-overlay" id="menu" hidden>
                  <div class="sell-o-select-options">
                    <div class="options-search"><input id="search"></div>
                    <div id="options"></div>
                  </div>
                </div>
                <script>
                  const props = {name: 'catProp', value: {}, dataSource: [{
                    name: 'p-20000', label: '品牌', uiType: 'select', required: true,
                    showSearch: true,
                    async: {
                      searchUrl: 'asyncOpt.htm?optType=taobaoBrandQuery&queryType=query&catId=1',
                      childrenUrl: 'asyncOpt.htm?optType=taobaoCatProp&editType=add&catId=1&id=p-20000&requiredKey=catProp',
                    },
                    dataSource: [{value: 22, text: '其他牌'}],
                  }]};
                  if (new URL(location.href).hash === '#preloaded') {
                    props.dataSource[0].dataSource.push({text: 'acme/示例牌', value: 23});
                  }
                  document.getElementById('sell-field-catProp').__reactFiber$test = {memoizedProps: props};
                  const menu = document.getElementById('menu');
                  document.getElementById('brand').onclick = () => {menu.hidden = false;};
                  document.getElementById('search').oninput = event => {
                    if (event.target.value !== 'acme') return;
                    const choices = document.getElementById('options');
                    for (const [text, value] of [['acme/示例牌 Plus', 24], ['acme/示例牌', 23]]) {
                      const option = document.createElement('div');
                      option.textContent = text;
                      option.onclick = async () => {
                        props.value['p-20000'] = {text, value};
                        menu.hidden = true;
                        const result = await fetch(props.dataSource[0].async.childrenUrl, {method: 'POST'});
                        const {icmp} = await result.json();
                        setTimeout(() => props.dataSource.push(...icmp.components.catProp.props.dataSource), 150);
                      };
                      choices.append(option);
                    }
                  };
                </script>
            """)
            result = await read_cat_prop_matches(page, source)
            assert result.values == {
                'p-20000': {'text': 'acme/示例牌', 'value': 23},
                'p-20000~1': '示例产品型号',
            }
            assert not result.missing_props
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_non_brand_cascade_waits_for_fresh_children_at_each_level():
    source = GoodsState(paramsArr=[
        {'key': '用途', 'val': '居家'},
        {'key': '款式', 'val': '折叠款'},
        {'key': '子型号', 'val': 'AC-06'},
    ])
    child = {
        'name': 'p-10~1', 'parent': 'p-10', 'label': '款式',
        'uiType': 'combobox', 'required': True, 'dataSource': [],
        'async': {'childrenUrl': 'asyncOpt.htm?optType=taobaoCatProp&catId=1&id=p-10~1'},
    }
    grandchild = {
        'name': 'p-10~2', 'parent': 'p-10~1', 'label': '子型号',
        'uiType': 'input', 'required': True,
    }
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()

            async def serve(route):
                url = route.request.url
                if url.endswith('/publish.htm'):
                    await route.fulfill(content_type='text/html', body='<body></body>')
                    return
                children = [grandchild] if 'id=p-10~1' in url else [child]
                await route.fulfill(json={
                    'icmp': {'components': {'catProp': {'props': {'dataSource': children}}}},
                })

            await page.route('https://example.test/sell/v2/**', serve)
            await page.goto('https://example.test/sell/v2/publish.htm')
            await page.set_content("""
                <div id="sell-field-catProp">
                  <div id="struct-p-10"><input id="usage" role="combobox" readonly></div>
                </div>
                <div class="sell-o-select-popup-overlay" id="menu" hidden>
                  <button id="home">居家</button>
                </div>
                <script>
                  const root = {
                    name: 'p-10', label: '用途', uiType: 'select', required: true,
                    dataSource: [{text: '居家', value: 11}],
                    async: {childrenUrl: 'asyncOpt.htm?optType=taobaoCatProp&catId=1&id=p-10'},
                  };
                  const props = {name: 'catProp', value: {}, dataSource: [root, {
                    name: 'p-10~1', parent: 'p-10', label: '款式', uiType: 'select',
                    dataSource: [{text: '旧款', value: 21}], required: true,
                  }, {
                    name: 'p-10~3', parent: 'p-10', label: '旧分支参数', uiType: 'input',
                  }]};
                  const field = document.getElementById('sell-field-catProp');
                  field.__reactFiber$test = {memoizedProps: props};
                  const menu = document.getElementById('menu');
                  document.getElementById('usage').onclick = () => {menu.hidden = false;};
                  async function select(row, text, value) {
                    props.value[row.name] = {text, value};
                    const request = await fetch(row.async.childrenUrl, {method: 'POST'});
                    const {icmp} = await request.json();
                    const [child] = icmp.components.catProp.props.dataSource;
                    setTimeout(() => {
                      props.dataSource = props.dataSource.filter(p => p.parent !== row.name);
                      props.dataSource.push(child);
                      const wrapper = document.createElement('div');
                      wrapper.id = `struct-${child.name}`;
                      const input = document.createElement('input');
                      input.setAttribute('role', 'combobox');
                      input.oninput = event => select(child, event.target.value, 22);
                      wrapper.append(input);
                      field.append(wrapper);
                    }, 150);
                  }
                  document.getElementById('home').onclick = () => {
                    menu.hidden = true;
                    return select(root, '居家', 11);
                  };
                </script>
            """)
            result = await prepare_create_fields(
                page, source,
                {'catProp': {'p-10~3': '旧分支值', 'templateFlag': 'keep'}},
                {'catProp': True},
                strict=False,
            )
        finally:
            await browser.close()

    assert result.values['catProp'] == {
        'p-10': {'text': '居家', 'value': 11},
        'p-10~1': {'text': '折叠款', 'value': 22},
        'p-10~2': 'AC-06',
        'templateFlag': 'keep',
    }
    assert not result.missing_props


def test_override_for_unknown_field_is_structured():
    match = match_cat_prop([], [], strict=False, overrides={'不存在': 'x'})
    prop = match.missing_props[0]
    assert prop['reason'] == 'override_unknown_field'
    assert prop['name'] == '不存在'
