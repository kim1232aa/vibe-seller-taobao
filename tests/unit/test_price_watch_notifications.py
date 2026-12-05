from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.scheduler import price_watch

pytestmark = pytest.mark.unit


@pytest.mark.parametrize('owner,ok', [('u-acme', True), ('u-other', False)])
async def test_notifications_use_owned_bot_and_existing_sender(
    monkeypatch,
    owner,
    ok,
):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, _model, _identifier):
            return SimpleNamespace(
                created_by=owner,
                platform='wecom',
                secret=None,
                webhook_url='https://example.com/placeholder',
                keyword=None,
            )

    async def send(_platform, _url, _secret, content, **_kwargs):
        if not ok:
            pytest.fail('another user bot must never be sent a message')
        assert '100 → 120' in content
        assert '(20%)' in content
        assert 'widget-006' in content
        return True, ''

    monkeypatch.setattr(price_watch, 'async_session', Session)
    monkeypatch.setattr(price_watch.base, 'send_message', send)
    result = await price_watch.notify_price_alert(
        {
            'owner_id': 'u-acme',
            'notify_bot_id': 'bot-acme',
            'label': 'widget-006',
            'url': 'https://example.com/widget-006',
        },
        {'old_price': '100', 'new_price': '120', 'change_percent': '20'},
    )
    assert result is ok
