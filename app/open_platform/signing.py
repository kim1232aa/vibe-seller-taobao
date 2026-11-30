"""Signing helpers, one per platform, all pure functions.

Each algorithm is documented and cited in the client module that uses
it; this module only turns a parameter mapping into a digest.

Taobao TOP:
    https://developer.alibaba.com/docs/doc.htm?articleId=101617&docType=1&treeId=512
    md5(secret + sorted(key+value) + secret), uppercase hex;
    hmac_md5(sorted(key+value), secret), uppercase hex.

Pinduoduo (official page is JS-only; same rule reproduced by the
widely used SDK and the platform's own docs mirrors):
    md5(secret + sorted(key+value) + secret), uppercase hex.

Douyin/Doudian:
    https://op.jinritemai.com/docs/guide-docs/10/23
    md5(secret + sorted(key+value) + secret), lowercase hex;
    hmac-sha256(sorted(key+value), secret), lowercase hex.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import hmac

DOUYIN_UNSIGNED = ('access_token', 'sign_method', 'sign')
TAOBAO_UNSIGNED = ('sign',)
PDD_UNSIGNED = ('sign',)


def sorted_param_string(
    params: Mapping[str, object],
    *,
    skip: Sequence[str] = ('sign',),
    skip_empty: bool = True,
) -> str:
    """Concatenate ``key + value`` in ASCII key order, comma-free."""
    parts: list[str] = []
    for key in sorted(params):
        if key in skip:
            continue
        value = params[key]
        if value is None:
            continue
        text = value if isinstance(value, str) else str(value)
        if skip_empty and not text:
            continue
        parts.append(key + text)
    return ''.join(parts)


def _md5(text: str) -> str:
    return hashlib.md5(text.encode('utf-8')).hexdigest()


def _hmac(text: str, secret: str, digest: str) -> str:
    return hmac.new(
        secret.encode('utf-8'), text.encode('utf-8'), digest
    ).hexdigest()


def taobao_sign(
    params: Mapping[str, object],
    secret: str,
    *,
    method: str = 'md5',
) -> str:
    """Sign a TOP request: ``md5``, ``hmac``, or ``hmac-sha256``."""
    body = sorted_param_string(params, skip=TAOBAO_UNSIGNED)
    if method == 'md5':
        return _md5(f'{secret}{body}{secret}').upper()
    if method == 'hmac':
        return _hmac(body, secret, 'md5').upper()
    if method == 'hmac-sha256':
        return _hmac(body, secret, 'sha256').upper()
    raise ValueError(f'不支持的 sign_method: {method}')


def pdd_sign(params: Mapping[str, object], secret: str) -> str:
    """Sign a PDD request: ``MD5(secret + sorted + secret)``, uppercase."""
    body = sorted_param_string(params, skip=PDD_UNSIGNED)
    return _md5(f'{secret}{body}{secret}').upper()


def douyin_sign(
    params: Mapping[str, object],
    secret: str,
    *,
    method: str = 'md5',
) -> str:
    """Sign a Douyin request; ``access_token``/``sign_method`` excluded."""
    body = sorted_param_string(params, skip=DOUYIN_UNSIGNED)
    if method == 'md5':
        return _md5(f'{secret}{body}{secret}').lower()
    if method == 'hmac-sha256':
        return _hmac(body, secret, 'sha256').lower()
    raise ValueError(f'不支持的 sign_method: {method}')
