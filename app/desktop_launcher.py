"""Launch the source checkout from the Windows desktop shortcuts."""

import argparse
import asyncio
from contextlib import suppress
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import webbrowser

import httpx
import psutil

from app.browser.machine_lock import MachineLock, MachineLockTimeout
from app.platform import IS_WINDOWS, find_pid_listening_on_port

_ROOT = Path(__file__).resolve().parents[1]
_SERVER_ARGS = ['-m', 'uvicorn', 'app.main:app']


class LauncherError(RuntimeError):
    pass


def _project_listener(root: Path, port: int) -> psutil.Process | None:
    pid = find_pid_listening_on_port(port)
    if pid is None:
        return None
    try:
        proc = psutil.Process(pid)
        if (
            proc.cmdline()[1:4] == _SERVER_ARGS
            and Path(proc.cwd()).samefile(root)
            and proc.is_running()
        ):
            return proc
    except psutil.NoSuchProcess:
        return None
    except (psutil.Error, OSError):
        pass
    raise LauncherError(f'Port {port} is in use by another application.')


def _healthy(port: int) -> bool:
    try:
        response = httpx.get(
            f'http://127.0.0.1:{port}/api/health',
            timeout=1.0,
            trust_env=False,
        )
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return False
    return (
        response.is_success
        and isinstance(data, dict)
        and data.get('status') == 'ok'
    )


def _ensure_frontend(root: Path) -> None:
    index = root / 'frontend' / 'dist' / 'index.html'
    if index.is_file():
        return
    pnpm = shutil.which('pnpm')
    if pnpm is None:
        raise LauncherError(
            'Frontend build is missing and pnpm is unavailable.'
        )
    for command in ('install', 'build'):
        subprocess.run(
            [pnpm, command], cwd=root / 'frontend', check=True, timeout=300
        )
    if not index.is_file():
        raise LauncherError('Frontend build did not produce index.html.')


def _clean_failed_launch(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    with suppress(psutil.NoSuchProcess):
        for child in reversed(
            psutil.Process(proc.pid).children(recursive=True)
        ):
            with suppress(psutil.NoSuchProcess):
                child.terminate()
    proc.terminate()
    proc.wait(timeout=5)


def start_server(
    root: Path, port: int, *, dev: bool = False
) -> subprocess.Popen | None:
    existing = _project_listener(root, port)
    if existing is not None:
        if (
            not _healthy(port)
            or not existing.is_running()
            or find_pid_listening_on_port(port) != existing.pid
        ):
            raise LauncherError(f'Vibe Seller on port {port} is not healthy.')
        return None

    _ensure_frontend(root)
    log_dir = root / 'logs'
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f'backend_stdout_{port}.log'
    env = {
        **os.environ,
        'PYTHONUTF8': '1',
        'BACKEND_PORT': str(port),
        'LOG_DIR': str(log_dir),
    }
    if dev:
        env.update(LOG_LEVEL='DEBUG', AGENT_DEBUG='1')
    flags = subprocess.DETACHED_PROCESS if IS_WINDOWS else 0
    with log_path.open('ab') as log:
        proc = subprocess.Popen(
            [
                sys.executable,
                *_SERVER_ARGS,
                '--host',
                '0.0.0.0',
                '--port',
                str(port),
            ],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            start_new_session=not IS_WINDOWS,
        )
    try:
        deadline = time.monotonic() + 40
        while proc.poll() is None and time.monotonic() < deadline:
            if _healthy(port):
                owner = _project_listener(root, port)
                if owner is not None and (
                    owner.pid == proc.pid
                    or any(p.pid == proc.pid for p in owner.parents())
                ):
                    return proc
                raise LauncherError(
                    f'Another process took port {port} during startup.'
                )
            time.sleep(0.25)
        raise LauncherError(
            f'Server failed to become healthy on port {port}. See {log_path}'
        )
    except BaseException:
        _clean_failed_launch(proc)
        raise


def stop_server(root: Path, port: int) -> bool:
    proc = _project_listener(root, port)
    if proc is None:
        return False
    with suppress(psutil.NoSuchProcess):
        proc.terminate()
        proc.wait(timeout=10)
    return True


def _run_locked(args: argparse.Namespace) -> subprocess.Popen | None:
    _project_listener(_ROOT, args.port)
    log_dir = _ROOT / 'logs'
    log_dir.mkdir(exist_ok=True)
    lock = MachineLock(f'desktop-{args.port}', log_dir)
    asyncio.run(lock.acquire(timeout=12))
    try:
        if args.action == 'start':
            return start_server(_ROOT, args.port, dev=args.dev)
        if stop_server(_ROOT, args.port):
            sys.stdout.write(f'Vibe Seller stopped on port {args.port}.\n')
        else:
            sys.stdout.write(f'Nothing is listening on port {args.port}.\n')
        return None
    finally:
        lock.release()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('start', 'stop'))
    parser.add_argument('port', type=int)
    parser.add_argument('--dev', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('port must be 1..65535')
    try:
        proc = _run_locked(args)
    except (
        LauncherError,
        MachineLockTimeout,
        OSError,
        subprocess.SubprocessError,
        psutil.Error,
    ) as exc:
        sys.stderr.write(f'{exc}\n')
        return 1
    if args.action == 'start':
        url = f'http://127.0.0.1:{args.port}/'
        status = 'started' if proc is not None else 'already running'
        sys.stdout.write(f'Vibe Seller {status} at {url}\n')
        webbrowser.open(url)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
