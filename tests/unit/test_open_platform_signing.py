"""Signatures recomputed independently from each platform's document.

The expected values are computed here from the documented rule
(``md5(secret + sorted key+value + secret)`` etc.), not by calling the
module under test, so a bug in ``signing.py`` cannot hide itself.  The
TOP case additionally replays the official worked example:
secret ``helloworld`` -> ``66987CB115214E59E6EC978214934FB8``.
"""

import hashlib
import hmac

import pytest

from app.open_platform import signing


pytestmark = pytest.mark.unit


def md5_upper(text):
    return hashlib.md5(text.encode('utf-8')).hexdigest().upper()


def md5_lower(text):
    return hashlib.md5(text.encode('utf-8')).hexdigest().lower()


def joined(params, skip=('sign',)):
    return ''.join(
        key + params[key] for key in sorted(params) if key not in skip
    )


def test_taobao_sign_matches_official_example():
    params = {
        'method': 'taobao.item.seller.get',
        'app_key': '12345678',
        'session': 'test',
        'timestamp': '2016-01-01 12:00:00',
        'format': 'json',
        'v': '2.0',
        'sign_method': 'md5',
        'fields': 'num_iid,title,nick,price,num',
        'num_iid': '11223344',
    }
    secret = 'helloworld'
    expected = '66987CB115214E59E6EC978214934FB8'
    assert expected == md5_upper(secret + joined(params) + secret)
    assert signing.taobao_sign(params, secret) == expected


def test_taobao_hmac_does_not_wrap_secret():
    params = {'method': 'taobao.itemcats.get', 'parent_cid': '0'}
    secret = 's3cret'
    body = joined(params)
    expected = (
        hmac
        .new(secret.encode(), body.encode(), hashlib.md5)
        .hexdigest()
        .upper()
    )
    assert signing.taobao_sign(params, secret, method='hmac') == expected


def test_taobao_hmac_sha256():
    params = {'method': 'taobao.item.add', 'cid': '50000671'}
    secret = 's3cret'
    expected = (
        hmac
        .new(secret.encode(), joined(params).encode(), hashlib.sha256)
        .hexdigest()
        .upper()
    )
    assert signing.taobao_sign(params, secret, method='hmac-sha256') == expected


def test_taobao_rejects_unknown_method():
    with pytest.raises(ValueError):
        signing.taobao_sign({'a': 'b'}, 's3cret', method='sha1')


def test_pdd_sign_is_uppercase_double_secret():
    params = {
        'type': 'pdd.goods.cats.get',
        'client_id': 'cid123',
        'timestamp': '1700000000',
        'data_type': 'JSON',
        'parent_cat_id': '0',
    }
    secret = 'pddsecret'
    expected = md5_upper(secret + joined(params) + secret)
    assert signing.pdd_sign(params, secret) == expected
    assert expected == expected.upper()
    assert len(expected) == 32


def test_douyin_md5_is_lowercase_and_skips_two_params():
    params = {
        'app_key': '7000',
        'method': 'product.addV2',
        'param_json': '{"category_leaf_id":"1"}',
        'timestamp': '2021-06-07 17:34:46',
        'v': '2',
        'access_token': 'tok',
        'sign_method': 'md5',
    }
    secret = 'appsecret'
    body = joined(params, skip=('access_token', 'sign_method', 'sign'))
    expected = md5_lower(secret + body + secret)
    assert signing.douyin_sign(params, secret) == expected
    # The skipped values must genuinely not affect the digest.
    without = {
        key: value
        for key, value in params.items()
        if key not in ('access_token', 'sign_method')
    }
    assert signing.douyin_sign(without, secret) == expected


def test_douyin_hmac_sha256():
    params = {'app_key': '7000', 'method': 'token.create'}
    secret = 'appsecret'
    expected = (
        hmac
        .new(secret.encode(), joined(params).encode(), hashlib.sha256)
        .hexdigest()
        .lower()
    )
    assert signing.douyin_sign(params, secret, method='hmac-sha256') == expected


def test_sorted_param_string_skips_empty_and_none():
    params = {'b': '', 'a': '1', 'c': None, 'd': 0}
    assert signing.sorted_param_string(params) == 'a1d0'


def test_taobao_and_pdd_share_the_rule_but_douyin_differs_in_case():
    params = {'a': '1'}
    secret = 's'
    top = signing.taobao_sign(params, secret)
    pdd = signing.pdd_sign(params, secret)
    douyin = signing.douyin_sign(params, secret)
    # Both wrap the secret and upper-case the hex.
    assert top == pdd == douyin.upper()
    assert douyin == douyin.lower()
