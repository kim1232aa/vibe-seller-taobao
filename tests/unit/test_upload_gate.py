"""Pacing and cooldown rules for image uploads."""

import pytest

from app.taobao_publish.upload_gate import UploadCooldown, UploadGate

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def _gate(**kwargs):
    clock = _Clock()
    gate = UploadGate(
        min_interval_s=kwargs.pop('min_interval_s', 5.0),
        challenge_cooldown_s=kwargs.pop('challenge_cooldown_s', 900.0),
        failure_cooldown_s=kwargs.pop('failure_cooldown_s', 60.0),
        clock=clock,
        sleep=clock.sleep,
        **kwargs,
    )
    return gate, clock


@pytest.mark.asyncio
async def test_first_upload_waits_for_nothing_and_second_waits_the_gap():
    gate, clock = _gate()

    await gate.begin()
    await gate.begin()

    assert clock.slept == [5.0]


@pytest.mark.asyncio
async def test_challenge_pauses_uploads_and_reports_the_remaining_time():
    gate, _ = _gate()
    gate.record_challenge()

    with pytest.raises(UploadCooldown) as error:
        await gate.begin()

    assert 899 <= error.value.remaining_s <= 900


@pytest.mark.asyncio
async def test_success_clears_the_cooldown():
    gate, _ = _gate()
    gate.record_challenge()

    gate.record_success()
    await gate.begin()

    assert gate.snapshot()['cooldown_remaining_s'] == 0


@pytest.mark.asyncio
async def test_failure_only_earns_the_short_pause():
    gate, _ = _gate()
    gate.record_failure()

    assert gate.snapshot()['cooldown_remaining_s'] == 60.0


def test_environment_overrides_the_defaults(monkeypatch):
    monkeypatch.setenv('UPLOAD_MIN_INTERVAL_S', '0.5')
    monkeypatch.setenv('UPLOAD_CHALLENGE_COOLDOWN_S', '30')

    gate = UploadGate()

    assert gate.min_interval_s == 0.5
    assert gate.snapshot()['challenge_cooldown_s'] == 30


def test_invalid_environment_values_fall_back_to_defaults(monkeypatch):
    monkeypatch.setenv('UPLOAD_MIN_INTERVAL_S', 'not-a-number')

    assert UploadGate().min_interval_s == 5.0
