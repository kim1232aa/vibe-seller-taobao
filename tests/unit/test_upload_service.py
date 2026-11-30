"""Upload policy: one challenge retry, then a cooldown instead of hammering."""

import pytest

from app.taobao_publish.upload_gate import UploadCooldown, UploadGate
from app.taobao_publish.upload_service import (
    UploadFailure,
    UploadPaused,
    UploadService,
)

pytestmark = pytest.mark.unit


class _Gate:
    def __init__(self):
        self.calls = []
        self.cooldown = 0.0

    async def begin(self):
        self.calls.append('begin')
        if self.cooldown:
            raise UploadCooldown(self.cooldown)

    def record_success(self):
        self.calls.append('success')

    def record_challenge(self):
        self.calls.append('challenge')

    def record_failure(self):
        self.calls.append('failure')


class _Transport:
    def __init__(self, results):
        self.results = list(results)
        self.posts = 0

    async def post(self):
        self.posts += 1
        return self.results.pop(0)


def _parse(raw):
    if raw.get('status') != 200:
        error = UploadFailure('blocked', 'human_required')
        raise error
    return raw['body']


def _ok(body='ok'):
    return {'status': 200, 'body': body}


def _blocked():
    return {'status': 500, 'body': 'challenge'}


@pytest.mark.asyncio
async def test_success_records_a_healthy_endpoint():
    gate = _Gate()
    service = UploadService(
        transport=_Transport([_ok()]), parse=_parse, gate=gate
    )

    assert await service.upload() == 'ok'
    assert gate.calls == ['begin', 'success']


@pytest.mark.asyncio
async def test_one_retry_after_a_cleared_challenge():
    gate = _Gate()
    transport = _Transport([_blocked(), _ok('retried')])
    solved = []

    async def challenger():
        solved.append(True)
        return {'cleared': True}

    service = UploadService(
        transport=transport,
        parse=_parse,
        gate=gate,
        challenger=challenger,
    )

    assert await service.upload() == 'retried'
    assert transport.posts == 2
    assert solved == [True]
    assert gate.calls == ['begin', 'success']


@pytest.mark.asyncio
async def test_uncleared_challenge_is_not_retried_and_earns_a_cooldown():
    gate = _Gate()
    transport = _Transport([_blocked()])

    async def challenger():
        return {'cleared': False}

    service = UploadService(
        transport=transport,
        parse=_parse,
        gate=gate,
        challenger=challenger,
    )

    with pytest.raises(UploadFailure):
        await service.upload()

    assert transport.posts == 1
    assert gate.calls == ['begin', 'challenge']


@pytest.mark.asyncio
async def test_blocked_after_retry_still_marks_a_challenge():
    gate = _Gate()
    transport = _Transport([_blocked(), _blocked()])

    async def challenger():
        return {'cleared': True}

    service = UploadService(
        transport=transport,
        parse=_parse,
        gate=gate,
        challenger=challenger,
    )

    with pytest.raises(UploadFailure) as error:
        await service.upload()

    assert error.value.kind == 'human_required'
    assert transport.posts == 2
    assert gate.calls == ['begin', 'challenge']


@pytest.mark.asyncio
async def test_active_cooldown_refuses_before_any_request():
    gate = _Gate()
    gate.cooldown = 900
    transport = _Transport([_ok()])
    service = UploadService(transport=transport, parse=_parse, gate=gate)

    with pytest.raises(UploadPaused) as error:
        await service.upload()

    assert error.value.remaining_s == 900
    assert transport.posts == 0


@pytest.mark.asyncio
async def test_page_fetch_failure_is_a_network_error():
    gate = _Gate()
    service = UploadService(
        transport=_Transport([{'status': 0, 'error': 'TypeError'}]),
        parse=_parse,
        gate=gate,
    )

    with pytest.raises(UploadFailure) as error:
        await service.upload()

    assert error.value.kind == 'network_error'
    assert gate.calls == ['begin', 'failure']


@pytest.mark.asyncio
async def test_real_gate_paces_two_uploads():
    gate = UploadGate(min_interval_s=0, challenge_cooldown_s=0)
    service = UploadService(
        transport=_Transport([_ok(), _ok()]), parse=_parse, gate=gate
    )

    await service.upload()
    await service.upload()

    assert gate.snapshot()['cooldown_remaining_s'] == 0
