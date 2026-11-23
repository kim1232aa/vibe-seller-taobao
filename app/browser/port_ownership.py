"""Read-only ownership checks for a managed browser's direct local CDP port."""

import asyncio
from collections.abc import Sequence
import os
from pathlib import Path
import sys
from typing import Literal

import psutil

PortOwner = Literal['mine', 'other', 'unknown']
_PORT_SWITCH = '--remote-debugging-port'
_PROFILE_SWITCH = '--user-data-dir'
_ERRORS = (psutil.Error, OSError, ValueError)


def _switch(argv: Sequence[str], flag: str) -> str | None:
    values = []
    for idx, arg in enumerate(argv[1:], 1):
        if arg == '--':
            break
        name, sep, value = arg.partition('=')
        if name != flag:
            continue
        if not sep:
            value = argv[idx + 1] if idx + 1 < len(argv) else ''
            if value.startswith('--'):
                value = ''
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        values.append(value)
    return values[0] if len(values) == 1 and values[0] else None


def _normalized_dir(path: str | Path | None, platform: str) -> str | None:
    # Chrome is launched with an absolute profile path. Resolving a relative
    # process argument against *our* working directory would guess ownership.
    if not path or not Path(path).is_absolute():
        return None
    try:
        real = Path(path).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if real == real.parent:
        return None
    name = os.fspath(real)
    return name.casefold() if platform == 'win32' else name


def _process_profile(
    proc: psutil.Process, port: int, platform: str
) -> str | None:
    argv = proc.cmdline()
    debug_port = _switch(argv, _PORT_SWITCH)
    if (
        not debug_port
        or len(debug_port) > 5
        or not debug_port.isascii()
        or not debug_port.isdecimal()
        or int(debug_port) != port
    ):
        return None
    return _normalized_dir(_switch(argv, _PROFILE_SWITCH), platform)


def _local_listener(conn, port: int) -> bool:
    # The app's direct CDP connections target IPv4 loopback. A wildcard bind
    # may also accept them; count a dual stack wildcard conservatively.
    return (
        conn.status == psutil.CONN_LISTEN
        and conn.laddr
        and conn.laddr.port == port
        and conn.laddr.ip
        in {'127.0.0.1', '0.0.0.0', '::', '::1', '::ffff:127.0.0.1'}
    )


def _scoped_listener_paths(port: int, platform: str) -> set[str]:
    profiles = set()
    for proc in psutil.process_iter():
        try:
            profile = _process_profile(proc, port, platform)
            if profile is None:
                continue
            connections = getattr(proc, 'net_connections', None)
            if connections is None:
                # psutil 5.9 exposed this with a different name.
                connections = proc.connections
            if any(_local_listener(c, port) for c in connections(kind='tcp')):
                profiles.add(profile)
        except _ERRORS:
            continue
    return profiles


def _port_ownership(port: int, profile_dir: Path, platform: str) -> PortOwner:
    expected = _normalized_dir(profile_dir, platform)
    if expected is None:
        return 'unknown'
    try:
        listeners = psutil.net_connections(kind='tcp')
    except psutil.AccessDenied:
        # macOS denies the system-wide socket table to non-root callers.
        # Query candidate processes' sockets instead; arguments alone are
        # not proof that a process actually owns a listening port.
        try:
            profiles = _scoped_listener_paths(port, platform)
        except _ERRORS:
            return 'unknown'
        if len(profiles) != 1:
            return 'unknown'
        return 'mine' if expected in profiles else 'other'
    except _ERRORS:
        return 'unknown'
    pids = {conn.pid for conn in listeners if _local_listener(conn, port)}
    if len(pids) != 1 or None in pids:
        return 'unknown'
    pid = next(iter(pids))
    try:
        owner = _process_profile(psutil.Process(pid), port, platform)
    except _ERRORS:
        return 'unknown'
    if owner is None:
        return 'unknown'
    return 'mine' if owner == expected else 'other'


async def port_ownership(
    port: int,
    profile_dir: Path,
    *,
    platform: str | None = None,
) -> PortOwner:
    """Require both a local listener and exact process switches to return mine."""
    if type(port) is not int or not 1 <= port <= 65535:
        return 'unknown'
    return await asyncio.to_thread(
        _port_ownership,
        port,
        profile_dir,
        platform or sys.platform,
    )


def _profile_process_ids(profile_dir: Path, platform: str) -> tuple[int, ...]:
    expected = _normalized_dir(profile_dir, platform)
    if expected is None:
        return ()
    matches = []
    try:
        for proc in psutil.process_iter():
            try:
                profile = _normalized_dir(
                    _switch(proc.cmdline(), _PROFILE_SWITCH), platform
                )
                if profile == expected:
                    matches.append(proc.pid)
            except _ERRORS:
                continue
    except _ERRORS:
        return ()
    return tuple(sorted(matches))


async def profile_process_ids(
    profile_dir: Path,
    *,
    platform: str | None = None,
) -> tuple[int, ...]:
    """Snapshot processes explicitly launched with this exact profile path."""
    return await asyncio.to_thread(
        _profile_process_ids,
        profile_dir,
        platform or sys.platform,
    )
