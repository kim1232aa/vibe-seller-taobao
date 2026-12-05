"""Unit tests for competitor scan pacing: floors, clamping, pause/resume."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.competitor.policy import (
    DEFAULT_MAX_PAGES,
    DEFAULT_MIN_INTERVAL_S,
    MAX_PAGES_CAP,
    MIN_INTERVAL_FLOOR_S,
    PAGE_GAP_FLOOR_S,
    ScanCooldown,
    ScanPaused,
    ScanPolicy,
    ShopPacer,
    seconds_since_iso,
)

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class TestScanPolicy:
    def test_defaults_are_slow(self):
        policy = ScanPolicy()
        assert policy.min_interval_s == DEFAULT_MIN_INTERVAL_S == 30.0
        assert policy.max_pages == DEFAULT_MAX_PAGES == 3

    def test_clamp_raises_fast_values_to_the_floor(self):
        policy = ScanPolicy(
            min_interval_s=1, max_pages=99, page_gap_s=0,
            challenge_cooldown_s=1,
        ).clamped()
        assert policy.min_interval_s == MIN_INTERVAL_FLOOR_S
        assert policy.max_pages == MAX_PAGES_CAP
        assert policy.page_gap_s == PAGE_GAP_FLOOR_S
        assert policy.challenge_cooldown_s == 60.0

    def test_clamp_keeps_slower_values(self):
        policy = ScanPolicy(
            min_interval_s=120, max_pages=1, page_gap_s=30
        ).clamped()
        assert (policy.min_interval_s, policy.max_pages, policy.page_gap_s) == (
            120, 1, 30
        )

    def test_from_mapping_reports_every_adjustment(self):
        policy, notes = ScanPolicy.from_mapping(
            {'min_interval_s': 2, 'max_pages': 50, 'page_gap_s': 'bad'}
        )
        assert policy.min_interval_s == MIN_INTERVAL_FLOOR_S
        assert policy.max_pages == MAX_PAGES_CAP
        assert len(notes) == 3
        assert any('page_gap_s' in n for n in notes)

    def test_from_env_reads_the_four_variables(self, monkeypatch):
        monkeypatch.setenv('COMPETITOR_SCAN_MIN_INTERVAL_S', '90')
        monkeypatch.setenv('COMPETITOR_SCAN_MAX_PAGES', '2')
        monkeypatch.setenv('COMPETITOR_SCAN_PAGE_GAP_S', '20')
        monkeypatch.setenv('COMPETITOR_SCAN_CHALLENGE_COOLDOWN_S', '600')
        policy = ScanPolicy.from_env()
        assert policy.min_interval_s == 90
        assert policy.max_pages == 2
        assert policy.page_gap_s == 20
        assert policy.challenge_cooldown_s == 600

    def test_as_dict_exposes_the_floors(self):
        data = ScanPolicy().as_dict()
        assert data['min_interval_floor_s'] == MIN_INTERVAL_FLOOR_S
        assert data['max_pages_cap'] == MAX_PAGES_CAP


class TestSecondsSinceIso:
    def test_unknown_timestamp_is_infinite(self):
        assert seconds_since_iso(None) == float('inf')
        assert seconds_since_iso('not-a-date') == float('inf')

    def test_elapsed_seconds(self):
        now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
        stamp = (now - timedelta(seconds=45)).isoformat()
        assert seconds_since_iso(stamp, now=now) == pytest.approx(45)

    def test_naive_timestamp_is_treated_as_utc(self):
        now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
        assert seconds_since_iso('2026-12-03T11:59:00', now=now) == 60


class TestShopPacer:
    async def test_second_scan_waits_out_the_gap(self):
        clock = _Clock()
        pacer = ShopPacer(
            ScanPolicy(min_interval_s=30), clock=clock, sleep=clock.sleep
        )
        await pacer.begin('shop-1')
        await pacer.begin('shop-1')
        assert clock.slept == [30.0]

    async def test_different_shops_do_not_share_the_gap(self):
        clock = _Clock()
        pacer = ShopPacer(
            ScanPolicy(min_interval_s=30), clock=clock, sleep=clock.sleep
        )
        await pacer.begin('shop-1')
        await pacer.begin('shop-2')
        assert clock.slept == []

    async def test_challenge_pauses_until_a_human_resumes(self):
        clock = _Clock()
        pacer = ShopPacer(
            ScanPolicy(challenge_cooldown_s=600), clock=clock,
            sleep=clock.sleep,
        )
        await pacer.begin('shop-1')
        pacer.record_challenge('shop-1', '拖动滑块')
        clock.now += 10_000
        with pytest.raises(ScanPaused) as exc:
            await pacer.begin('shop-1')
        assert '拖动滑块' in str(exc.value)
        assert pacer.snapshot('shop-1')['paused'] is True
        pacer.resume('shop-1')
        await pacer.begin('shop-1')
        assert pacer.snapshot('shop-1')['paused'] is False

    async def test_cooldown_refuses_without_waiting(self):
        clock = _Clock()
        pacer = ShopPacer(
            ScanPolicy(challenge_cooldown_s=600), clock=clock,
            sleep=clock.sleep,
        )
        await pacer.begin('shop-1')
        pacer.record_failure('shop-1')
        with pytest.raises(ScanCooldown) as exc:
            await pacer.begin('shop-1')
        assert exc.value.remaining_s == pytest.approx(60)
        assert clock.slept == []

    async def test_success_clears_cooldown_but_not_a_human_pause(self):
        clock = _Clock()
        pacer = ShopPacer(ScanPolicy(), clock=clock, sleep=clock.sleep)
        await pacer.begin('shop-1')
        pacer.record_challenge('shop-1', '安全验证')
        pacer.record_success('shop-1')
        assert pacer.pause_reason('shop-1') == '安全验证'
        pacer.resume('shop-1')
        pacer.record_failure('shop-1')
        pacer.record_success('shop-1')
        assert pacer.snapshot('shop-1')['cooldown_remaining_s'] == 0

    async def test_set_policy_keeps_existing_pauses(self):
        clock = _Clock()
        pacer = ShopPacer(ScanPolicy(), clock=clock, sleep=clock.sleep)
        pacer.record_challenge('shop-1', '验证码')
        pacer.set_policy(ScanPolicy(min_interval_s=5))
        assert pacer.policy.min_interval_s == MIN_INTERVAL_FLOOR_S
        assert pacer.pause_reason('shop-1') == '验证码'
