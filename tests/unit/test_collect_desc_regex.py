"""Unit tests for ``app.taobao_collect.regexes`` and ``desc_decrypt``."""

from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import pytest

from app.taobao_collect import desc_decrypt, mtop_client, regexes
from app.taobao_collect.desc_decrypt import (
    GETDESC_API,
    RxDecryptError,
    extract_desc_from_getdesc,
    fetch_desc,
    rx_api_decrypt,
)

pytestmark = pytest.mark.unit


def _aes_encrypt(
    plaintext: str,
    key: bytes,
    *,
    iv: bytes | None = None,
    ecb: bool = False,
) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext.encode('utf-8')) + padder.finalize()
    mode = modes.ECB() if ecb else modes.CBC(iv or (b'\x00' * 16))
    encryptor = Cipher(algorithms.AES(key), mode).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


class TestRegexes:
    def test_all_nine_patterns_verbatim_from_notes(self):
        expected = [
            r"""<img[^>]+src\s*=\s*["'](https?://[^"']+)["']""",
            r'(<img\b[^>]*\bsrc=")[^"]*"',
            r"tokenValue\s*:\s*'([^']+)'",
            r"_scm_token_\s*=\s*'([^']+)'",
            r'[a-z0-9-]+\.alicdn\.com/imgextra/i\d{1}/\d+/.*\.jpg',
            r'\d+/.*\.jpg',
            r'[^\d](\d+)',
            r"""^["`']?([\w\d]+)["`']?$""",
            r'location\.href\s*=\s*"([^"]*)"',
        ]
        assert len(regexes.ALL_REGEXES) == 9
        assert [pat.pattern for _, pat in regexes.ALL_REGEXES] == expected

    def test_looks_like_image_and_extract_html_images(self):
        assert regexes.looks_like_image('https://img.alicdn.com/a.jpg')
        assert regexes.looks_like_image('https://img.taobaocdn.com/b.jpg')
        assert not regexes.looks_like_image('https://example.com/c.jpg')

        html = (
            '<p>'
            '<img src="https://img.alicdn.com/imgextra/i1/101/O1.jpg">'
            '<img src="https://example.com/banner.png">'
            '<img src="https://img.alicdn.com/imgextra/i1/101/O1.jpg">'
            '<img src="//gw.alicdn.com/imgextra/i2/102/O2.jpg">'
            '</p>'
        )
        assert regexes.extract_html_images(html) == [
            'https://img.alicdn.com/imgextra/i1/101/O1.jpg',
            'https://example.com/banner.png',
        ]
        assert regexes.extract_html_images(html, alicdn_only=True) == [
            'https://img.alicdn.com/imgextra/i1/101/O1.jpg',
        ]
        assert regexes.extract_html_images(
            html, alicdn_only=True, include_protocol_relative=True
        ) == [
            'https://img.alicdn.com/imgextra/i1/101/O1.jpg',
            '//gw.alicdn.com/imgextra/i2/102/O2.jpg',
        ]

    def test_rewrite_html_img_srcs(self):
        html = (
            '<div><img class="d" src="https://old.alicdn.com/1.jpg">'
            '<img src="https://keep.alicdn.com/2.jpg"></div>'
        )
        rewritten = regexes.rewrite_html_img_srcs(
            html,
            {'https://old.alicdn.com/1.jpg': 'https://new.alicdn.com/1.jpg'},
        )
        assert 'src="https://new.alicdn.com/1.jpg"' in rewritten
        assert 'src="https://keep.alicdn.com/2.jpg"' in rewritten

    def test_tokens_cdn_paths_loose_int_ident_and_redirect(self):
        page_js = (
            "var cfg = {tokenValue: 'xsrf_tok_123'};\n"
            "var _scm_token_ = 'scm_tok_456';\n"
            'if (ok) { location.href = "https://item.taobao.com/item.htm?id=1"; }'
        )
        assert regexes.extract_page_tokens(page_js) == {
            'token_value': 'xsrf_tok_123',
            'scm_token': 'scm_tok_456',
        }
        assert (
            regexes.extract_redirect_href(page_js)
            == 'https://item.taobao.com/item.htm?id=1'
        )

        html = (
            '<img src="https://img.alicdn.com/imgextra/i1/1001/O1.jpg">'
            '<img src="https://gd2.alicdn.com/imgextra/i3/1002/O2.jpg">'
        )
        assert regexes.extract_alicdn_originals(html) == [
            'img.alicdn.com/imgextra/i1/1001/O1.jpg',
            'gd2.alicdn.com/imgextra/i3/1002/O2.jpg',
        ]
        assert (
            regexes.extract_cdn_path_segment(
                'https://img.alicdn.com/imgextra/i1/1001/O1.jpg'
            )
            == '1/1001/O1.jpg'
        )
        assert (
            regexes.extract_cdn_path_segment(
                'https://img.alicdn.com/imgextra/i/1001/O1.jpg'
            )
            == '1001/O1.jpg'
        )
        assert regexes.extract_loose_int('total: 880 items') == 880
        assert regexes.extract_loose_int('42') == 42
        assert regexes.extract_loose_int('no digits') is None
        assert regexes.extract_quoted_ident('`item_id_1`') == 'item_id_1'
        assert regexes.extract_quoted_ident("'abc123'") == 'abc123'


class TestRxApiDecrypt:
    def test_constant_and_length_guard(self):
        assert GETDESC_API == 'mtop.taobao.detail.getdesc'
        for short in ('', 'abc', '0123456789abcde', b'123456789012345', None):
            with pytest.raises(RxDecryptError, match='ciphertext too short'):
                rx_api_decrypt(short)

    def test_plaintext_json_and_html_pass_through(self):
        obj = {'wdescContent': {'pages': ['<txt>acme</txt>']}}
        assert rx_api_decrypt(json.dumps(obj)) == obj
        html = '<div><img src="https://img.alicdn.com/a.jpg" /></div>'
        assert rx_api_decrypt(html) == html

    def test_unknown_ciphertext_without_key_refuses_honestly(self):
        with pytest.raises(RxDecryptError, match='key/algorithm unverified'):
            rx_api_decrypt('aGVsbG8gdW5rbm93biBjaXBoZXJ0ZXh0IQ==')

    def test_decoder_and_aes_cbc_ecb_modes(self):
        key = b'0123456789abcdef'
        iv = b'fedcba9876543210'
        payload = {'wdescContent': {'pages': ['<txt>widget-006</txt>']}}
        raw_json = json.dumps(payload)

        ct_cbc = _aes_encrypt(raw_json, key, iv=iv)
        assert rx_api_decrypt(ct_cbc, key=key, iv=iv) == payload

        ct_cbc_prefixed = iv + ct_cbc
        assert (
            rx_api_decrypt(base64.b64encode(ct_cbc_prefixed).decode(), key=key)
            == payload
        )

        ct_cbc_zero = _aes_encrypt(raw_json, key)
        assert rx_api_decrypt(ct_cbc_zero.hex(), key=key.decode()) == payload

        ct_ecb = _aes_encrypt(raw_json, key, ecb=True)
        assert (
            rx_api_decrypt(base64.b64encode(ct_ecb).decode(), key=key)
            == payload
        )

        assert (
            rx_api_decrypt(
                'opaque-ciphertext-1234',
                decoder=lambda _ct: raw_json,
            )
            == payload
        )


class TestExtractAndFetchDesc:
    def test_extracts_h5_wdesc_and_pc_desc_with_cdn_cleanup(self):
        h5_payload = {
            'api': GETDESC_API,
            'v': '6.0',
            'ret': ['SUCCESS::调用成功'],
            'data': {
                'useWirelessDesc': 'true',
                'pcDescUrl': '//desc.alicdn.com/i1/123.html',
                'wdescContent': {
                    'pages': [
                        '<txt>纯棉透气</txt>',
                        '<img size=750x1000>//img.alicdn.com/imgextra/i1/100/O1_s800.jpg</img>',
                        '<img src="https://img.alicdn.com/imgextra/i2/100/O2_Q75.jpg" />',
                    ]
                },
            },
        }
        out = extract_desc_from_getdesc(h5_payload)
        assert out['images'] == [
            'https://img.alicdn.com/imgextra/i1/100/O1.jpg',
            'https://img.alicdn.com/imgextra/i2/100/O2.jpg',
        ]
        assert out['texts'] == ['纯棉透气']
        assert '<p>纯棉透气</p>' in (out['html'] or '')
        assert out['pc_url'] == '//desc.alicdn.com/i1/123.html'

        pc_payload = {
            'pcDescContent': (
                '<div><img src="https://img.alicdn.com/imgextra/i3/100/O3_Q90.jpg">'
                '</div>'
            )
        }
        pc_out = extract_desc_from_getdesc(pc_payload)
        assert pc_out['images'] == [
            'https://img.alicdn.com/imgextra/i3/100/O3.jpg'
        ]
        assert 'O3_Q90.jpg' in (pc_out['html'] or '')

    def test_extracts_encrypted_apistack_or_enc_with_key(self):
        key = b'0123456789abcdef'
        inner = json.dumps({
            'pcDescContent': '<img src="https://img.alicdn.com/imgextra/i4/1/D1.jpg">'
        })
        enc_b64 = base64.b64encode(_aes_encrypt(inner, key)).decode()
        with pytest.raises(RxDecryptError):
            extract_desc_from_getdesc({'enc': enc_b64})

        out = extract_desc_from_getdesc({'enc': enc_b64}, key=key)
        assert out['images'] == ['https://img.alicdn.com/imgextra/i4/1/D1.jpg']

    async def test_fetch_desc_prefers_page_pcdescurl_then_falls_back_to_mtop(
        self, monkeypatch
    ):
        class EvalPage:
            async def evaluate(self, _js, _arg=None):
                return {
                    'ok': True,
                    'status': 200,
                    'text': 'var desc=\'<img src="//img.alicdn.com/imgextra/i1/1/A_s800.jpg">\';',
                }

        res1 = await fetch_desc(
            EvalPage(),
            '100000000001',
            pc_desc_url='//desc.alicdn.com/a.js',
        )
        assert res1['source'] == 'pc_desc_url'
        assert res1['images'] == ['https://img.alicdn.com/imgextra/i1/1/A.jpg']

        called = []

        async def fake_call(api, version, data, cookies, *, client=None):
            called.append((api, version, data))
            if version == '6.0':
                return mtop_client.MtopResult(
                    ok=False,
                    kind=mtop_client.API_ERROR,
                    data=None,
                    ret=('FAIL_SYS::v6 unsupported',),
                    error='v6 unsupported',
                )
            return mtop_client.MtopResult(
                ok=True,
                kind=mtop_client.OK,
                data={
                    'wdescContent': {
                        'pages': [
                            '<img>//img.alicdn.com/imgextra/i2/2/B.jpg</img>'
                        ]
                    }
                },
                ret=('SUCCESS::ok',),
                error=None,
            )

        monkeypatch.setattr(desc_decrypt.mtop_client, 'call', fake_call)
        res2 = await fetch_desc(
            None,
            '100000000001',
            cookies={'_m_h5_tk': 'tok_1', 'cookie2': 'c'},
        )
        assert res2['source'] == 'mtop_1.0'
        assert res2['images'] == ['https://img.alicdn.com/imgextra/i2/2/B.jpg']
        assert called == [
            (GETDESC_API, '6.0', {'id': '100000000001', 'type': '1'}),
            (GETDESC_API, '1.0', {'id': '100000000001'}),
        ]

    async def test_fetch_desc_degrades_safely_on_unverified_ciphertext(
        self, monkeypatch
    ):
        async def fake_call(api, version, data, cookies, *, client=None):
            return mtop_client.MtopResult(
                ok=True,
                kind=mtop_client.OK,
                data={'enc': 'opaque-encrypted-blob-123456'},
                ret=('SUCCESS::ok',),
                error=None,
            )

        monkeypatch.setattr(desc_decrypt.mtop_client, 'call', fake_call)
        res = await fetch_desc(
            None,
            '100000000001',
            cookies={'_m_h5_tk': 'tok_1', 'cookie2': 'c'},
        )
        assert res['images'] == []
        assert res['html'] is None
        assert 'unverified' in (res['error'] or '')


class TestReviewFixesRegexAndDesc:
    def test_rewrite_html_img_srcs_supports_single_quotes_and_html_escape(self):
        html = (
            "<img class='a' src='https://old.alicdn.com/1.jpg'>"
            '<img src="https://old.alicdn.com/2.jpg">'
        )
        rewritten = regexes.rewrite_html_img_srcs(
            html,
            {
                'https://old.alicdn.com/1.jpg': 'https://new.alicdn.com/1.jpg?a=1&b=2',
                'https://old.alicdn.com/2.jpg': 'https://new.alicdn.com/2.jpg?x="q"',
            },
        )
        assert "src='https://new.alicdn.com/1.jpg?a=1&amp;b=2'" in rewritten
        assert 'src="https://new.alicdn.com/2.jpg?x=&quot;q&quot;"' in rewritten

    def test_pc_desc_protocol_relative_images_aligned(self):
        out = extract_desc_from_getdesc({
            'pcDescContent': (
                "<div><img src='//img.alicdn.com/imgextra/i1/1/PC1_s800.jpg'>"
                '<img src="//img.alicdn.com/imgextra/i2/1/PC2_Q75.jpg"></div>'
            )
        })
        assert out['images'] == [
            'https://img.alicdn.com/imgextra/i1/1/PC1.jpg',
            'https://img.alicdn.com/imgextra/i2/1/PC2.jpg',
        ]

    async def test_fetch_desc_applies_js_and_python_timeouts(self, monkeypatch):
        seen_js = []

        class SlowEvalPage:
            async def evaluate(self, js, _arg=None):
                seen_js.append(js)
                raise TimeoutError('slow eval')

        res = await fetch_desc(
            SlowEvalPage(),
            '100000000001',
            pc_desc_url='https://desc.alicdn.com/slow.js',
        )
        assert seen_js and 'AbortSignal.timeout(15000)' in seen_js[0]
        assert 'AbortController' in seen_js[0]
        assert res['images'] == []
        assert res['error'] == 'pcDescUrl eval timeout'

        class HangingEvalPage:
            async def evaluate(self, _js, _arg=None):
                return {'ok': True, 'text': '<img>//img.alicdn.com/a.jpg</img>'}

        async def fake_wait_for(coro, *, timeout):
            coro.close()
            assert timeout == 20.0
            raise TimeoutError('budget')

        monkeypatch.setattr(desc_decrypt.asyncio, 'wait_for', fake_wait_for)
        res2 = await fetch_desc(
            HangingEvalPage(),
            '100000000001',
            pc_desc_url='https://desc.alicdn.com/hang.js',
        )
        assert res2['error'] == 'pcDescUrl eval timeout'
