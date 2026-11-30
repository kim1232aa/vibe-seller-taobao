"""Synthetic cookie and credential vault fixtures; no accounts or live CDP."""

import base64
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from app.browser import (
    chrome as chrome_mod,
    cookie_vault as vault,
    port_ownership as ownership,
)
from app.browser.taobao_auth import platform_of

pytestmark = pytest.mark.unit


@pytest.fixture
def cookie_vault(tmp_path, monkeypatch):
    monkeypatch.setenv('VIBE_COOKIE_VAULT_KEY', '33' * 32)
    return vault.CookieVault(tmp_path, platform='linux')


def cookie(name='unb', value='example-cookie', domain='.taobao.com', **fields):
    return {
        'name': name,
        'value': value,
        'domain': domain,
        'path': '/',
        'secure': True,
        'httpOnly': True,
        'expires': -1,
        **fields,
    }


@pytest.mark.parametrize('platform', ['linux', 'freebsd'])
@pytest.mark.parametrize('value', [None, 'not-a-key', '00' * 31])
async def test_no_plaintext_fallback_without_valid_key(
    monkeypatch, tmp_path, platform, value
):
    if value is None:
        monkeypatch.delenv('VIBE_COOKIE_VAULT_KEY', raising=False)
    else:
        monkeypatch.setenv('VIBE_COOKIE_VAULT_KEY', value)
    store = tmp_path / 'store-one'
    c = vault.CookieVault(tmp_path, platform=platform)
    p = vault.CredentialVault(tmp_path, platform=platform)
    with pytest.raises(
        vault.VaultUnavailableError, match='VIBE_COOKIE_VAULT_KEY'
    ):
        await c.save(store, platform_of('taobao'), [cookie()])
    with pytest.raises(
        vault.VaultUnavailableError, match='VIBE_COOKIE_VAULT_KEY'
    ):
        await p.set_password('store-one', 'example-password')
    assert not list(tmp_path.iterdir())


async def test_aes_gcm_round_trip_filters_platform_domains_and_uses_new_nonce(
    cookie_vault, tmp_path
):
    store = tmp_path / 'store-one'
    spec = platform_of('tmall')
    session = cookie()
    persistent = {**cookie(domain='shop.tmall.com'), 'expires': 2_000_000_000}
    jar = [session, persistent, cookie(domain='taobao.com.example.org')]
    assert await cookie_vault.save(store, spec, jar) == 2
    (path,) = store.iterdir()
    first = path.read_bytes()
    assert b'example-cookie' not in first
    assert await cookie_vault.load(store, spec) == [session, persistent]
    assert await cookie_vault.save(store, spec, jar) == 2
    assert path.read_bytes() != first


async def test_vault_rejects_plaintext_tampered_and_transplanted_records(
    cookie_vault, tmp_path
):
    spec = platform_of('taobao')
    store = tmp_path / 'store-one'
    await cookie_vault.save(store, spec, [cookie()])
    (path,) = store.iterdir()
    original = path.read_bytes()
    wrong_store = tmp_path / 'store-two'
    wrong_store.mkdir()
    (wrong_store / path.name).write_bytes(original)
    with pytest.raises(vault.VaultUnavailableError):
        await cookie_vault.load(wrong_store, spec)
    with pytest.raises(vault.VaultUnavailableError):
        await cookie_vault.load(store, platform_of('taobao', 'buyer'))
    for invalid in (
        original[:-1] + bytes([original[-1] ^ 1]),
        b'{"cookies":[{"name":"unb","value":"example-cookie"}]}',
    ):
        path.write_bytes(invalid)
        with pytest.raises(vault.VaultUnavailableError):
            await cookie_vault.load(store, spec)


async def test_empty_snapshot_keeps_existing_login(cookie_vault, tmp_path):
    store = tmp_path / 'store-one'
    spec = platform_of('taobao')
    saved = cookie(name='cookie2', value='example-session')
    assert await cookie_vault.save(store, spec, [saved]) == 1
    assert await cookie_vault.save(store, spec, []) == 0
    assert await cookie_vault.load(store, spec) == [saved]


async def test_cookie_profile_must_be_strictly_inside_root(
    cookie_vault, tmp_path
):
    spec = platform_of('taobao')
    for invalid in (tmp_path, tmp_path / '..' / 'unmanaged-profile'):
        with pytest.raises(vault.VaultUnavailableError, match='profile root'):
            await cookie_vault.save(invalid, spec, [cookie()])
        with pytest.raises(vault.VaultUnavailableError, match='profile root'):
            await cookie_vault.load(invalid, spec)
    assert not list(tmp_path.iterdir())


def symlink_or_skip(link, target, *, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError:
        pytest.skip('creating a symlink needs OS permissions')


async def test_cookie_vault_refuses_profile_and_file_symlink_escapes(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    target = outside / 'unmodified'
    target.write_bytes(b'unchanged')
    symlink_or_skip(root / 'linked', outside, directory=True)
    c = vault.CookieVault(root, platform='linux')
    spec = platform_of('taobao')
    with pytest.raises(vault.VaultUnavailableError, match='profile root'):
        await c.load(root / 'linked', spec)
    (root / 'store').mkdir()
    symlink_or_skip(root / 'store' / '.vibe-session-cookies-taobao.v1', target)
    with pytest.raises(vault.VaultUnavailableError):
        await c.save(root / 'store', spec, [cookie()])
    assert target.read_bytes() == b'unchanged'


async def test_multiple_platforms_in_same_profile_do_not_overwrite(
    cookie_vault, tmp_path
):
    store = tmp_path / 'store-one'
    taobao = platform_of('taobao')
    tmall = platform_of('tmall')
    ali1688 = platform_of('ali1688')
    tb_cookies = [cookie('unb', 'tb-unb-value', domain='.taobao.com')]
    tmall_cookies = [cookie('unb', 'tmall-unb-value', domain='.tmall.com')]
    ali_cookies = [cookie('_nk_', 'ali-nk-value', domain='.1688.com')]

    assert await cookie_vault.save(store, taobao, tb_cookies) == 1
    assert await cookie_vault.save(store, tmall, tmall_cookies) == 1
    assert await cookie_vault.save(store, ali1688, ali_cookies) == 1

    assert await cookie_vault.load(store, taobao) == tb_cookies
    assert await cookie_vault.load(store, tmall) == tmall_cookies
    assert await cookie_vault.load(store, ali1688) == ali_cookies

    # Empty snapshot for one platform must not overwrite its own or others' jars.
    assert await cookie_vault.save(store, tmall, []) == 0
    assert await cookie_vault.load(store, taobao) == tb_cookies
    assert await cookie_vault.load(store, tmall) == tmall_cookies


async def test_per_platform_symlink_escape_refused_even_with_valid_key(
    cookie_vault, tmp_path
):
    outside = tmp_path / 'outside.bin'
    outside.write_bytes(b'unchanged')
    store = tmp_path / 'store-sym'
    store.mkdir()
    symlink_or_skip(store / '.vibe-session-cookies-tmall.v1', outside)
    with pytest.raises(vault.VaultUnavailableError, match='redirected'):
        await cookie_vault.save(
            store, platform_of('tmall'), [cookie(domain='.tmall.com')]
        )
    assert outside.read_bytes() == b'unchanged'


async def test_chrome_snapshot_and_restore_multiple_platforms_keep_both(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(chrome_mod, 'PROFILES_DIR', tmp_path)
    monkeypatch.setattr(sys, 'platform', 'linux', raising=False)
    monkeypatch.setenv('VIBE_COOKIE_VAULT_KEY', 'ef' * 32)
    profile = tmp_path / 's-multi'
    profile.mkdir()

    stop_jar = [
        cookie('unb', 'tb-unb', domain='.taobao.com'),
        cookie('cookie2', 'tmall-c2', domain='.tmall.com'),
        cookie('_nk_', 'ali-nk', domain='.1688.com'),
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
        def __init__(self):
            self._live: list[dict] = []

        async def send(self, method, params):
            if method == 'Storage.getCookies':
                return {'cookies': list(self._live)}
            if method == 'Storage.setCookies':
                set_calls.append(params['cookies'])
                self._live.extend(params['cookies'])
                return {}
            return {}

    class _StopCtx:
        pages = [_Page()]

        async def new_cdp_session(self, page):
            return _StopSession()

    class _StartCtx:
        pages = [_Page()]

        def __init__(self):
            self._sess = _StartSession()

        async def new_cdp_session(self, page):
            return self._sess

    cfg = {
        'taobao_platforms': ['taobao', 'tmall', 'ali1688'],
        'store_slug': 's-multi',
    }
    await chrome_mod.snapshot_taobao_cookies(_StopCtx(), cfg)

    v = vault.CookieVault(tmp_path)
    assert {
        c['name'] for c in await v.load(profile, platform_of('taobao'))
    } == {
        'unb',
        'cookie2',
    }
    assert {c['name'] for c in await v.load(profile, platform_of('tmall'))} == {
        'unb',
        'cookie2',
    }
    assert {
        c['name'] for c in await v.load(profile, platform_of('ali1688'))
    } == {'unb', '_nk_'}

    await chrome_mod.restore_taobao_cookies(_StartCtx(), cfg)
    restored_names = {c['name'] for batch in set_calls for c in batch}
    assert restored_names == {'unb', 'cookie2', '_nk_'}


def _write_legacy_vault_file(
    store_dir: Path,
    store_name: str,
    spec,
    cookies: list[dict],
    key_hex: str = '33' * 32,
) -> Path:
    store_dir.mkdir(parents=True, exist_ok=True)
    legacy = store_dir / '.vibe-session-cookies.v1'
    nonce = os.urandom(12)
    aad = vault._MAGIC + vault._aad(
        'cookies', store_name, spec.id, spec.account_type
    )
    data = json.dumps(cookies, allow_nan=False).encode('utf-8')
    payload = AESGCM(bytes.fromhex(key_hex)).encrypt(nonce, data, aad)
    legacy.write_bytes(vault._MAGIC + nonce + payload)
    return legacy


async def test_legacy_cookie_file_restores_when_new_file_absent(
    cookie_vault, tmp_path, monkeypatch
):
    store = tmp_path / 'store-one'
    spec = platform_of('taobao')
    legacy_cookie = cookie('unb', 'legacy-unb', domain='.taobao.com')
    legacy_path = _write_legacy_vault_file(
        store, 'store-one', spec, [legacy_cookie]
    )

    assert await cookie_vault.load(store, spec) == [legacy_cookie]

    # Wrong platform, role, or store must still be rejected with current AAD.
    with pytest.raises(vault.VaultUnavailableError):
        await cookie_vault.load(store, platform_of('tmall'))
    with pytest.raises(vault.VaultUnavailableError):
        await cookie_vault.load(store, platform_of('taobao', 'buyer'))

    other_store = tmp_path / 'store-two'
    other_store.mkdir()
    (other_store / '.vibe-session-cookies.v1').write_bytes(
        legacy_path.read_bytes()
    )
    with pytest.raises(vault.VaultUnavailableError):
        await cookie_vault.load(other_store, spec)

    # Empty snapshot must not create a new file or clobber the legacy backup.
    before = legacy_path.read_bytes()
    assert await cookie_vault.save(store, spec, []) == 0
    assert legacy_path.read_bytes() == before
    assert not (store / '.vibe-session-cookies-taobao.v1').exists()

    # Verify chrome.restore_taobao_cookies actually restores from legacy file.
    monkeypatch.setattr(chrome_mod, 'PROFILES_DIR', tmp_path)
    monkeypatch.setattr(sys, 'platform', 'linux', raising=False)
    set_calls = []

    class _Page:
        pass

    class _Sess:
        async def send(self, method, params):
            if method == 'Storage.getCookies':
                return {'cookies': []}
            if method == 'Storage.setCookies':
                set_calls.append(params['cookies'])
                return {}
            return {}

    class _Ctx:
        pages = [_Page()]

        async def new_cdp_session(self, page):
            return _Sess()

    await chrome_mod.restore_taobao_cookies(
        _Ctx(), {'taobao_platforms': ['taobao'], 'store_slug': 'store-one'}
    )
    assert len(set_calls) == 1
    assert [c['name'] for c in set_calls[0]] == ['unb']
    assert set_calls[0][0]['value'] == 'legacy-unb'


async def test_new_cookie_file_takes_precedence_and_legacy_refuses_symlink(
    cookie_vault, tmp_path
):
    store = tmp_path / 'store-one'
    spec = platform_of('taobao')
    legacy_cookie = cookie('unb', 'legacy-unb', domain='.taobao.com')
    new_cookie = cookie('unb', 'new-unb', domain='.taobao.com')
    legacy_path = _write_legacy_vault_file(
        store, 'store-one', spec, [legacy_cookie]
    )

    # Symlinked legacy file must be refused when new file does not exist.
    outside = tmp_path / 'outside-legacy.bin'
    outside.write_bytes(legacy_path.read_bytes())
    legacy_path.unlink()
    symlink_or_skip(legacy_path, outside)
    with pytest.raises(vault.VaultUnavailableError, match='redirected'):
        await cookie_vault.load(store, spec)

    # Once a new per-platform snapshot exists, legacy is ignored completely
    # (even if legacy is symlinked/tampered) and never overwrites new data.
    assert await cookie_vault.save(store, spec, [new_cookie]) == 1
    assert await cookie_vault.load(store, spec) == [new_cookie]


async def test_credential_vault_encrypted_crud_and_account_isolation(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(
        'VIBE_COOKIE_VAULT_KEY', base64.b64encode(b'A' * 32).decode('ascii')
    )
    first = vault.CredentialVault(tmp_path, platform='linux')
    second = vault.CredentialVault(tmp_path, platform='linux')
    assert not await first.has_password('store-one')
    assert await first.get_password('store-one') is None
    assert not await first.delete_password('store-one')
    await first.set_password('store-one', 'example-password  甲')
    assert await second.has_password('store-one')
    assert await second.get_password('store-one') == 'example-password  甲'
    (entry,) = tmp_path.iterdir()
    assert b'example-password' not in entry.read_bytes()
    await second.set_password('store-two', 'example-other')
    await second.set_password('store-one', 'new-example-password')
    assert await first.get_password('store-one') == 'new-example-password'
    assert await first.delete_password('store-one')
    assert not await first.has_password('store-one')
    assert await first.get_password('store-two') == 'example-other'


def test_conflicting_cookie_identity_never_requires_domain_widening():
    assert platform_of('ali1688').cookie_domains == ('1688.com', 'taobao.com')


async def test_gap_fill_uses_name_domain_and_preserves_session_cookie_fields():
    current = cookie('unb', 'new-value', domain='.TAOBAO.COM')
    session = {
        **cookie('unb', domain='.tmall.com'),
        'size': 33,
        'session': True,
    }
    other_session = {**cookie('cookie2'), 'expires': 0, 'sameSite': 'Lax'}
    persistent = {**cookie('sgcookie', domain='qn.taobao.com'), 'expires': 2e9}
    bad = cookie('unb', domain='example.org')
    observed = []

    async def send(method, params):
        observed.append((method, params))
        if method == 'Storage.getCookies':
            return {'cookies': [current]}
        return {}

    count = await vault.restore_session_cookies(
        send,
        [cookie(), session, other_session, persistent, bad],
        platform_of('taobao'),
    )
    assert count == 3
    assert observed == [
        ('Storage.getCookies', {}),
        (
            'Storage.setCookies',
            {
                'cookies': [
                    {
                        k: session[k]
                        for k in (
                            'name',
                            'value',
                            'domain',
                            'path',
                            'secure',
                            'httpOnly',
                        )
                    },
                    {k: v for k, v in other_session.items() if k != 'expires'},
                    persistent,
                ]
            },
        ),
    ]


@pytest.mark.parametrize('response', [None, {}, {'cookies': [{'name': 'unb'}]}])
async def test_gap_fill_aborts_if_current_inventory_cannot_be_read(response):
    async def send(method, params):
        assert method == 'Storage.getCookies'
        if response is None:
            raise OSError('example transport disconnection')
        return response

    with pytest.raises(
        vault.VaultUnavailableError, match='read browser cookies'
    ):
        await vault.restore_session_cookies(
            send, [cookie()], platform_of('taobao')
        )


async def test_restore_noop_when_live_cookie_present():
    async def send(method, params):
        assert method == 'Storage.getCookies'
        return {'cookies': [cookie(value='live-value')]}

    assert (
        await vault.restore_session_cookies(
            send, [cookie()], platform_of('taobao')
        )
        == 0
    )


@pytest.fixture
def fake_dpapi(monkeypatch):
    seen = []
    buf = {}

    def call(protect):
        def transform(source, _, entropy, reserved, prompt, flags, dest):
            assert flags == 1 and not any((entropy, reserved, prompt))
            incoming = ctypes.string_at(source._obj.pbData, source._obj.cbData)
            if protect:
                result = b'dpapi-example:' + incoming[::-1]
            elif incoming.startswith(b'dpapi-example:'):
                result = incoming.removeprefix(b'dpapi-example:')[::-1]
            else:
                return False
            alloc = ctypes.create_string_buffer(result)
            address = ctypes.addressof(alloc)
            buf[address] = alloc
            dest._obj.pbData = address
            dest._obj.cbData = len(result)
            seen.append(protect)
            return True

        return transform

    def free(address):
        del buf[address]

    libs = {
        'crypt32.dll': SimpleNamespace(
            CryptProtectData=call(True),
            CryptUnprotectData=call(False),
        ),
        'kernel32.dll': SimpleNamespace(LocalFree=free),
    }

    def dll(name, *, use_last_error):
        assert use_last_error
        return libs[name]

    monkeypatch.setattr(vault.ctypes, 'WinDLL', dll, raising=False)
    return SimpleNamespace(seen=seen, allocated=buf)


async def test_windows_uses_dpapi_and_reuses_the_protected_key(
    fake_dpapi, tmp_path, monkeypatch
):
    monkeypatch.setenv('VIBE_COOKIE_VAULT_KEY', '33' * 32)
    c = vault.CredentialVault(tmp_path, platform='win32')
    await c.set_password('store-one', 'example-password')
    assert await c.get_password('store-one') == 'example-password'
    assert fake_dpapi.seen == [True, False]
    assert not fake_dpapi.allocated
    key = tmp_path / '.vibe-cookie-vault.key'
    key.write_bytes(b'example-unreadable-dpapi')
    with pytest.raises(vault.VaultUnavailableError):
        await c.set_password('store-two', 'other-example-password')
    assert key.read_bytes() == b'example-unreadable-dpapi'


@pytest.fixture
def fake_keychain(monkeypatch):
    keys = {}
    calls = []
    owner = threading.get_ident()

    def run(args, *, input=None, capture_output, timeout, check):
        assert threading.get_ident() != owner
        assert capture_output and timeout > 0 and not check
        assert args[0] == '/usr/bin/security'
        calls.append(tuple(args))
        if args[1] == 'find-generic-password':
            service = args[args.index('-s') + 1]
            code = 0 if service in keys else 44
            return subprocess.CompletedProcess(
                args, code, keys.get(service, b'')
            )
        assert args == ['/usr/bin/security', '-i']
        words = input.decode('ascii').split()
        assert words[0] == 'add-generic-password' and '-U' not in words
        service = words[words.index('-s') + 1]
        assert service not in keys
        keys[service] = words[words.index('-w') + 1].encode('ascii') + b'\n'
        return subprocess.CompletedProcess(args, 0, b'')

    monkeypatch.setattr(vault.subprocess, 'run', run)
    return SimpleNamespace(keys=keys, calls=calls)


async def test_mac_keychain_uses_stdin_to_create_key_and_finds_same_key(
    fake_keychain, tmp_path
):
    root = tmp_path / 'profiles'
    credentials = vault.CredentialVault(root, platform='darwin')
    c = vault.CookieVault(root, platform='darwin')
    await credentials.set_password('store-one', 'example-password')
    await c.save(root / 'store-one', platform_of('taobao'), [cookie()])
    assert await credentials.get_password('store-one') == 'example-password'
    assert [call[1] for call in fake_keychain.calls].count('-i') == 1
    assert len(fake_keychain.keys) == 1
    assert not (root / '.vibe-cookie-vault.key').exists()


async def test_mac_backend_permission_failure_never_creates_or_logs_key(
    monkeypatch, tmp_path
):
    def run(args, **kwargs):
        assert args[1] == 'find-generic-password'
        return subprocess.CompletedProcess(args, 1, b'example-private-detail')

    monkeypatch.setattr(vault.subprocess, 'run', run)
    c = vault.CredentialVault(tmp_path, platform='darwin')
    with pytest.raises(vault.VaultUnavailableError, match='Keychain') as error:
        await c.set_password('store-one', 'example-password')
    assert 'example-private-detail' not in str(error.value)
    assert not list(tmp_path.iterdir())


@pytest.fixture
def process_table(monkeypatch):
    table = {}
    listeners = []

    class FakeProcess:
        def __init__(self, pid, argv):
            self.pid = pid
            self.argv = argv
            self.connections = []

        def cmdline(self):
            if isinstance(self.argv, Exception):
                raise self.argv
            return self.argv

        def net_connections(self, *, kind):
            assert kind == 'tcp'
            return self.connections

    def process(pid):
        if pid not in table:
            raise ownership.psutil.NoSuchProcess(pid)
        return table[pid]

    def add(pid, argv, *, binds=None):
        proc = table[pid] = FakeProcess(pid, argv)
        if binds is not None:
            conn = SimpleNamespace(
                status='LISTEN',
                pid=pid,
                laddr=SimpleNamespace(ip='127.0.0.1', port=binds),
            )
            listeners.append(conn)
            proc.connections.append(conn)
        return proc

    monkeypatch.setattr(ownership.psutil, 'Process', process)
    monkeypatch.setattr(
        ownership.psutil, 'process_iter', lambda: iter(table.values())
    )
    monkeypatch.setattr(
        ownership.psutil, 'net_connections', lambda *, kind: listeners
    )
    return add


@pytest.mark.parametrize(
    ('platform', 'expected'),
    [('win32', 'mine'), ('darwin', 'other'), ('linux', 'other')],
)
async def test_only_windows_case_folds_the_profile(
    platform, expected, process_table, tmp_path
):
    process_table(
        10,
        [
            'browser',
            '--remote-debugging-port=8891',
            f'--user-data-dir={tmp_path / "Default Store" / ".." / "PROFILE"}',
        ],
        binds=8891,
    )
    assert (
        await ownership.port_ownership(
            8891, tmp_path / 'Profile', platform=platform
        )
        == expected
    )


async def test_port_owner_is_actual_listener_not_any_process_claiming_the_port(
    process_table, tmp_path
):
    profile = tmp_path / 'profile'
    process_table(
        10,
        [
            'browser',
            '--remote-debugging-port=8891',
            f'--user-data-dir={profile}',
        ],
    )
    process_table(
        11,
        [
            'browser',
            '--remote-debugging-port=8891',
            f'--user-data-dir={profile}-other',
        ],
        binds=8891,
    )
    assert await ownership.port_ownership(8891, profile) == 'other'
    assert await ownership.port_ownership(8892, profile) == 'unknown'
    assert await ownership.profile_process_ids(profile) == (10,)
    assert await ownership.profile_process_ids(Path(profile.anchor)) == ()


@pytest.mark.parametrize(
    'arguments',
    [
        ['--remote-debugging-port=18891'],
        ['--remote-debugging-port=8891', '--remote-debugging-port=8892'],
        ['--other=--remote-debugging-port=8891'],
        ['--', '--remote-debugging-port=8891'],
    ],
)
async def test_port_flag_requires_an_exact_unambiguous_switch(
    process_table, tmp_path, arguments
):
    process_table(
        10, ['browser', f'--user-data-dir={tmp_path}', *arguments], binds=8891
    )
    assert await ownership.port_ownership(8891, tmp_path) == 'unknown'


async def test_access_denied_and_uninspectable_listener_are_unknown(
    process_table, tmp_path
):
    process_table(10, ownership.psutil.AccessDenied(pid=10), binds=8891)
    assert await ownership.port_ownership(8891, tmp_path) == 'unknown'


async def test_macos_can_verify_own_process_socket_without_system_wide_socket_table(
    process_table, tmp_path, monkeypatch
):
    def no_global(*, kind):
        raise ownership.psutil.AccessDenied()

    monkeypatch.setattr(ownership.psutil, 'net_connections', no_global)
    argv = [
        'Google Chrome',
        '--remote-debugging-port=8891',
        f'--user-data-dir={tmp_path}',
    ]
    process_table(10, argv)
    assert (
        await ownership.port_ownership(8891, tmp_path, platform='darwin')
        == 'unknown'
    )
    process_table(11, argv, binds=8891)
    assert (
        await ownership.port_ownership(8891, tmp_path, platform='darwin')
        == 'mine'
    )


def test_partitioned_string_key_is_kept_and_normalized():
    """A bare origin ``partitionKey`` must not drop the cookie.

    Chrome reports a cookie partitioned by a top-level site as the origin
    string, and Taobao's ``_m_h5_tk`` mtop token ships that way. Treating
    it as unparseable silently removed the signing token the HTTP writeback
    channel needs, which surfaced only as ``session_unavailable``.
    """
    from app.browser import cookie_vault, taobao_auth

    spec = taobao_auth.platform_of('taobao', 'seller')
    asserted = [
        {
            'name': '_m_h5_tk',
            'domain': '.taobao.com',
            'path': '/',
            'value': 'tok',
            'expires': -1,
            'partitionKey': 'https://taobao.com',
            '_crHasCrossSiteAncestor': False,
        },
        {
            'name': 'opaque_one',
            'domain': '.taobao.com',
            'path': '/',
            'value': 'skip',
            'partitionKey': 'https://example.com',
            'partitionKeyOpaque': True,
        },
    ]
    kept = cookie_vault._filtered(asserted, spec)
    names = {c['name'] for c in kept}
    assert '_m_h5_tk' in names
    assert 'opaque_one' not in names
    token = next(c for c in kept if c['name'] == '_m_h5_tk')
    assert token['partitionKey'] == {
        'topLevelSite': 'https://taobao.com',
        'hasCrossSiteAncestor': False,
    }
