"""Detail description extraction, ``getdesc`` MTOP calls, and ``RxApiDecrypt``.

Notes (``接口总表.md`` §1.1, §5.2 & ``一刻-采集选择器.md`` §5.2, §7.1):
- ``mtop.taobao.detail.getdesc`` and encrypted ``apiStack`` payloads pass
  through ``RxApiDecrypt`` with a pre-decrypt length guard
  (``len(ciphertext) < 16`` -> ``ciphertext too short``).
- The exact static key / IV / custom Rx obfuscation parameters are
  **unverified** in reverse notes, so ``rx_api_decrypt`` refuses to fabricate a
  key and raises ``RxDecryptError`` unless plaintext JSON/HTML is already
  present or the caller supplies an explicit ``decoder`` or ``key``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Mapping
import json
import re
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.taobao_collect import (
    desc_blocks,
    detail,
    field_extractors,
    mtop_client,
    platforms,
    regexes,
    urls,
)

GETDESC_API = 'mtop.taobao.detail.getdesc'

# ``_m_h5_tk``/``_m_h5_tk_enc``/``cookie2`` are the only cookies the H5 mtop
# signature needs. Sending the store's whole 66-cookie jar (7033 bytes on a
# real store) makes h5api answer **HTTP 431** -- verified live: the same call
# with only these three (143 bytes) returns 200.
SESSION_COOKIE_NAMES = ('_m_h5_tk', '_m_h5_tk_enc', 'cookie2')
# 7.0 is the version the item page's own desc component asks for and it
# carries ``components.componentData``; 6.0 carries ``pcDescContent`` (the
# richest PC HTML) plus ``itemProperties``. 1.0 is retired by the service
# (``FAIL_SYS_API_NOT_FOUNDED``) and is only kept as a last resort.
_GETDESC_ATTEMPTS = (
    ('6.0', {'id': None, 'type': '1'}),
    ('1.0', {'id': None}),
    ('7.0', {'id': None, 'type': '1'}),
)
_HTML_TAG_START_RE = re.compile(r'^<[a-zA-Z!/]')
_HEX_RE = re.compile(r'^[0-9a-fA-F]+$')
_WDESC_IMG_INNER_RE = re.compile(
    r'<img\b[^>]*>([^<]+)</img>',
    re.IGNORECASE | re.S,
)
_WDESC_TXT_RE = re.compile(r'<txt\b[^>]*>(.*?)</txt>', re.IGNORECASE | re.S)
_VAR_DESC_RE = re.compile(
    r"""^\s*(?:var\s+\w+\s*=|desc\s*\()\s*(['"])(.*)\1\s*;?\s*\)?\s*;?\s*$""",
    re.S,
)
_MIN_CIPHERTEXT_LEN = 16


class RxDecryptError(RuntimeError):
    """Raised when ``RxApiDecrypt`` rejects short or undecryptable payloads."""


def _parse_json_container(text: str) -> Any | None:
    stripped = text.strip()
    if stripped[:1] not in ('{', '['):
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _looks_like_html(text: str) -> bool:
    stripped = text.strip()
    return bool(_HTML_TAG_START_RE.match(stripped) and '>' in stripped)


def _decode_aes_key(key: bytes | str) -> bytes:
    if isinstance(key, bytes):
        raw = key
    elif isinstance(key, str):
        utf8 = key.encode('utf-8')
        if len(utf8) in (16, 24, 32):
            raw = utf8
        elif len(key) in (32, 48, 64) and _HEX_RE.fullmatch(key):
            raw = bytes.fromhex(key)
        else:
            raw = utf8
    else:
        raise RxDecryptError('invalid AES key type')
    if len(raw) not in (16, 24, 32):
        raise RxDecryptError(
            'invalid AES key length; expected 16, 24, or 32 bytes'
        )
    return raw


def _decode_aes_iv(iv: bytes | str) -> bytes:
    if isinstance(iv, bytes):
        raw = iv
    elif isinstance(iv, str):
        utf8 = iv.encode('utf-8')
        if len(utf8) == 16:
            raw = utf8
        elif len(iv) == 32 and _HEX_RE.fullmatch(iv):
            raw = bytes.fromhex(iv)
        else:
            raw = utf8
    else:
        raise RxDecryptError('invalid AES iv type')
    if len(raw) != 16:
        raise RxDecryptError('invalid AES iv length; expected 16 bytes')
    return raw


def _decode_cipher_bytes(ciphertext: bytes | str) -> bytes:
    if isinstance(ciphertext, bytes):
        return ciphertext
    text = ciphertext.strip()
    if len(text) >= 32 and len(text) % 2 == 0 and _HEX_RE.fullmatch(text):
        return bytes.fromhex(text)
    padded = text + '=' * (-len(text) % 4)
    for b64_fn in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            raw = b64_fn(padded)
            if raw:
                return raw
        except ValueError:
            continue
    return text.encode('utf-8')


def _aes_decrypt_once(key_bytes: bytes, cipher_mode: Any, data: bytes) -> str:
    cipher = Cipher(algorithms.AES(key_bytes), cipher_mode)
    decryptor = cipher.decryptor()
    padded = decryptor.update(data) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    plain = unpadder.update(padded) + unpadder.finalize()
    return plain.decode('utf-8')


def _is_plausible_text(text: str) -> bool:
    if not text:
        return False
    return not any(ord(ch) < 32 and ch not in '\t\r\n' for ch in text)


def _decrypt_with_aes(
    ciphertext: bytes | str,
    key: bytes | str,
    *,
    iv: bytes | str | None = None,
    mode: str | None = None,
) -> Any:
    key_bytes = _decode_aes_key(key)
    raw = _decode_cipher_bytes(ciphertext)
    if len(raw) < _MIN_CIPHERTEXT_LEN:
        raise RxDecryptError('ciphertext too short')
    if len(raw) % 16 != 0:
        raise RxDecryptError('ciphertext length must be a multiple of 16')

    attempts: list[tuple[Any, bytes]] = []
    if iv is not None:
        attempts.append((modes.CBC(_decode_aes_iv(iv)), raw))
    elif mode is not None and mode.lower() == 'ecb':
        attempts.append((modes.ECB(), raw))
    elif mode is not None and mode.lower() == 'cbc':
        attempts.append((modes.CBC(b'\x00' * 16), raw))
        if len(raw) >= 32:
            attempts.append((modes.CBC(raw[:16]), raw[16:]))
    else:
        attempts.append((modes.CBC(b'\x00' * 16), raw))
        attempts.append((modes.ECB(), raw))
        if len(raw) >= 32:
            attempts.append((modes.CBC(raw[:16]), raw[16:]))

    fallback_plain: str | None = None
    for cipher_mode, payload in attempts:
        try:
            text = _aes_decrypt_once(key_bytes, cipher_mode, payload)
        except (ValueError, UnicodeDecodeError):
            continue
        parsed = _parse_json_container(text)
        if parsed is not None:
            return parsed
        if _looks_like_html(text):
            return text.strip()
        if fallback_plain is None and _is_plausible_text(text):
            fallback_plain = text
    if fallback_plain is not None:
        return fallback_plain
    raise RxDecryptError('RxApiDecrypt AES decryption failed')


def rx_api_decrypt(
    ciphertext: str | bytes | Mapping[str, Any] | None,
    *,
    decoder: Callable[[Any], Any] | None = None,
    key: bytes | str | None = None,
    iv: bytes | str | None = None,
    mode: str | None = None,
) -> Any:
    """Decrypt a ``getdesc`` / ``apiStack`` payload, or reject unknown crypto.

    Enforces the reverse-noted ``len(ciphertext) < 16`` guard before any
    decoding attempt. Already-plaintext JSON/HTML passes through directly;
    encrypted payloads require an explicit ``decoder`` or AES ``key``.
    """
    if isinstance(ciphertext, Mapping):
        return dict(ciphertext)
    if isinstance(ciphertext, bytes):
        if len(ciphertext) < _MIN_CIPHERTEXT_LEN:
            raise RxDecryptError('ciphertext too short')
    elif isinstance(ciphertext, str):
        if len(ciphertext.strip()) < _MIN_CIPHERTEXT_LEN:
            raise RxDecryptError('ciphertext too short')
    else:
        raise RxDecryptError('ciphertext too short')

    if decoder is not None:
        try:
            decoded = decoder(ciphertext)
        except RxDecryptError:
            raise
        except Exception as exc:
            raise RxDecryptError(
                f'RxApiDecrypt decoder failed ({type(exc).__name__})'
            ) from None
        if isinstance(decoded, bytes):
            try:
                decoded = decoded.decode('utf-8')
            except UnicodeDecodeError as exc:
                raise RxDecryptError(
                    'RxApiDecrypt decoder output is not UTF-8'
                ) from exc
        if isinstance(decoded, str):
            parsed = _parse_json_container(decoded)
            return parsed if parsed is not None else decoded
        return decoded

    if key is not None:
        return _decrypt_with_aes(ciphertext, key, iv=iv, mode=mode)

    if isinstance(ciphertext, bytes):
        try:
            text = ciphertext.decode('utf-8')
        except UnicodeDecodeError:
            text = ''
    else:
        text = ciphertext

    if text:
        parsed = _parse_json_container(text)
        if parsed is not None:
            return parsed
        if _looks_like_html(text):
            return text.strip()

    raise RxDecryptError(
        'RxApiDecrypt key/algorithm unverified; provide decoder or key'
    )


def session_cookies(cookies: Mapping[str, str] | None) -> dict[str, str]:
    """Keep only the cookies the H5 mtop signature needs.

    A real store's jar carries ~66 cookies (7033 bytes of ``Cookie`` header);
    h5api answers that with **HTTP 431 Request Header Fields Too Large**. The
    three session cookies below are 143 bytes and sign correctly (verified
    live). Missing ones are simply absent -- ``call_mtop`` then reports
    ``MISSING_SESSION_COOKIE`` instead of a misleading network error.
    """
    if not isinstance(cookies, Mapping):
        return {}
    return {
        name: str(cookies[name])
        for name in SESSION_COOKIE_NAMES
        if isinstance(cookies.get(name), str) and cookies.get(name)
    }


def _add_clean_image(
    url: str | None, images: list[str], seen: set[str]
) -> None:
    if not url or not isinstance(url, str):
        return
    cleaned = detail.strip_cdn_suffix(url)
    if cleaned and cleaned not in seen:
        seen.add(cleaned)
        images.append(cleaned)


def _unwrap_var_desc(text: str) -> str:
    m = _VAR_DESC_RE.match(text)
    if not m:
        return text
    inner = m.group(2)
    return inner.replace("\\'", "'").replace('\\"', '"').replace('\\/', '/')


def _parse_wdesc_content(
    wdesc: Any,
    images: list[str],
    seen: set[str],
    texts: list[str],
) -> str | None:
    if isinstance(wdesc, str):
        parsed = _parse_json_container(wdesc)
        if isinstance(parsed, Mapping):
            wdesc = parsed
        else:
            return None
    if not isinstance(wdesc, Mapping):
        return None
    html_parts: list[str] = []
    pages = wdesc.get('pages')
    if isinstance(pages, (list, tuple)):
        for page_item in pages:
            if not isinstance(page_item, str):
                continue
            for img_url in _WDESC_IMG_INNER_RE.findall(page_item):
                _add_clean_image(img_url, images, seen)
                cleaned = detail.strip_cdn_suffix(img_url)
                if cleaned:
                    html_parts.append(f'<img src="{cleaned}" />')
            for img_url in regexes.extract_html_images(
                page_item, include_protocol_relative=True
            ):
                _add_clean_image(img_url, images, seen)
                cleaned = detail.strip_cdn_suffix(img_url)
                if cleaned:
                    html_parts.append(f'<img src="{cleaned}" />')
            for txt in _WDESC_TXT_RE.findall(page_item):
                clean_txt = txt.strip()
                if clean_txt:
                    texts.append(clean_txt)
                    html_parts.append(f'<p>{clean_txt}</p>')
    summary = wdesc.get('summary')
    if isinstance(summary, (list, tuple)):
        for entry in summary:
            if isinstance(entry, Mapping):
                url = entry.get('content') or entry.get('url')
                if isinstance(url, str) and (
                    entry.get('type') == 'image' or 'alicdn.com' in url
                ):
                    _add_clean_image(url, images, seen)
    return '\n'.join(html_parts) if html_parts else None


def extract_desc_from_getdesc(
    payload: Any,
    *,
    decoder: Callable[[Any], Any] | None = None,
    key: bytes | str | None = None,
    iv: bytes | str | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """Extract CDN-cleaned images and HTML from H5/PC ``getdesc`` payloads."""
    images: list[str] = []
    seen: set[str] = set()
    texts: list[str] = []
    pc_url: str | None = None
    use_wireless: Any = None
    html_out: str | None = None

    current = payload
    if isinstance(current, (str, bytes)):
        if isinstance(current, str):
            unwrapped = _unwrap_var_desc(current)
            if unwrapped != current:
                current = unwrapped
        parsed = (
            _parse_json_container(current) if isinstance(current, str) else None
        )
        if parsed is not None:
            current = parsed
        elif isinstance(current, str) and _looks_like_html(current):
            html_out = current.strip()
            for img in regexes.extract_html_images(
                html_out, include_protocol_relative=True
            ):
                _add_clean_image(img, images, seen)
            return platforms.sanitize_detail_payload({
                'images': images,
                'html': html_out,
                'texts': texts,
                'item_properties': [],
                'pc_url': None,
                'use_wireless_desc': None,
                'raw': None,
            })
        else:
            current = rx_api_decrypt(
                current, decoder=decoder, key=key, iv=iv, mode=mode
            )
            if isinstance(current, str):
                return extract_desc_from_getdesc(current)

    if isinstance(current, Mapping):
        if 'ret' in current and 'data' in current:
            if 'api' in current and 'v' in current:
                current = detail.unwrap_mtop(current)
            else:
                current = current.get('data')
                if isinstance(current, (str, bytes)):
                    current = rx_api_decrypt(
                        current, decoder=decoder, key=key, iv=iv, mode=mode
                    )

    if isinstance(current, Mapping):
        enc = current.get('enc')
        if isinstance(enc, (str, bytes)) and (
            isinstance(enc, bytes) or enc.strip()
        ):
            decrypted = rx_api_decrypt(
                enc, decoder=decoder, key=key, iv=iv, mode=mode
            )
            if isinstance(decrypted, Mapping):
                merged = dict(current)
                merged.update(decrypted)
                current = merged
            elif isinstance(decrypted, str):
                return extract_desc_from_getdesc(decrypted)

        api_stack = current.get('apiStack')
        if isinstance(api_stack, (str, bytes)):
            parsed_stack = (
                _parse_json_container(api_stack)
                if isinstance(api_stack, str)
                else None
            )
            if parsed_stack is not None:
                api_stack = parsed_stack
            else:
                api_stack = rx_api_decrypt(
                    api_stack, decoder=decoder, key=key, iv=iv, mode=mode
                )
        if isinstance(api_stack, list) and api_stack:
            first = api_stack[0]
            if isinstance(first, Mapping) and 'value' in first:
                val = first['value']
                if isinstance(val, str):
                    val = _parse_json_container(val) or rx_api_decrypt(
                        val, decoder=decoder, key=key, iv=iv, mode=mode
                    )
                if isinstance(val, Mapping):
                    merged = dict(current)
                    merged.update(val)
                    current = merged
        elif isinstance(api_stack, Mapping):
            merged = dict(current)
            merged.update(api_stack)
            current = merged

    if isinstance(current, Mapping):
        pc_url = (
            current.get('pcDescUrl')
            or current.get('pcADescUrl')
            or current.get('taobaoPcDescUrl')
        )
        if isinstance(pc_url, str):
            pc_url = pc_url.strip() or None
        else:
            pc_url = None
        use_wireless = current.get('useWirelessDesc')

        wdesc_html = _parse_wdesc_content(
            current.get('wdescContent'), images, seen, texts
        )
        pc_html = (
            current.get('pcDescContent')
            or current.get('pcDescription')
            or current.get('desc')
        )
        if isinstance(pc_html, str) and pc_html.strip():
            pc_html = _unwrap_var_desc(pc_html.strip())
            html_out = pc_html
            for img in regexes.extract_html_images(
                pc_html, include_protocol_relative=True
            ):
                _add_clean_image(img, images, seen)
        elif wdesc_html:
            html_out = wdesc_html

        desc_info = current.get('descInfo')
        if isinstance(desc_info, str):
            desc_info = _parse_json_container(desc_info)
        if isinstance(desc_info, Mapping):
            di_imgs = desc_info.get('image')
            if isinstance(di_imgs, str):
                di_imgs = _parse_json_container(di_imgs)
            if isinstance(di_imgs, (list, tuple)):
                for entry in di_imgs:
                    if isinstance(entry, Mapping):
                        _add_clean_image(
                            entry.get('url') or entry.get('image'),
                            images,
                            seen,
                        )
                    elif isinstance(entry, str):
                        _add_clean_image(entry, images, seen)

        desc_blocks.collect_component_images(
            current,
            lambda url, _w, _h: _add_clean_image(url, images, seen),
        )
        desc_blocks.collect_item_properties(current, texts)

    raw = current if isinstance(current, Mapping) else None
    return platforms.sanitize_detail_payload({
        'images': images,
        'html': html_out,
        'texts': texts,
        'item_properties': field_extractors.normalise_props_any(
            raw.get('itemProperties') if raw else None
        ),
        'pc_url': pc_url,
        'use_wireless_desc': use_wireless,
        'raw': raw,
    })


async def fetch_desc(
    page: Any,
    item_id: str | int,
    *,
    cookies: Mapping[str, str] | None = None,
    pc_desc_url: str | None = None,
    client: Any = None,
    decoder: Callable[[Any], Any] | None = None,
    key: bytes | str | None = None,
) -> dict[str, Any]:
    """Fetch item description from ``pcDescUrl`` or ``mtop.taobao.detail.getdesc``.

    Never raises out to the caller: decryption errors, blocked requests, or
    missing keys degrade safely so primary item collection succeeds.
    """
    norm_pc_url = (pc_desc_url or '').strip()
    if norm_pc_url.startswith('//'):
        norm_pc_url = f'https:{norm_pc_url}'
    item_properties: list[dict[str, Any]] = []
    empty = {
        'images': [],
        'html': None,
        'texts': [],
        'item_properties': item_properties,
        'pc_url': norm_pc_url or None,
        'source': None,
        'error': None,
    }
    last_error: str | None = None

    if norm_pc_url and callable(getattr(page, 'evaluate', None)):
        js = (
            'async (url) => {'
            '  let timer = null;'
            '  let signal;'
            '  if (typeof AbortSignal !== "undefined"'
            '      && typeof AbortSignal.timeout === "function") {'
            '    signal = AbortSignal.timeout(15000);'
            '  } else if (typeof AbortController !== "undefined") {'
            '    const ctrl = new AbortController();'
            '    signal = ctrl.signal;'
            '    timer = setTimeout(() => ctrl.abort(), 15000);'
            '  }'
            '  try {'
            '    const r = await fetch(url, {credentials: "include", signal});'
            '    return {ok: r.ok, status: r.status, text: await r.text()};'
            '  } catch (e) { return {ok: false, error: String(e)}; }'
            '  finally { if (timer !== null) clearTimeout(timer); }'
            '}'
        )

        async def _eval_pc_desc() -> Any:
            try:
                res = page.evaluate(js, norm_pc_url)
            except TypeError:
                res = page.evaluate(
                    f'(() => fetch({json.dumps(norm_pc_url)}, '
                    '{credentials:"include"}).then(r => r.text()))()'
                )
            return await res if hasattr(res, '__await__') else res

        try:
            raw = await asyncio.wait_for(_eval_pc_desc(), timeout=20.0)
        except TimeoutError:
            raw = None
            last_error = 'pcDescUrl eval timeout'
        except Exception as exc:
            raw = None
            last_error = f'pcDescUrl eval failed ({type(exc).__name__})'

        text_payload = None
        if isinstance(raw, Mapping) and raw.get('ok') and raw.get('text'):
            text_payload = raw['text']
        elif isinstance(raw, str) and raw.strip():
            text_payload = raw
        if text_payload:
            try:
                parsed = extract_desc_from_getdesc(
                    text_payload, decoder=decoder, key=key
                )
                item_properties.extend(parsed['item_properties'])
                if parsed['images'] or parsed['html']:
                    return {
                        'images': parsed['images'],
                        'html': parsed['html'],
                        'texts': parsed['texts'],
                        'item_properties': item_properties,
                        'pc_url': norm_pc_url,
                        'source': 'pc_desc_url',
                        'error': None,
                    }
            except (RxDecryptError, detail.DetailError, ValueError) as exc:
                last_error = str(exc)

    if cookies:
        jar = session_cookies(cookies)
        merged_images: list[str] = []
        merged_seen: set[str] = set()
        merged_texts: list[str] = []
        first_html: str | None = None
        first_pc_url: str | None = None
        first_source: str | None = None
        for ver, params in _GETDESC_ATTEMPTS:
            payload = {
                key: (str(item_id) if value is None else value)
                for key, value in params.items()
            }
            res = await mtop_client.call(
                GETDESC_API, ver, payload, jar, client=client
            )
            if not res.ok:
                last_error = res.error or res.kind
                if res.kind == mtop_client.HUMAN_REQUIRED:
                    break
                continue
            try:
                parsed = extract_desc_from_getdesc(
                    res.data, decoder=decoder, key=key
                )
            except (RxDecryptError, detail.DetailError, ValueError) as exc:
                last_error = str(exc)
                continue
            for url in parsed['images']:
                if url not in merged_seen:
                    merged_seen.add(url)
                    merged_images.append(url)
            for text in parsed['texts']:
                if text not in merged_texts:
                    merged_texts.append(text)
            for prop in parsed['item_properties']:
                if prop not in item_properties:
                    item_properties.append(prop)
            if first_html is None and parsed['html']:
                first_html = parsed['html']
                first_pc_url = parsed.get('pc_url')
                first_source = f'mtop_{ver}'
            if first_html:
                # PC description HTML is the richest source; stop here so the
                # page's own order and image set are kept intact.
                break
        if merged_images or first_html:
            return {
                'images': merged_images,
                'html': first_html,
                'texts': merged_texts,
                'item_properties': item_properties,
                'pc_url': first_pc_url or norm_pc_url or None,
                'source': first_source or 'mtop_images',
                'error': None,
            }

    empty['error'] = last_error
    return empty


async def read_page_or_html(
    page_or_html: Any,
    raw_html: str | None,
    js_expr: str,
    target_url: str | None = None,
) -> tuple[Any, str]:
    """Evaluate *js_expr* and read HTML from a live page, navigating if needed."""
    if raw_html is not None:
        return None, raw_html
    if isinstance(page_or_html, str) or page_or_html is None:
        return None, page_or_html or ''
    eval_fn = getattr(page_or_html, 'evaluate', None)
    content_fn = getattr(page_or_html, 'content', None)
    goto_fn = getattr(page_or_html, 'goto', None)

    async def _call(fn: Any, *args: Any) -> Any:
        if not callable(fn):
            return None
        try:
            res = fn(*args)
            return await res if hasattr(res, '__await__') else res
        except Exception:
            return None

    async def _goto() -> None:
        try:
            await goto_fn(target_url, wait_until='domcontentloaded')
        except Exception as exc:
            raise detail.DetailError(
                f'page navigation failed ({type(exc).__name__})'
            ) from None

    cur_url = getattr(page_or_html, 'url', None)
    if (
        target_url
        and callable(goto_fn)
        and isinstance(cur_url, str)
        and cur_url
        and not urls.url_matches_target(cur_url, target_url)
    ):
        await _goto()

    ev = await _call(eval_fn, js_expr)
    raw_c = await _call(content_fn)
    html_text = raw_c if isinstance(raw_c, str) else ''
    if (
        target_url
        and callable(goto_fn)
        and not cur_url
        and ev is None
        and not html_text.strip()
    ):
        await _goto()
        ev = await _call(eval_fn, js_expr)
        raw_c = await _call(content_fn)
        html_text = raw_c if isinstance(raw_c, str) else ''
    return ev, html_text
