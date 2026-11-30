"""window.Json detail fallback: priority, no overwrite, no invention."""

from __future__ import annotations

import json

import pytest

from app.taobao_collect import window_json

pytestmark = pytest.mark.unit


def _base():
    return {'item_id': '1', 'title': 't', 'images': ['https://a/1.jpg']}


def test_pc_html_wins_and_pic_meta_is_kept():
    window = {
        'found': True,
        'html': '<div><img src="https://img.alicdn.com/a.jpg"></div>',
        'picMeta': [
            {'url': 'https://img.alicdn.com/b.jpg', 'width': 800, 'height': 800}
        ],
        'wireless': ['https://img.alicdn.com/c.jpg'],
    }
    merged = window_json.merge_window_json(_base(), window)
    assert merged['desc']['images'] == ['https://img.alicdn.com/a.jpg']
    assert merged['desc']['pic_meta'][0]['width'] == 800


def test_falls_back_to_pic_meta_then_wireless():
    meta_only = {
        'found': True,
        'html': '',
        'picMeta': [
            {'url': 'https://img.alicdn.com/b.jpg', 'width': 0, 'height': 0}
        ],
        'wireless': ['https://img.alicdn.com/c.jpg'],
    }
    assert window_json.merge_window_json(_base(), meta_only)['desc'][
        'images'
    ] == ['https://img.alicdn.com/b.jpg']

    wireless_only = {
        'found': True,
        'html': '',
        'picMeta': [],
        'wireless': ['https://img.alicdn.com/c.jpg'],
    }
    assert window_json.merge_window_json(_base(), wireless_only)['desc'][
        'images'
    ] == ['https://img.alicdn.com/c.jpg']


def test_existing_images_are_not_overwritten():
    data = _base()
    data['desc'] = {'images': ['https://img.alicdn.com/keep.jpg']}
    window = {
        'found': True,
        'html': '<img src="https://img.alicdn.com/x.jpg">',
        'picMeta': [],
        'wireless': [],
    }
    merged = window_json.merge_window_json(data, window)
    assert merged['desc']['images'] == ['https://img.alicdn.com/keep.jpg']


def test_missing_or_empty_window_is_untouched():
    data = _base()
    assert window_json.merge_window_json(data, None) == data
    assert (
        window_json.merge_window_json(
            data, {'found': False, 'html': '', 'picMeta': [], 'wireless': []}
        )
        == data
    )


def test_template_content_pic_meta_shape_parses():
    window = {
        'found': True,
        'html': '',
        'picMeta': [
            {
                'url': 'https://img.alicdn.com/p.jpg',
                'width': 750,
                'height': 1000,
            },
            {'url': 'https://img.alicdn.com/q.jpg', 'width': 0, 'height': 0},
        ],
        'wireless': [],
    }
    merged = window_json.merge_window_json(_base(), window)
    assert merged['desc']['images'] == [
        'https://img.alicdn.com/p.jpg',
        'https://img.alicdn.com/q.jpg',
    ]
    assert json.loads(json.dumps(merged))['desc']['images'][0].endswith('p.jpg')
