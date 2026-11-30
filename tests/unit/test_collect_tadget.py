"""Offline unit tests for ``app.taobao_collect.tadget``."""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from app.taobao_collect.tadget import (
    TADGET_URL,
    PageResult,
    TadgetError,
    batch_query_url,
    dir_tree_url,
    extract_payload,
    fetch_via_page,
)

pytestmark = pytest.mark.unit


class FakePage:
    """Minimal fake Playwright page recording navigation and read calls."""

    def __init__(
        self,
        *,
        body_text: str = '',
        html_content: str = '',
        redirect_url: str | None = None,
        goto_error: Exception | None = None,
        read_error: Exception | None = None,
    ) -> None:
        self.url = 'about:blank'
        self._body_text = body_text
        self._html_content = html_content
        self._redirect_url = redirect_url
        self._goto_error = goto_error
        self._read_error = read_error
        self.calls: list[tuple[Any, ...]] = []

    async def goto(self, url: str, *, wait_until: str | None = None) -> None:
        self.calls.append(('goto', url, wait_until))
        if self._goto_error is not None:
            raise self._goto_error
        self.url = self._redirect_url or url

    async def inner_text(self, selector: str) -> str:
        self.calls.append(('inner_text', selector))
        if self._read_error is not None:
            raise self._read_error
        return self._body_text

    async def content(self) -> str:
        self.calls.append(('content',))
        if self._read_error is not None:
            raise self._read_error
        return self._html_content


class TestTadgetUrls:
    """Verify tadget URL assembly, escaping, and token validation."""

    def test_batch_query_url_required_params_and_defaults(self):
        url = batch_query_url(tb_token='tok_acme_01')
        assert url.startswith(f'{TADGET_URL}?')
        qs = parse_qs(urlsplit(url).query, keep_blank_values=True)
        assert qs == {
            'cmd': ['json_batch_query'],
            '_input_charset': ['utf-8'],
            'ignore_cat': ['0'],
            'order_by': ['0'],
            'page': ['1'],
            'client_type': ['0'],
            'deleted': ['0'],
            'status': ['0'],
            'type': ['1'],
            '_tb_token_': ['tok_acme_01'],
        }
        assert 'cat_id' not in qs
        assert 'key' not in qs
        assert 'sign' not in qs

    def test_batch_query_url_optional_cat_id_and_key_escaped(self):
        url = batch_query_url(
            tb_token='tok+a/b&c=d',
            page=3,
            cat_id='100/200&x=1',
            key='连衣裙 & 夏/2026?k=v#1',
        )
        raw_query = urlsplit(url).query
        assert '_tb_token_=tok%2Ba%2Fb%26c%3Dd' in raw_query
        assert 'cat_id=100%2F200%26x%3D1' in raw_query
        expected_key = (
            'key=%E8%BF%9E%E8%A1%A3%E8%A3%99%20%26%20'
            '%E5%A4%8F%2F2026%3Fk%3Dv%231'
        )
        assert expected_key in raw_query
        qs = parse_qs(raw_query)
        assert qs['cmd'] == ['json_batch_query']
        assert qs['page'] == ['3']
        assert qs['cat_id'] == ['100/200&x=1']
        assert qs['key'] == ['连衣裙 & 夏/2026?k=v#1']
        assert qs['_tb_token_'] == ['tok+a/b&c=d']

    def test_batch_query_url_preserves_zero_cat_id(self):
        url = batch_query_url(tb_token='tok_acme_01', cat_id=0)
        qs = parse_qs(urlsplit(url).query)
        assert qs['cat_id'] == ['0']

    @pytest.mark.parametrize('bad_cat', [True, 1.5, ['1']])
    def test_batch_query_url_rejects_invalid_cat_id(self, bad_cat):
        with pytest.raises(ValueError, match='cat_id'):
            batch_query_url(tb_token='tok_acme_01', cat_id=bad_cat)

    def test_batch_query_url_strips_surrounding_token_whitespace(self):
        url = batch_query_url(tb_token='  tok_acme_01\n')
        qs = parse_qs(urlsplit(url).query)
        assert qs['_tb_token_'] == ['tok_acme_01']

    @pytest.mark.parametrize('bad_token', ['', '   ', '\t\n'])
    def test_batch_query_url_rejects_empty_token(self, bad_token):
        with pytest.raises(ValueError, match='tb_token'):
            batch_query_url(tb_token=bad_token)

    @pytest.mark.parametrize('bad_page', [0, -1, True])
    def test_batch_query_url_rejects_invalid_page(self, bad_page):
        with pytest.raises(ValueError, match='page'):
            batch_query_url(tb_token='tok_acme_01', page=bad_page)

    def test_dir_tree_url_exact_and_escaped(self):
        url = dir_tree_url(tb_token='tok_acme_01')
        assert url == (
            f'{TADGET_URL}?cmd=json_dirTree_query&count=true'
            '&_input_charset=utf-8&_tb_token_=tok_acme_01'
        )

        escaped = dir_tree_url(tb_token='a&b=c/d+e')
        raw_query = urlsplit(escaped).query
        assert '_tb_token_=a%26b%3Dc%2Fd%2Be' in raw_query
        qs = parse_qs(raw_query)
        assert qs['_tb_token_'] == ['a&b=c/d+e']

    @pytest.mark.parametrize('bad_token', ['', '  '])
    def test_dir_tree_url_rejects_empty_token(self, bad_token):
        with pytest.raises(ValueError, match='tb_token'):
            dir_tree_url(tb_token=bad_token)


class TestExtractPayload:
    """Verify pure JSON, JSONP, BOM/whitespace parsing and safe errors."""

    def test_extracts_pure_json_picture_space_sample(self):
        sample = {
            'success': True,
            'module': {
                'file_module': [
                    {
                        'pictureId': '100000000001',
                        'picturePath': 'i4/200000001/O1CN01example.jpg',
                        'name': 'widget-006.jpg',
                        'pixel': '1440x1920',
                        'md5': '0123456789abcdef0123456789abcdef',
                        'sellerId': '200000001',
                        'deleted': 0,
                    }
                ]
            },
        }
        parsed = extract_payload(json.dumps(sample))
        assert parsed == sample

    @pytest.mark.parametrize(
        'raw',
        [
            'callback({"success":true,"items":[1,2]})',
            'mtopjsonp_12({"success": true, "items": [1, 2]});',
            '/**/ window.cb_1( {"success": true, "items": [1, 2]} ) ; ',
            '\ufeff  jsonpCb({"success":true,"items":[1,2]})\n',
        ],
    )
    def test_extracts_jsonp_variants(self, raw):
        assert extract_payload(raw) == {'success': True, 'items': [1, 2]}

    def test_extracts_jsonp_with_parentheses_inside_string(self):
        raw = 'cb({"name": "widget (v2)", "ok": true});'
        assert extract_payload(raw) == {'name': 'widget (v2)', 'ok': True}

    @pytest.mark.parametrize(
        'raw',
        [
            '\ufeff{"success":true}',
            '  \n\t\ufeff  {"success":true}  \r\n',
            '   {"success":true}\n',
        ],
    )
    def test_extracts_bom_and_whitespace_wrapped_json(self, raw):
        assert extract_payload(raw) == {'success': True}

    def test_garbage_raises_value_error_with_40_char_preview_only(self):
        head = '<html><body>login-gate-placeholder-01234'
        assert len(head) == 40
        tail = 'SECRET_TAIL_MUST_NOT_APPEAR_' + 'x' * 80
        garbage = head + tail

        with pytest.raises(ValueError) as exc_info:
            extract_payload(garbage)

        msg = str(exc_info.value)
        assert garbage not in msg
        assert tail not in msg
        assert 'SECRET_TAIL_MUST_NOT_APPEAR' not in msg
        assert head in msg
        assert exc_info.value.__cause__ is None

    def test_garbage_with_leading_spaces_does_not_leak_past_40_chars(self):
        garbage = '   ' + ('a' * 37) + 'SECRET_AFTER_40'
        with pytest.raises(ValueError) as exc_info:
            extract_payload(garbage)
        msg = str(exc_info.value)
        assert 'SECRET_AFTER_40' not in msg
        assert 'SEC' not in msg

    @pytest.mark.parametrize(
        'bad_text',
        [
            '',
            '   \n\t  ',
            '\ufeff',
            'callback({broken json ' + ('z' * 80) + '})',
        ],
    )
    def test_empty_and_malformed_jsonp_raise_value_error(self, bad_text):
        with pytest.raises(ValueError) as exc_info:
            extract_payload(bad_text)
        if len(bad_text) > 40:
            assert bad_text not in str(exc_info.value)


class TestFetchViaPage:
    """Verify top-level page fetch, settle handling, and error sanitization."""

    async def test_navigates_with_domcontentloaded_and_returns_page_result(
        self,
    ):
        payload_text = '{"success":true,"module":{"file_module":[]}}'
        fake = FakePage(body_text=payload_text)
        target_url = batch_query_url(tb_token='tok_acme_01', page=2)

        result = await fetch_via_page(fake, target_url)

        assert isinstance(result, PageResult)
        assert result.url == target_url
        assert result.text == payload_text
        assert extract_payload(result.text) == {
            'success': True,
            'module': {'file_module': []},
        }
        assert fake.calls == [
            ('goto', target_url, 'domcontentloaded'),
            ('inner_text', 'body'),
        ]
        with pytest.raises(FrozenInstanceError):
            result.text = 'mutated'  # type: ignore[misc]

    async def test_records_redirect_url_and_optional_settle(self, monkeypatch):
        slept: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)

        monkeypatch.setattr(asyncio, 'sleep', fake_sleep)
        fake = FakePage(
            body_text='{"success":true}',
            redirect_url='https://tadget.taobao.com/redaction/final',
        )
        url = dir_tree_url(tb_token='tok_acme_01')

        result = await fetch_via_page(fake, url, settle_s=0.25)

        assert slept == [0.25]
        assert result.url == 'https://tadget.taobao.com/redaction/final'
        assert result.text == '{"success":true}'

    async def test_falls_back_to_content_when_inner_text_empty(self):
        fake = FakePage(body_text='', html_content='{"success":true}')
        url = dir_tree_url(tb_token='tok_acme_01')

        result = await fetch_via_page(fake, url)

        assert result.text == '{"success":true}'
        assert fake.calls == [
            ('goto', url, 'domcontentloaded'),
            ('inner_text', 'body'),
            ('content',),
        ]

    async def test_goto_exception_wrapped_as_tadget_error_without_cookie_leak(
        self,
    ):
        fake = FakePage(
            goto_error=RuntimeError(
                'net::ERR_FAILED; Cookie: cna=secret_cna; _tb_token_=tok_secret'
            )
        )
        url = batch_query_url(tb_token='tok_secret')

        with pytest.raises(TadgetError) as exc_info:
            await fetch_via_page(fake, url)

        msg = str(exc_info.value)
        assert 'RuntimeError' in msg
        assert 'secret_cna' not in msg
        assert 'tok_secret' not in msg
        assert 'Cookie' not in msg
        assert exc_info.value.__cause__ is None
        assert exc_info.value.__suppress_context__ is True

    async def test_read_exception_wrapped_as_tadget_error_without_cookie_leak(
        self,
    ):
        fake = FakePage(
            read_error=TimeoutError(
                'inner_text timeout; Cookie: sid=secret_sid_value'
            )
        )
        url = dir_tree_url(tb_token='tok_secret')

        with pytest.raises(TadgetError) as exc_info:
            await fetch_via_page(fake, url)

        msg = str(exc_info.value)
        assert 'TimeoutError' in msg
        assert 'secret_sid_value' not in msg
        assert 'tok_secret' not in msg
        assert 'Cookie' not in msg
        assert exc_info.value.__cause__ is None
        assert exc_info.value.__suppress_context__ is True

    async def test_page_without_read_methods_raises_tadget_error(self):
        class GotoOnlyPage:
            async def goto(self, _url: str, *, wait_until: str = '') -> None:
                return None

        url = dir_tree_url(tb_token='tok_acme_01')
        with pytest.raises(TadgetError):
            await fetch_via_page(GotoOnlyPage(), url)

    async def test_invalid_url_or_negative_settle_raises_value_error(self):
        fake = FakePage(body_text='{}')
        with pytest.raises(ValueError, match='url'):
            await fetch_via_page(fake, '   ')
        with pytest.raises(ValueError, match='settle_s'):
            await fetch_via_page(fake, TADGET_URL, settle_s=-0.1)
        bad_settle: Any = '1'
        with pytest.raises(ValueError, match='settle_s'):
            await fetch_via_page(fake, TADGET_URL, settle_s=bad_settle)
        assert fake.calls == []
