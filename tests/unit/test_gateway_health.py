"""Tests for gateway health scoring and upload-quota cooldown."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.main_3_4.gateway_health import (
    Cooldown,
    Health,
    UpstreamError,
    is_upload_quota,
    order_keys_by_health,
    score_account,
    sort_by_health,
)

pytestmark = pytest.mark.unit


def test_score_account_matches_source_formula():
    health = Health(
        identity='key-a',
        upload_count_today=0,
        access_token_status='valid',
        last_remote_check_result='ok',
        status_category='normal',
        quota=10,
        success=8,
        fail=2,
        image_inflight=2,
    )
    # 3000 + 1000 + 500 + 500 + 200 + round(8*400/10)=320 - 300 = 5220
    assert score_account(health) == 5220


def test_throttled_short_circuits_and_severe_failure_penalty():
    assert score_account(Health(upload_throttled=True)) == -20000
    # upload 0 => +3000; success ratio round(1*400/31)=13; severe penalty -600.
    assert score_account(Health(success=1, fail=30)) == 2413
    assert score_account(Health(success=1, fail=1)) == 3200
    override = Health(health_score=12345)
    assert score_account(override) == 12345


def test_sort_by_health_desc_then_identity():
    items = [
        Health(identity='b', upload_count_today=5),
        Health(identity='a', upload_count_today=0),
        Health(identity='c', upload_count_today=0),
    ]
    ordered = sort_by_health(items)
    assert [h.identity for h in ordered] == ['a', 'c', 'b']


def test_upload_quota_detection_ignores_generic_429():
    assert is_upload_quota(UpstreamError(status_code=429, message='rate limited')) is False
    assert is_upload_quota(UpstreamError(message='file_upload_throttled')) is True
    assert is_upload_quota(UpstreamError(message='文件上传上限')) is True


def test_cooldown_note_block_and_expiry():
    now = datetime(2026, 12, 3, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    cd = Cooldown(clock=clock)
    quota_err = UpstreamError(message='file_upload_throttled')
    assert cd.note('Key-A', quota_err) is True
    assert cd.blocked('key-a') is True
    assert cd.blocked('other') is False
    assert cd.note('key-a', UpstreamError(message='generic')) is False

    later = now + timedelta(hours=25)
    cd.clock = lambda: later
    assert cd.blocked('key-a') is False
    assert cd.snapshot() == {}


def test_order_keys_skips_blocked_and_prefers_health():
    now = datetime(2026, 12, 3, tzinfo=UTC)
    cd = Cooldown(clock=lambda: now)
    cd.note('bad', UpstreamError(message='file_upload_throttled'))
    health = {
        'good': Health(identity='good', upload_count_today=0),
        'bad': Health(identity='bad', upload_count_today=9),
    }
    ordered = order_keys_by_health(['bad', 'good'], health, cd)
    assert ordered == ['good']


def test_cooldown_restore_drops_expired_entries():
    now = datetime(2026, 12, 3, tzinfo=UTC)
    cd = Cooldown(clock=lambda: now)
    cd.restore({
        'A': now + timedelta(hours=1),
        'B': now - timedelta(hours=1),
    })
    assert cd.blocked('a') is True
    assert cd.blocked('b') is False
