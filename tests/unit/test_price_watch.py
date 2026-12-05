from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import importlib

import pytest

pytestmark = pytest.mark.unit


def module():
    spec = importlib.util.find_spec('app.taobao_collect.price_watch')
    assert spec is not None, 'price watch execution layer is missing'
    return importlib.import_module('app.taobao_collect.price_watch')


def repo(tmp_path):
    return module().PriceWatchRepository(tmp_path / 'ledger.sqlite3')


def test_price_validation_accepts_only_public_product_and_single_price(
    tmp_path,
):
    mod = module()
    for url in [
        'https://example.com/item',
        'https://shop.taobao.com/',
        'https://item.taobao.com.evil.com/item.htm?id=100000000001',
    ]:
        with pytest.raises(ValueError):
            mod.canonical_product_url(url)
    assert mod.parse_price('￥1,200.50') == Decimal('1200.50')
    for price in ['0', 'NaN', '12-15', '12起', '满100减20', '--']:
        with pytest.raises(ValueError):
            mod.parse_price(price)


async def test_persistent_price_ledger_strict_threshold_both_directions(
    tmp_path,
):
    mod = module()
    ledger = repo(tmp_path)
    watch = ledger.create(
        'u-acme',
        {
            'url': 'https://item.taobao.com/item.htm?id=100000000001',
            'label': 'widget-006',
            'threshold_percent': '5',
            'interval_minutes': 60,
        },
    )
    now = datetime(2026, 11, 1, tzinfo=UTC)
    values = iter(['100', '105', '111', '100'])

    async def collect(_watch):
        return {'status': 'ok', 'price_text': next(values), 'basis': 'public'}

    for index in range(4):
        await mod.check_watch(
            ledger,
            watch['id'],
            collect=collect,
            now=now + timedelta(hours=index),
        )
    reopened = mod.PriceWatchRepository(tmp_path / 'ledger.sqlite3')
    assert [r['price'] for r in reopened.history('u-acme', watch['id'])] == [
        '100',
        '105',
        '111',
        '100',
    ]
    alerts = reopened.alerts('u-acme')
    assert len(alerts) == 2
    assert {a['direction'] for a in alerts} == {'up', 'down'}
    assert reopened.list_watches('u-other') == []
    assert reopened.alerts('u-other') == []


async def test_challenge_pauses_and_resume_is_required(tmp_path):
    mod = module()
    ledger = repo(tmp_path)
    watch = ledger.create(
        'u-acme',
        {
            'url': 'https://detail.tmall.com/item.htm?id=100000000001',
        },
    )

    async def collect(_watch):
        return {'status': 'human_required', 'message': '请拖动滑块'}

    result = await mod.check_watch(ledger, watch['id'], collect=collect)
    assert result['paused']
    assert result['status'] == 'human_required'
    assert ledger.history('u-acme', watch['id']) == []

    async def must_not_collect(_watch):
        pytest.fail('paused watch must not touch browser')

    await mod.check_watch(ledger, watch['id'], collect=must_not_collect)
    ledger.update('u-acme', watch['id'], {'paused': False})
    assert not ledger.get('u-acme', watch['id'])['paused']


async def test_basis_change_never_becomes_price_change_alert(tmp_path):
    mod = module()
    ledger = repo(tmp_path)
    watch = ledger.create(
        'u-acme',
        {
            'url': 'https://item.taobao.com/item.htm?id=100000000001',
        },
    )
    samples = iter([
        {'status': 'ok', 'price_text': '100', 'basis': 'public'},
        {'status': 'ok', 'price_text': '50', 'basis': 'coupon'},
    ])

    async def collect(_watch):
        return next(samples)

    await mod.check_watch(ledger, watch['id'], collect=collect)
    result = await mod.check_watch(ledger, watch['id'], collect=collect)
    assert result['status'] == 'error'
    assert ledger.alerts('u-acme') == []
    assert ledger.get('u-acme', watch['id'])['last_price'] == '100'


async def test_due_tick_preserves_frequency_on_failure_and_notifies(tmp_path):
    mod = module()
    ledger = repo(tmp_path)
    now = datetime(2026, 11, 1, tzinfo=UTC)
    watch = ledger.create(
        'u-acme',
        {
            'url': 'https://item.taobao.com/item.htm?id=100000000001',
            'interval_minutes': 30,
            'notify_bot_id': 'bot-acme',
        },
    )
    samples = iter(['100', '120'])

    async def collect(_watch):
        return {'status': 'ok', 'price_text': next(samples), 'basis': 'public'}

    notices = []

    async def notify(target, alert):
        notices.append((target['owner_id'], alert['new_price']))
        return False

    assert (
        await mod.run_due(ledger, collect=collect, notify=notify, now=now) == 1
    )
    assert (
        await mod.run_due(
            ledger,
            collect=collect,
            notify=notify,
            now=now + timedelta(minutes=29),
        )
        == 0
    )
    assert (
        await mod.run_due(
            ledger,
            collect=collect,
            notify=notify,
            now=now + timedelta(minutes=30),
        )
        == 1
    )
    assert notices == [('u-acme', '120')]
    alert = ledger.alerts('u-acme')[0]
    assert alert['notification_status'] == 'failed'
    ledger.acknowledge('u-acme', alert['id'])
    assert ledger.alerts('u-acme')[0]['acknowledged']
    assert ledger.get('u-acme', watch['id'])['last_price'] == '120'


async def test_failed_collection_spends_slot_and_keeps_last_price(tmp_path):
    mod = module()
    ledger = repo(tmp_path)
    watch = ledger.create(
        'u-acme',
        {
            'url': 'https://item.taobao.com/item.htm?id=100000000001',
        },
    )
    now = datetime(2026, 11, 1, tzinfo=UTC)

    async def collect(_watch):
        raise RuntimeError('offline')

    assert await mod.run_due(ledger, collect=collect, now=now) == 1
    assert await mod.run_due(ledger, collect=collect, now=now) == 0
    result = ledger.get('u-acme', watch['id'])
    assert result['status'] == 'error'
    assert result['last_price'] is None


def test_owner_isolation_and_invalid_settings(tmp_path):
    ledger = repo(tmp_path)
    watch = ledger.create(
        'u-acme',
        {
            'url': 'https://item.taobao.com/item.htm?id=100000000001',
        },
    )
    with pytest.raises(KeyError):
        ledger.update('u-other', watch['id'], {'paused': True})
    for values in [
        {'threshold_percent': 0},
        {'interval_minutes': 0},
        {'threshold_percent': 'NaN'},
    ]:
        with pytest.raises(ValueError):
            ledger.update('u-acme', watch['id'], values)
