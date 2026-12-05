"""Exercise the desktop launcher's real TCP listeners on disposable ports."""

import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest

from app import desktop_launcher
from app.platform import find_pid_listening_on_port

pytestmark = pytest.mark.unit
_REPO = Path(__file__).resolve().parents[2]
_FOREIGN_SERVER = (
    'from http.server import HTTPServer, SimpleHTTPRequestHandler\n'
    'from pathlib import Path\n'
    'import sys\n'
    'server = HTTPServer(("127.0.0.1", 0), SimpleHTTPRequestHandler)\n'
    'Path(sys.argv[1]).write_text(str(server.server_port))\n'
    'server.serve_forever()\n'
)


@pytest.fixture
def foreign_server(tmp_path):
    port_file = tmp_path / 'port.txt'
    with subprocess.Popen(
        [sys._base_executable, '-c', _FOREIGN_SERVER, str(port_file)],
        cwd=tmp_path,
    ) as server:
        try:
            deadline = time.monotonic() + 5
            while not port_file.exists() and server.poll() is None:
                assert time.monotonic() < deadline, 'test server did not bind'
                time.sleep(0.05)
            port = int(port_file.read_text())
            assert find_pid_listening_on_port(port) == server.pid
            yield server, port
        finally:
            if server.poll() is None:
                server.terminate()
            server.wait(timeout=5)


@pytest.mark.skipif(os.name != 'nt', reason='requires native cmd.exe')
@pytest.mark.parametrize('action', ['stop', 'start'])
def test_windows_shortcut_refuses_a_foreign_listener(foreign_server, action):
    server, port = foreign_server
    cmd = _REPO / 'scripts' / f'{action}-windows.cmd'
    result = subprocess.run(
        f'"{os.environ["COMSPEC"]}" /d /s /c ""{cmd}" {port}"',
        cwd=_REPO,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=12,
    )

    assert server.poll() is None, 'shortcut stopped an unrelated service'
    with socket.create_connection(('127.0.0.1', port), timeout=1):
        pass
    assert result.returncode != 0
    assert b'in use by another application' in result.stderr, result


def test_launcher_starts_once_and_stops_its_own_server(tmp_path):
    app_dir = tmp_path / 'app'
    app_dir.mkdir()
    (app_dir / '__init__.py').touch()
    (app_dir / 'main.py').write_text(
        'from fastapi import FastAPI\n'
        'app = FastAPI()\n'
        '@app.get("/api/health")\n'
        'def health(): return {"status": "ok"}\n',
        encoding='utf-8',
    )
    dist = tmp_path / 'frontend' / 'dist'
    dist.mkdir(parents=True)
    (dist / 'index.html').touch()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]

    process = desktop_launcher.start_server(tmp_path, port)
    assert process is not None
    try:
        pid = find_pid_listening_on_port(port)
        assert pid is not None
        assert desktop_launcher.start_server(tmp_path, port) is None
        assert find_pid_listening_on_port(port) == pid
        other_checkout = tmp_path / 'other'
        other_checkout.mkdir()
        with pytest.raises(
            desktop_launcher.LauncherError, match='another application'
        ):
            desktop_launcher.stop_server(other_checkout, port)
        assert find_pid_listening_on_port(port) == pid
        assert desktop_launcher.stop_server(tmp_path, port)
        assert find_pid_listening_on_port(port) is None
    finally:
        desktop_launcher._clean_failed_launch(process)
        process.wait(timeout=5)
