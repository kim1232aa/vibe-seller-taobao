"""Unit tests for competitor shop link/id resolution and page URLs."""

from __future__ import annotations

import pytest

from app.competitor.shop_url import (
    DEFAULT_SHOP_ENTRY_TEMPLATE,
    ShopUrlError,
    page_url,
    parse_shop_input,
)

pytestmark = pytest.mark.unit


class TestParseShopInput:
    def test_bare_id_uses_the_unverified_template(self):
        ref = parse_shop_input('123456')
        assert ref.key == 'shop-123456'
        assert ref.shop_id == '123456'
        assert ref.template_used is True
        assert ref.entry_url == DEFAULT_SHOP_ENTRY_TEMPLATE.format(
            shop_id='123456', page=1
        )

    def test_shop_host_id_is_extracted_and_url_kept_verbatim(self):
        url = 'https://shop123456.taobao.com/search.htm?orderType=hotsell_desc'
        ref = parse_shop_input(url)
        assert ref.shop_id == '123456'
        assert ref.entry_url == url
        assert ref.template_used is False
        assert ref.platform == 'taobao'

    def test_tmall_shop_host(self):
        ref = parse_shop_input('https://acme.tmall.com/category.htm')
        assert ref.platform == 'tmall'
        assert ref.shop_id is None
        assert ref.key == 'acme.tmall.com'

    def test_shop_id_from_query(self):
        ref = parse_shop_input(
            'https://shop.m.taobao.com/shop/shop_index.htm?shop_id=123456'
        )
        assert ref.shop_id == '123456'
        assert ref.key == 'shop-123456'

    def test_item_link_is_rejected_with_guidance(self):
        with pytest.raises(ShopUrlError) as exc:
            parse_shop_input(
                'https://item.taobao.com/item.htm?id=100000000001'
            )
        assert '店铺链接' in str(exc.value)

    def test_unknown_domain_is_rejected(self):
        with pytest.raises(ShopUrlError):
            parse_shop_input('https://example.com/shop/123456')

    @pytest.mark.parametrize('url', [
        'ftp://acme.taobao.com/catalog',
        'https://shop123456.taobao.com:9000/catalog',
        'https://demo@shop123456.taobao.com/catalog',
    ])
    def test_only_public_web_urls_can_be_opened(self, url):
        with pytest.raises(ShopUrlError):
            parse_shop_input(url)

    def test_empty_input_is_rejected(self):
        with pytest.raises(ShopUrlError):
            parse_shop_input('   ')

    def test_trailing_chinese_punctuation_is_trimmed(self):
        ref = parse_shop_input('https://shop123456.taobao.com/search.htm。')
        assert ref.entry_url == 'https://shop123456.taobao.com/search.htm'

    def test_env_template_override(self, monkeypatch):
        monkeypatch.setenv(
            'COMPETITOR_SHOP_ENTRY_TEMPLATE',
            'https://example.com/shop/{shop_id}/p/{page}',
        )
        ref = parse_shop_input('123456')
        assert ref.entry_url == 'https://example.com/shop/123456/p/1'


class TestPageUrl:
    def test_page_one_is_the_entry_itself(self):
        ref = parse_shop_input('https://acme.tmall.com/category.htm')
        assert page_url(ref, 1) == ref.entry_url

    def test_later_pages_add_the_configured_param(self):
        ref = parse_shop_input('https://acme.tmall.com/category.htm?x=1')
        assert page_url(ref, 3) == (
            'https://acme.tmall.com/category.htm?x=1&pageNo=3'
        )

    def test_existing_page_param_is_replaced(self):
        ref = parse_shop_input(
            'https://shop123456.taobao.com/search.htm?pageNo=1'
        )
        assert page_url(ref, 2).endswith('pageNo=2')
        assert 'pageNo=1' not in page_url(ref, 2)

    def test_template_page_placeholder(self):
        ref = parse_shop_input('123456')
        assert page_url(ref, 2).endswith('pageNo=2')

    def test_env_page_param_override(self, monkeypatch):
        monkeypatch.setenv('COMPETITOR_SHOP_PAGE_PARAM', 'page')
        ref = parse_shop_input('https://acme.tmall.com/category.htm')
        assert page_url(ref, 2).endswith('page=2')

    def test_page_below_one_is_clamped(self):
        ref = parse_shop_input('https://acme.tmall.com/category.htm')
        assert page_url(ref, 0) == ref.entry_url
