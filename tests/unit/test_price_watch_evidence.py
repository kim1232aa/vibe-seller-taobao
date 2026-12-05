from __future__ import annotations

import base64
import importlib

import pytest

pytestmark = pytest.mark.unit


async def test_successful_public_capture_persists_screenshot_evidence(
    tmp_path,
    monkeypatch,
):
    assert importlib.util.find_spec('app.taobao_collect.price_watch_evidence')
    evidence = importlib.import_module(
        'app.taobao_collect.price_watch_evidence'
    )
    browser = importlib.import_module('app.taobao_collect.price_watch_browser')
    monkeypatch.setattr(evidence, 'EVIDENCE_ROOT', tmp_path)
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8'
        '/x8AAusB9Wl6KXIAAAAASUVORK5CYII='
    )
    watch = {
        'id': 'watch-acme',
        'url': 'https://item.taobao.com/item.htm?id=100000000001',
        'price_selector': '',
    }

    class Lease:
        closed = False

        async def close(self):
            self.closed = True

        async def send(self, method, params):
            if method == 'Page.navigate':
                return {'frameId': 'acme'}
            if method == 'Page.captureScreenshot':
                return {'data': base64.b64encode(png).decode()}
            if params.get('expression') == 'location.href':
                return {'result': {'value': watch['url']}}
            return {
                'result': {
                    'value': {
                        'ok': True,
                        'value': {
                            'status': 'ok',
                            'price_text': '100',
                            'basis': 'public',
                        },
                    }
                }
            }

    lease = Lease()

    async def open_lease(_watch):
        return lease

    async def no_sleep(_ms):
        pass

    monkeypatch.setattr(browser, '_open_lease', open_lease)
    result = await browser.collect_public_price(watch, sleep=no_sleep)
    assert result['status'] == 'ok'
    path = evidence.evidence_path(watch['id'], result['screenshot_id'])
    assert path.read_bytes() == png
    assert lease.closed
    with pytest.raises(ValueError):
        evidence.evidence_path('../bad', result['screenshot_id'])
