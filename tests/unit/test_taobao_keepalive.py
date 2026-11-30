"""Unit tests for the Taobao keepalive scheduler (offline, injected time)."""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import os
import sys
from zoneinfo import ZoneInfo

import pytest

from app.browser import (
    chrome as chrome_mod,
    cookie_vault,
    manager as manager_mod,
    taobao_auth,
)
from app.scheduler import cron, taobao_keepalive as tk
from app.utils import timezone as tz_mod

pytestmark = pytest.mark.unit


class _Store:
    def __init__(
        self,
        store_id: str,
        platforms: list[str] | str | None,
        name: str = 'demo-shop',
    ):
        self.id = store_id
        self.name = name
        self.platforms = (
            json.dumps(platforms) if isinstance(platforms, list) else platforms
        )


def _spec() -> taobao_auth.PlatformSpec:
    spec = taobao_auth.platform_of('taobao')
    assert spec is not None
    return spec


def _taobao_cookie(
    name: str, value: str = 'x' * 12, expires: float = -1
) -> dict:
    return {
        'name': name,
        'value': value,
        'domain': '.taobao.com',
        'path': '/',
        'expires': expires,
    }


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tk, '_KEEPALIVE_DIR', tmp_path / 'ka')
    return tmp_path / 'ka'


@pytest.fixture(autouse=True)
def default_server_timezone(monkeypatch):
    if hasattr(tk, 'get_server_timezone'):
        monkeypatch.setattr(tk, 'get_server_timezone', lambda: 'UTC')


class TestSlotDue:
    def test_slot_fires_inside_grace_window(self):
        state = tk.CheckState('s1', 'taobao')
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)
        assert tk.slot_due(0, now, state) is True

    def test_slot_before_time_not_due(self):
        state = tk.CheckState('s1', 'taobao')
        now = datetime(2026, 11, 23, 9, 59, 0, tzinfo=UTC)
        assert tk.slot_due(0, now, state) is False

    def test_slot_past_grace_dropped_not_caught_up(self):
        state = tk.CheckState('s1', 'taobao')
        now = datetime(2026, 11, 23, 11, 30, 0, tzinfo=UTC)
        assert tk.slot_due(0, now, state) is False

    def test_same_day_fires_once(self):
        state = tk.CheckState('s1', 'taobao', last_slot_day='2026-11-23')
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)
        assert tk.slot_due(0, now, state) is False

    def test_next_day_fires_again(self):
        state = tk.CheckState('s1', 'taobao', last_slot_day='2026-11-23')
        now = datetime(2026, 11, 24, 10, 0, 30, tzinfo=UTC)
        assert tk.slot_due(0, now, state) is True

    def test_staggered_slot_follows_index(self):
        state = tk.CheckState('s2', 'taobao')
        now = datetime(2026, 11, 23, 10, 30, 30, tzinfo=UTC)
        assert tk.slot_due(1, now, state) is True
        assert tk.slot_due(0, now, state) is False


class TestMarkRanBeforeExec:
    def test_mark_ran_records_slot_before_execution(self):
        state = tk.CheckState('s1', 'taobao')
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)
        marked = tk.mark_ran(state, now)
        assert marked.last_slot_day == '2026-11-23'
        assert marked.last_slot_hhmm == '10:00'
        tk.save_state(marked)
        assert tk.load_state('s1', 'taobao').last_slot_day == '2026-11-23'

    def test_crash_after_mark_does_not_refire(self):
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)
        state = tk.mark_ran(tk.CheckState('s1', 'taobao'), now)
        tk.save_state(state)
        assert tk.slot_due(0, now, tk.load_state('s1', 'taobao')) is False


class TestNonClobberingCheckPatch:
    def test_probe_failure_preserves_last_login_at(self):
        state = tk.CheckState(
            's1',
            'taobao',
            last_login_at='2026-11-22T02:00:00+00:00',
        )
        after = tk.apply_check_result(state, None, 'probe failed')
        assert after.last_login_at == '2026-11-22T02:00:00+00:00'
        assert after.last_check_error == 'probe failed'

    def test_success_updates_login_and_clears_error(self):
        state = tk.CheckState('s1', 'taobao', last_check_error='old')
        after = tk.apply_check_result(state, True, None)
        assert after.last_login_at is not None
        assert after.last_check_error is None

    def test_logged_out_is_a_real_result_not_an_error(self):
        state = tk.CheckState('s1', 'taobao', last_login_at='old')
        after = tk.apply_check_result(state, False, None)
        assert after.last_login_at is None
        assert after.last_check_error is None


class TestStoreLockSkipping:
    async def test_busy_store_is_skipped_not_queued(self):
        lock = tk.store_lock('s-busy')
        async with lock:
            ran = asyncio.Event()

            async def open_tab(url):
                ran.set()
                raise AssertionError('must not open a tab when busy')

            state = await tk.run_keepalive_once(
                _Store('s-busy', ['taobao']),
                _spec(),
                open_tab,
                busy=lock,
            )
            assert not ran.is_set()
            assert state == tk.load_state('s-busy', 'taobao')

    async def test_free_store_runs_the_check(self):
        calls = []

        async def open_tab(url):
            calls.append(url)

            async def send(method, params):
                if method == 'Runtime.evaluate':
                    return {
                        'result': {
                            'value': {
                                'href': 'https://qn.taobao.com/home.htm',
                                'readyState': 'complete',
                            }
                        }
                    }
                if method == 'Storage.getCookies':
                    return {
                        'cookies': [
                            _taobao_cookie('unb'),
                            _taobao_cookie('sgcookie'),
                            _taobao_cookie('cookie2'),
                            _taobao_cookie('_tb_token_'),
                        ]
                    }
                return {}

            return send

        async def fast_sleep(seconds):
            pass

        state = await tk.run_keepalive_once(
            _Store('s-free', ['taobao']),
            _spec(),
            open_tab,
            busy=asyncio.Lock(),
            sleep=fast_sleep,
        )
        assert calls == ['https://qn.taobao.com/home.htm']
        assert state.last_login_at is not None
        assert state.last_check_error is None

    async def test_sweep_snapshots_using_store_slug_path(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(tk, 'PROFILES_DIR', tmp_path)
        monkeypatch.setattr(sys, 'platform', 'linux', raising=False)
        monkeypatch.setenv('VIBE_COOKIE_VAULT_KEY', ('cd' * 32))
        profile = tmp_path / 'my-tb-shop'
        profile.mkdir()
        store = _Store('id-99', ['taobao'], name='My TB Shop')
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)
        vault = cookie_vault.CookieVault(tmp_path)

        async def open_tab(url):
            async def send(method, params):
                if method == 'Runtime.evaluate':
                    return {
                        'result': {
                            'value': {
                                'href': 'https://qn.taobao.com/home.htm',
                                'readyState': 'complete',
                            }
                        }
                    }
                if method == 'Storage.getCookies':
                    return {
                        'cookies': [
                            _taobao_cookie('unb', value='u123456'),
                            _taobao_cookie('sgcookie', value='s123456'),
                        ]
                    }
                return {}

            return send

        async def open_tab_for(s, platform):
            return open_tab

        async def fast_sleep(seconds):
            pass

        orig = tk.run_keepalive_once

        async def fast_once(*args, **kwargs):
            kwargs['sleep'] = fast_sleep
            return await orig(*args, **kwargs)

        monkeypatch.setattr(tk, 'run_keepalive_once', fast_once)
        await tk.sweep_due_stores([store], open_tab_for, now=now, vault=vault)
        loaded = await vault.load(profile, _spec())
        assert {c['name'] for c in loaded} == {'unb', 'sgcookie'}


class TestCheckStoreLogin:
    async def test_login_page_judged_logged_out(self):
        async def send(method, params):
            if method == 'Runtime.evaluate':
                return {
                    'result': {
                        'value': {
                            'href': 'https://loginmyseller.taobao.com/x',
                            'readyState': 'complete',
                        }
                    }
                }
            return {'cookies': []}

        result = await tk.check_store_login(
            send, 'https://qn.taobao.com/home.htm', _spec(), sleep=None
        )
        assert result is False

    async def test_probe_failure_returns_none_not_false(self):
        async def send(method, params):
            raise OSError('cdp port dead')

        result = await tk.check_store_login(
            send, 'https://qn.taobao.com/home.htm', _spec(), sleep=None
        )
        assert result is None

    async def test_logged_in_dwells_and_rechecks(self):
        sleeps = []

        async def send(method, params):
            if method == 'Runtime.evaluate':
                return {
                    'result': {
                        'value': {
                            'href': 'https://qn.taobao.com/home.htm',
                            'readyState': 'complete',
                        }
                    }
                }
            if method == 'Storage.getCookies':
                return {
                    'cookies': [
                        _taobao_cookie('unb'),
                        _taobao_cookie('sgcookie'),
                        _taobao_cookie('cookie2'),
                    ]
                }
            return {}

        async def record_sleep(seconds):
            sleeps.append(seconds)

        result = await tk.check_store_login(
            send,
            'https://qn.taobao.com/home.htm',
            _spec(),
            dwell_seconds=8,
            sleep=record_sleep,
        )
        assert result is True
        assert sleeps == [8]


class TestSweep:
    async def test_sweep_skips_not_running_browsers(self):
        store = _Store('s-off', ['taobao'])
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)

        async def open_tab_for(store, platform):
            return None

        results = await tk.sweep_due_stores([store], open_tab_for, now=now)
        assert len(results) == 1
        assert results[0].last_slot_day == '2026-11-23'
        assert results[0].last_check_error is None

    async def test_sweep_marks_slot_even_if_check_crashes(self):
        store = _Store('s-crash', ['taobao'])
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)

        async def open_tab(url):
            raise OSError('boom')

        async def open_tab_for(store, platform):
            return open_tab

        with pytest.raises(OSError):
            await tk.sweep_due_stores([store], open_tab_for, now=now)
        state = tk.load_state('s-crash', 'taobao')
        assert state.last_slot_day == '2026-11-23'
        assert state.last_login_at is None

    async def test_managed_platforms_filters_non_taobao(self):
        assert tk.managed_platforms(_Store('s', ['amazon'])) == []
        assert tk.managed_platforms(_Store('s', ['taobao'])) == ['taobao']
        assert tk.managed_platforms(_Store('s', ['amazon', 'tmall'])) == [
            'tmall'
        ]
        assert tk.managed_platforms(_Store('s', [])) == []


class TestStateRoundTrip:
    def test_state_round_trip(self, state_dir):
        state = tk.CheckState(
            's1',
            'taobao',
            last_check_at='2026-11-23T02:00:00+00:00',
            last_login_at='2026-11-23T02:00:00+00:00',
            last_slot_day='2026-11-23',
            last_slot_hhmm='10:00',
        )
        tk.save_state(state)
        assert tk.load_state('s1', 'taobao') == state

    def test_missing_state_is_default(self, state_dir):
        state = tk.load_state('nope', 'taobao')
        assert state.last_login_at is None
        assert state.last_slot_day is None


class TestChromeLifecycleHooks:
    async def test_restore_no_op_without_taobao_platforms(self):
        calls = []

        class _Ctx:
            async def new_cdp_session(self, page):
                calls.append('session')
                raise AssertionError('should not open a session')

        await chrome_mod.restore_taobao_cookies(_Ctx(), {})
        await chrome_mod.restore_taobao_cookies(
            _Ctx(), {'taobao_platforms': []}
        )
        assert calls == []

    async def test_restore_warns_not_crashes_when_vault_fails(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(chrome_mod, 'PROFILES_DIR', tmp_path)
        opened = []

        class _Page:
            pass

        class _Session:
            async def send(self, method, params):
                if method == 'Storage.getCookies':
                    return {'cookies': []}
                return {}

        class _Ctx:
            pages = [_Page()]

            async def new_cdp_session(self, page):
                opened.append('session')
                return _Session()

        monkeypatch.setattr(sys, 'platform', 'linux', raising=False)
        monkeypatch.delenv('VIBE_COOKIE_VAULT_KEY', raising=False)
        vault = cookie_vault.CookieVault(tmp_path)
        (tmp_path / 's1').mkdir()
        # Even if a vault error occurs during load, restore returns safely.
        with pytest.raises(cookie_vault.VaultUnavailableError):
            await vault.save(tmp_path / 's1', _spec(), [_taobao_cookie('unb')])
        await chrome_mod.restore_taobao_cookies(
            _Ctx(),
            {'taobao_platforms': ['taobao'], 'store_slug': 's1'},
        )
        assert opened == ['session']

    async def test_snapshot_and_restore_gap_fill_round_trip(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(chrome_mod, 'PROFILES_DIR', tmp_path)
        # Deterministic cross-platform master key on simulated Linux
        # so the test doesn't depend on host DPAPI/Keychain.
        monkeypatch.setattr(sys, 'platform', 'linux', raising=False)
        monkeypatch.setenv('VIBE_COOKIE_VAULT_KEY', ('ab' * 32))
        profile = tmp_path / 's-round'
        profile.mkdir()

        # Live browser at stop has cookie2 + unb (session cookie).
        stop_jar = [
            _taobao_cookie('cookie2', value='old-cookie2'),
            _taobao_cookie('unb', value='saved-unb'),
        ]
        # Next launch lost session cookie `unb` and already has a NEW
        # `cookie2` — restore must inject ONLY `unb` without overwriting.
        launch_jar = [
            _taobao_cookie('cookie2', value='newer-cookie2'),
        ]
        set_calls = []

        class _Page:
            pass

        class _StopSession:
            async def send(self, method, params):
                if method == 'Storage.getCookies':
                    return {'cookies': stop_jar}
                return {}

        class _StartSession:
            async def send(self, method, params):
                if method == 'Storage.getCookies':
                    return {'cookies': launch_jar}
                if method == 'Storage.setCookies':
                    set_calls.append(params['cookies'])
                    return {}
                return {}

        class _StopCtx:
            pages = [_Page()]

            async def new_cdp_session(self, page):
                return _StopSession()

        class _StartCtx:
            pages = [_Page()]

            async def new_cdp_session(self, page):
                return _StartSession()

        cfg = {'taobao_platforms': ['taobao'], 'store_slug': 's-round'}
        await chrome_mod.snapshot_taobao_cookies(_StopCtx(), cfg)
        await chrome_mod.restore_taobao_cookies(_StartCtx(), cfg)

        assert len(set_calls) == 1
        restored = set_calls[0]
        assert [c['name'] for c in restored] == ['unb']
        assert restored[0]['value'] == 'saved-unb'
        assert 'expires' not in restored[0]
        # Non-empty check so env cleanup doesn't hide anything.
        assert os.environ.get('VIBE_COOKIE_VAULT_KEY')


class TestKeepaliveTickRegistration:
    def test_cron_registers_taobao_keepalive(self, monkeypatch):
        added = []

        class _Scheduler:
            running = True

            def add_job(self, func, trigger, **kwargs):
                added.append((func, trigger, kwargs))

        monkeypatch.setattr(cron, 'scheduler', _Scheduler())
        monkeypatch.setattr(cron, '_register_waiting_checker', lambda: None)
        monkeypatch.setattr(cron, '_register_plan_reaper', lambda: None)
        monkeypatch.setattr(cron, '_register_stall_reaper', lambda: None)
        monkeypatch.setattr(cron, 'register_queue_reconciler', lambda s: None)
        monkeypatch.setattr(
            cron, '_register_idle_browser_sweeper', lambda: None
        )
        monkeypatch.setattr(cron, '_register_finalize_reaper', lambda: None)
        monkeypatch.setattr(cron, '_register_task_cleanup', lambda: None)
        monkeypatch.setattr(cron, 'register_install_heartbeat', lambda s: None)
        monkeypatch.setattr(cron, 'register_ai_setup_check', lambda s: None)

        cron.start_scheduler()
        ids = [kw.get('id') for _, _, kw in added]
        assert 'taobao_keepalive' in ids
        idx = ids.index('taobao_keepalive')
        func, trigger, kw = added[idx]
        assert trigger == 'interval'
        # Must tick strictly faster than the 120s slot grace window so
        # no scheduled slot is skipped between ticks (not 20 minutes!).
        assert kw.get('seconds') == 20
        assert 'minutes' not in kw
        assert kw['max_instances'] == 1
        assert kw['coalesce'] is True


class TestManagerBusyAndKeepaliveTab:
    def test_is_store_busy_respects_proxy_clients(self):
        mgr = manager_mod.BrowserManager()

        class _BusyBackend:
            def is_busy(self) -> bool:
                return True

        class _IdleBackend:
            def is_busy(self) -> bool:
                return False

        mgr._backends['s-busy'] = _BusyBackend()
        mgr._backends['s-idle'] = _IdleBackend()
        assert mgr.is_store_busy('s-busy') is True
        assert mgr.is_store_busy('s-idle') is False
        assert mgr.is_store_busy('s-missing') is False

    async def test_sweep_defers_busy_store_without_burning_slot(self):
        store = _Store('s-defer', ['taobao'])
        now = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)

        async def open_tab_for(s, platform):
            raise AssertionError('must not open a tab while busy')

        results = await tk.sweep_due_stores(
            [store], open_tab_for, now=now, is_busy=lambda s: True
        )
        assert results == []
        # Slot still open within the 120s grace window once busy clears.
        assert tk.load_state('s-defer', 'taobao').last_slot_day is None
        assert tk.slot_due(0, now, tk.load_state('s-defer', 'taobao')) is True


class TestManagerTaobaoPlatforms:
    def test_taobao_platforms_from_store(self):
        assert cookie_vault.store_taobao_platforms(
            json.dumps(['amazon', 'taobao', 'tmall'])
        ) == ['taobao', 'tmall']

    def test_invalid_json_yields_empty(self):
        assert cookie_vault.store_taobao_platforms('{broken') == []

    def test_no_platforms_yields_empty(self):
        assert cookie_vault.store_taobao_platforms(None) == []


class TestKeepaliveTimezone:
    def test_slots_land_at_10_00_local_and_ignore_wrong_utc_hour(
        self, monkeypatch
    ):
        # Exercise the real get_server_timezone() -> tzlocal plumbing.
        monkeypatch.setattr(
            tk, 'get_server_timezone', tz_mod.get_server_timezone, raising=False
        )
        monkeypatch.setattr(
            tz_mod, 'get_localzone_name', lambda: 'Asia/Shanghai'
        )
        state = tk.CheckState('s-sh', 'taobao')
        # 02:00:30 UTC == 10:00:30 Asia/Shanghai -> inside 10:00 grace window.
        shanghai_morning_utc = datetime(2026, 11, 23, 2, 0, 30, tzinfo=UTC)
        assert tk.slot_due(0, shanghai_morning_utc, state) is True
        # 10:00:30 UTC == 18:00:30 Asia/Shanghai -> wrong local hour, must not fire.
        wrong_utc_hour = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)
        assert tk.slot_due(0, wrong_utc_hour, state) is False

    async def test_sweep_utc_run_does_not_fire_at_wrong_hour(self):
        store = _Store('s-tz', ['taobao'])
        opened = []

        async def open_tab(url):
            opened.append(url)
            raise AssertionError('must not open tab outside local slot')

        async def open_tab_for(s, platform):
            return open_tab

        # 10:00:30 UTC is 18:00:30 in Asia/Shanghai -> skipped.
        wrong_utc = datetime(2026, 11, 23, 10, 0, 30, tzinfo=UTC)
        results = await tk.sweep_due_stores(
            [store], open_tab_for, now=wrong_utc, timezone='Asia/Shanghai'
        )
        assert results == []
        assert opened == []

        # 02:00:30 UTC is 10:00:30 in Asia/Shanghai -> fires and marks 10:00 local.
        async def open_tab_none(s, platform):
            return None

        right_utc = datetime(2026, 11, 23, 2, 0, 30, tzinfo=UTC)
        results = await tk.sweep_due_stores(
            [store], open_tab_none, now=right_utc, timezone='Asia/Shanghai'
        )
        assert len(results) == 1
        assert results[0].last_slot_day == '2026-11-23'
        assert results[0].last_slot_hhmm == '10:00'

    async def test_sweep_without_explicit_now_uses_server_timezone(
        self, monkeypatch
    ):
        monkeypatch.setattr(
            tk, 'get_server_timezone', lambda: 'Asia/Shanghai', raising=False
        )
        seen_tz = []
        fixed_utc = datetime(2026, 11, 23, 2, 0, 30, tzinfo=UTC)

        class _FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                seen_tz.append(tz)
                if tz is None:
                    return fixed_utc.replace(tzinfo=None)
                return fixed_utc.astimezone(tz)

        monkeypatch.setattr(tk, 'datetime', _FakeDatetime)
        store = _Store('s-now', ['taobao'])

        async def open_tab_for(s, platform):
            return None

        results = await tk.sweep_due_stores([store], open_tab_for)
        assert seen_tz == [ZoneInfo('Asia/Shanghai')]
        assert len(results) == 1
        assert results[0].last_slot_day == '2026-11-23'
        assert results[0].last_slot_hhmm == '10:00'

    async def test_marked_at_most_once_per_local_day_across_dst_free_boundary(
        self,
    ):
        # Pacific/Honolulu (UTC-10, DST-free): slot index 8 is 14:00 local,
        # which equals 00:00 UTC of the NEXT UTC calendar day.
        honolulu = 'Pacific/Honolulu'
        store = _Store('s-hnl', ['taobao'])

        async def open_tab_for(s, platform):
            return None

        # Pre-seed 8 dummy stores so index 8 lands at 14:00 local.
        stores = [_Store(f's-{i:02d}', []) for i in range(8)] + [store]
        assert tk.store_slot_index(store, stores) == 8

        # Nov 23 14:00:30-10:00 == Nov 24 00:00:30 UTC
        day1_utc = datetime(2026, 11, 24, 0, 0, 30, tzinfo=UTC)
        first = await tk.sweep_due_stores(
            stores, open_tab_for, now=day1_utc, timezone=honolulu
        )
        assert len(first) == 1
        assert first[0].last_slot_day == '2026-11-23'
        assert first[0].last_slot_hhmm == '14:00'

        # Re-check 30s later (still Nov 23 14:01-10): must not fire twice.
        again = await tk.sweep_due_stores(
            stores,
            open_tab_for,
            now=day1_utc + timedelta(seconds=30),
            timezone=honolulu,
        )
        assert again == []

        # Asia/Shanghai (UTC+8, DST-free): 18:00 UTC Nov 23 is 02:00 Nov 24 local.
        marked_sh = tk.mark_ran(
            tk.CheckState('s-sh', 'taobao'),
            datetime(2026, 11, 23, 18, 0, 30, tzinfo=UTC),
            timezone='Asia/Shanghai',
        )
        assert marked_sh.last_slot_day == '2026-11-24'
        assert marked_sh.last_slot_hhmm == '02:00'
        # Already marked for local day 2026-11-24 -> 10:00 local on Nov 24 skips.
        nov24_10_sh = datetime(2026, 11, 24, 2, 0, 30, tzinfo=UTC)
        assert not tk.slot_due(
            0, nov24_10_sh, marked_sh, timezone='Asia/Shanghai'
        )
        # Next local day (Nov 25 10:00+08:00 == Nov 25 02:00 UTC) fires once.
        nov25_10_sh = datetime(2026, 11, 25, 2, 0, 30, tzinfo=UTC)
        assert tk.slot_due(0, nov25_10_sh, marked_sh, timezone='Asia/Shanghai')

    def test_invalid_tzlocal_name_falls_back_to_utc(self, monkeypatch):
        monkeypatch.setattr(tz_mod, 'get_localzone_name', lambda: 'Bad/Zone')
        assert tz_mod.get_server_timezone() == 'UTC'

    async def test_legacy_utc_state_does_not_double_fire_in_shanghai(self):
        # Legacy UTC sweep at 2026-11-23T16:00:30Z (2026-11-24T00:00:30+08:00)
        # saved last_slot_day='2026-11-23', last_slot_hhmm='16:00'.
        store = _Store('s-sh-legacy', ['taobao'])
        stores = [_Store(f's-{i:02d}', []) for i in range(12)] + [store]
        assert tk.store_slot_index(store, stores) == 12
        _write_legacy_state(
            's-sh-legacy',
            'taobao',
            '2026-11-23',
            '16:00',
            '2026-11-23T16:00:35+00:00',
        )

        async def open_tab_for(s, platform):
            return None

        sh = ZoneInfo('Asia/Shanghai')
        same_day = datetime(2026, 11, 24, 16, 0, 30, tzinfo=sh)
        assert (
            await tk.sweep_due_stores(
                stores, open_tab_for, now=same_day, timezone=sh
            )
            == []
        )
        next_day = datetime(2026, 11, 25, 16, 0, 30, tzinfo=sh)
        ran = await tk.sweep_due_stores(
            stores, open_tab_for, now=next_day, timezone=sh
        )
        assert len(ran) == 1 and ran[0].last_slot_day == '2026-11-25'
        assert ran[0].last_slot_hhmm == '16:00'

    async def test_legacy_utc_state_does_not_skip_day_in_pago_pago(self):
        # Legacy UTC sweep at 2026-11-24T10:00:30Z (2026-11-23T23:00:30-11:00)
        # saved last_slot_day='2026-11-24', last_slot_hhmm='10:00'.
        store = _Store('s-ppg-legacy', ['taobao'])
        _write_legacy_state('s-ppg-legacy', 'taobao', '2026-11-24', '10:00')

        async def open_tab_for(s, platform):
            return None

        pago = ZoneInfo('Pacific/Pago_Pago')
        next_local = datetime(2026, 11, 24, 10, 0, 30, tzinfo=pago)
        ran = await tk.sweep_due_stores(
            [store], open_tab_for, now=next_local, timezone=pago
        )
        assert len(ran) == 1 and ran[0].last_slot_day == '2026-11-24'
        assert ran[0].last_slot_hhmm == '10:00'
        assert ran[0].last_slot_at == '2026-11-24T10:00:30-11:00'
        again = next_local + timedelta(seconds=30)
        assert (
            await tk.sweep_due_stores(
                [store], open_tab_for, now=again, timezone=pago
            )
            == []
        )

    async def test_keepalive_tick_uses_default_schedule_timezone_and_logs(
        self, monkeypatch, caplog
    ):
        from sqlalchemy.ext.asyncio import (  # noqa: PLC0415
            AsyncSession,
            async_sessionmaker,
            create_async_engine,
        )

        from app.models.app_settings import AppSettings  # noqa: PLC0415
        from app.models.base import Base  # noqa: PLC0415

        engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
        async with maker() as db:
            db.add(
                AppSettings(
                    key='default_schedule_timezone', value='Asia/Shanghai'
                )
            )
            await db.commit()

        monkeypatch.setattr('app.database.async_session', maker)
        seen_tz = []

        async def _fake_sweep(stores, open_tab_for, *, timezone=None, **_kw):
            seen_tz.append(timezone)
            return []

        monkeypatch.setattr(tk, 'sweep_due_stores', _fake_sweep)
        monkeypatch.setattr(tk, '_LAST_LOGGED_TZ', None, raising=False)

        with caplog.at_level('INFO'):
            await tk.keepalive_tick()

        await engine.dispose()
        assert seen_tz == ['Asia/Shanghai']
        assert any('Asia/Shanghai' in rec.message for rec in caplog.records)

    def test_register_taobao_keepalive_logs_timezone(self, caplog):
        class _Scheduler:
            def add_job(self, *_a, **_kw):
                pass

        with caplog.at_level('INFO'):
            tk.register_taobao_keepalive(_Scheduler())
        assert any(
            'timezone=' in rec.message and 'UTC' in rec.message
            for rec in caplog.records
        )


def _write_legacy_state(
    store_id: str,
    platform: str,
    last_slot_day: str,
    last_slot_hhmm: str,
    last_check_at: str | None = None,
) -> None:
    path = tk.state_path(store_id, platform)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({
            'last_check_at': last_check_at,
            'last_login_at': last_check_at,
            'last_check_error': None,
            'last_slot_day': last_slot_day,
            'last_slot_hhmm': last_slot_hhmm,
        }),
        encoding='utf-8',
    )
