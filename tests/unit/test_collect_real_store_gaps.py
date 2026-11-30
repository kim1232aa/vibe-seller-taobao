"""Unit tests for the two real-store collection gaps (category + desc).

Payload shapes here are copied from a live capture of a real item page and the
``mtop.taobao.detail.getdesc`` 6.0/7.0 answers, with every identifier, shop
name and image path replaced by placeholders.
"""

from __future__ import annotations

import pytest

from app.main_3_4.http_mtop import format_cookie_header
from app.taobao_collect import (
    category,
    collect_service,
    desc_decrypt,
    detail,
    mtop_client,
)
from app.taobao_collect.desc_decrypt import (
    extract_desc_from_getdesc,
    fetch_desc,
    session_cookies,
)
from app.taobao_publish.payload_dto import collected_detail_to_goods_state

pytestmark = pytest.mark.unit

ITEM_ID = '100000000001'

# 66 cookies / 7033 header bytes on the real store; the shape is what matters.
FULL_JAR = {
    **{f'fill_{i}': 'x' * 100 for i in range(63)},
    '_m_h5_tk': 'token_1111111111111',
    '_m_h5_tk_enc': 'enc',
    'cookie2': 'cookie-two',
}

V7_ANSWER = {
    'components': {
        'componentData': {
            'division_id': {
                'model': {'text': ''},
                'styles': {'type': 'text'},
            },
            'image_1': {
                'model': {'picUrl': '//img.alicdn.com/imgextra/i1/a.jpg'},
                'styles': {'size': {'width': '750', 'height': '1000'}},
            },
            'image_2': {
                'model': {'imgUrl': '//img.alicdn.com/imgextra/i2/b.jpg'},
                'styles': {'size': {'width': '750', 'height': '200'}},
            },
        },
        'layout': [],
    },
    'page': {'pageActions': []},
}

V6_ANSWER = {
    'sellerId': 1,
    'pcDescContent': (
        '<img src="//img.alicdn.com/imgextra/i4/c.jpg">'
        '<img src="//img.alicdn.com/imgextra/i2/d.jpg">'
    ),
    'priceDescImg': '//img.alicdn.com/imgextra/i3/e.png',
    'itemProperties': [{'name': '品名', 'value': 'widget-006'}],
    'anchors': [],
}


class _RecordingMtop:
    """Replays per-version answers and records the cookie jar it received."""

    def __init__(self, answers: dict[str, object]):
        self.answers = answers
        self.calls: list[tuple[str, dict]] = []
        self.jars: list[dict] = []

    async def __call__(self, api, version, data, cookies, *, client=None):
        self.calls.append((version, dict(data)))
        self.jars.append(dict(cookies))
        payload = self.answers.get(version)
        if payload is None:
            return mtop_client.MtopResult(
                ok=False,
                kind=mtop_client.API_ERROR,
                data=None,
                ret=(),
                error=f'MTOP returned {version} unsupported',
            )
        return mtop_client.MtopResult(
            ok=True,
            kind=mtop_client.OK,
            data=payload,
            ret=('SUCCESS::调用成功',),
            error=None,
        )


class TestCategoryFromPublishEditPage:
    async def test_reads_leaf_category_from_form_model(self):
        seen: list[str] = []

        class _EditPage:
            url = 'about:blank'

            async def goto(self, target_url, wait_until=None):
                seen.append(target_url)
                self.url = target_url

            async def evaluate(self, _js, item_id=None):
                assert item_id == ITEM_ID
                return {
                    'status': 'ok',
                    'category': {
                        'id': '200000001',
                        'name': 'acme 叶子类目',
                        'path': ['acme 一级', 'acme 二级', 'acme 叶子类目'],
                    },
                }

        page = _EditPage()
        found = await category.read_publish_category(page, ITEM_ID)
        assert seen == [
            f'https://item.upload.taobao.com/sell/v2/publish.htm'
            f'?itemId={ITEM_ID}'
        ]
        assert found == {
            'id': '200000001',
            'name': 'acme 叶子类目',
            'path': ['acme 一级', 'acme 二级', 'acme 叶子类目'],
        }

    @pytest.mark.parametrize(
        'answer',
        [
            None,
            {'status': 'unavailable'},
            {'status': 'ok', 'category': {'id': 'not-a-number'}},
            {'status': 'ok', 'category': {'id': ''}},
            {'status': 'too_large'},
        ],
    )
    async def test_never_fabricates_a_category(self, answer):
        class _Page:
            url = 'about:blank'

            async def goto(self, _u, wait_until=None):
                return None

            async def evaluate(self, _js, _id=None):
                return answer

        assert await category.read_publish_category(_Page(), ITEM_ID) is None

    async def test_enrich_category_fills_only_when_missing(self):
        class _Page:
            url = 'about:blank'

            async def goto(self, _u, wait_until=None):
                return None

            async def evaluate(self, _js, _id=None):
                return {
                    'status': 'ok',
                    'category': {'id': '200000001', 'name': 'acme 叶子类目'},
                }

        page = _Page()
        filled = await category.enrich_category(page, ITEM_ID, {})
        assert filled['category_id'] == '200000001'
        assert filled['category_name'] == 'acme 叶子类目'
        assert filled['category_source'] == 'publish_edit_page'

        kept = await category.enrich_category(
            page, ITEM_ID, {'category_id': '999'}
        )
        assert kept['category_id'] == '999'

    def test_ice_root_category_never_becomes_the_leaf(self):
        res = {
            'item': {'itemId': ITEM_ID, 'title': 'acme 商品'},
            'seller': {'shopId': '1'},
            'pcTrade': {'pcBuyParams': {'rootCatId': '50010788'}},
        }
        out = detail.normalise_ice_res(res)
        assert out['root_category_id'] == '50010788'
        assert out['category_id'] is None
        assert out['category_name'] is None


class TestGetdescBranchSelection:
    def test_session_cookies_strip_the_431_causing_header(self):
        assert len(format_cookie_header(FULL_JAR)) > 4000
        jar = session_cookies(FULL_JAR)
        assert set(jar) == {'_m_h5_tk', '_m_h5_tk_enc', 'cookie2'}
        assert len(format_cookie_header(jar)) < 200

        assert session_cookies(None) == {}
        assert session_cookies({'_m_h5_tk': 'x'}) == {'_m_h5_tk': 'x'}

    async def test_fetch_desc_sends_only_session_cookies(self, monkeypatch):
        fake = _RecordingMtop({'6.0': V6_ANSWER})
        monkeypatch.setattr(desc_decrypt.mtop_client, 'call', fake)

        result = await fetch_desc(None, ITEM_ID, cookies=FULL_JAR)

        assert result['source'] == 'mtop_6.0'
        assert result['html'] and 'imgextra/i4/c.jpg' in result['html']
        assert fake.jars[0] == session_cookies(FULL_JAR)
        assert len(format_cookie_header(fake.jars[0])) < 200

    async def test_prefers_pc_html_then_merges_v7_component_images(
        self, monkeypatch
    ):
        fake = _RecordingMtop({'6.0': V6_ANSWER, '7.0': V7_ANSWER})
        monkeypatch.setattr(desc_decrypt.mtop_client, 'call', fake)

        result = await fetch_desc(
            None, ITEM_ID, cookies=session_cookies(FULL_JAR)
        )

        # 6.0 PC HTML is the richest source and stops the walk.
        assert result['source'] == 'mtop_6.0'
        assert [v for v, _ in fake.calls] == ['6.0']
        assert result['images'] == [
            'https://img.alicdn.com/imgextra/i4/c.jpg',
            'https://img.alicdn.com/imgextra/i2/d.jpg',
            'https://img.alicdn.com/imgextra/i3/e.png',
        ]
        assert result['texts'] == ['品名: widget-006']

    async def test_v7_components_used_when_6_0_is_gone(self, monkeypatch):
        fake = _RecordingMtop({'7.0': V7_ANSWER})
        monkeypatch.setattr(desc_decrypt.mtop_client, 'call', fake)

        result = await fetch_desc(
            None, ITEM_ID, cookies=session_cookies(FULL_JAR)
        )

        assert [v for v, _ in fake.calls] == ['6.0', '1.0', '7.0']
        # 7.0 is the last resort: 6.0's HTML and 1.0 are both preferred.
        assert result['source'] == 'mtop_images'
        assert result['images'] == [
            'https://img.alicdn.com/imgextra/i1/a.jpg',
            'https://img.alicdn.com/imgextra/i2/b.jpg',
        ]

    def test_unknown_ciphertext_still_refuses_honestly(self):
        with pytest.raises(desc_decrypt.RxDecryptError, match='unverified'):
            extract_desc_from_getdesc({'enc': 'opaque-ciphertext-1234567890'})


class TestDescMergeOverThinFallback:
    @pytest.mark.parametrize('primary_name', [[], ['原始品名']])
    async def test_getdesc_properties_fill_only_missing_publish_values(
        self, monkeypatch, primary_name,
    ):
        fake = _RecordingMtop({'6.0': V6_ANSWER})
        monkeypatch.setattr(desc_decrypt.mtop_client, 'call', fake)
        collected = detail.normalise_ice_res({
            'item': {'itemId': ITEM_ID, 'title': '示例商品'},
            'props': {'groupProps': [{'基本属性': [
                {'name': '品名', 'values': primary_name},
                {'材质': '棉'},
            ]}]},
        })

        merged = await collect_service._maybe_enrich_desc(
            collected,
            None,
            ITEM_ID,
            cookies=FULL_JAR,
            client=None,
            allow_mtop_without_url=True,
        )

        assert collected_detail_to_goods_state(merged).paramsArr == [
            {'key': '品名', 'val': primary_name or ['widget-006']},
            {'key': '材质', 'val': ['棉']},
        ]
        assert merged['desc']['item_properties'] == [
            {'name': '品名', 'values': ['widget-006']},
        ]
        assert merged['desc']['html'] == V6_ANSWER['pcDescContent']
        assert [version for version, _ in fake.calls] == ['6.0']

    async def test_mtop_images_extend_a_one_image_dom_fallback(self):

        class _Page:
            url = 'about:blank'

            async def evaluate(self, _js, _arg=None):
                return None

        data = {
            'item_id': ITEM_ID,
            'pc_desc_url': '//market.m.taobao.com/app/detail-project/desc/x',
            'desc': {
                'images': ['https://img.alicdn.com/imgextra/i9/dom.webp'],
                'html': None,
                'source': 'dom_fallback',
                'dom_meta': [{'url': 'x', 'width': 310, 'height': 118}],
                'dropped_icons': 0,
            },
        }

        async def _fake_fetch(page, item_id, **_kwargs):
            return {
                'images': [
                    f'https://img.alicdn.com/imgextra/i{i}/{i}.jpg'
                    for i in range(1, 5)
                ],
                'html': '<img src="//img.alicdn.com/imgextra/i1/1.jpg">',
                'texts': [],
                'pc_url': data['pc_desc_url'],
                'source': 'mtop_6.0',
                'error': None,
            }

        original = collect_service.desc_decrypt.fetch_desc
        collect_service.desc_decrypt.fetch_desc = _fake_fetch
        try:
            merged = await collect_service._maybe_enrich_desc(
                dict(data),
                _Page(),
                ITEM_ID,
                cookies={'_m_h5_tk': 't'},
                client=None,
                allow_mtop_without_url=True,
            )
        finally:
            collect_service.desc_decrypt.fetch_desc = original

        assert len(merged['desc']['images']) == 5
        assert merged['desc']['images'][0].endswith('dom.webp')
        assert merged['desc']['html']
        assert merged['desc']['source'] == 'mtop_6.0'
        assert merged['desc']['dom_meta'][0]['width'] == 310
