"""Write a per-launch MCP file with access restricted to the running user."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from app.platform import IS_WINDOWS


def _windows_user_only(path: Path) -> None:
    user = subprocess.check_output(
        ['whoami.exe', '/user', '/fo', 'csv', '/nh'], timeout=5
    )
    sid = re.search(rb'"(S-1-(?:[0-9]+-)+[0-9]+)"\s*$', user)
    if sid is None:
        raise OSError('Could not determine the Windows account for MCP setup')
    grant = f'*{sid[1].decode("ascii")}:(F)'
    subprocess.run(
        ['icacls.exe', str(path), '/inheritance:r', '/grant:r', grant],
        check=True,
        capture_output=True,
        timeout=5,
    )


def write_private_mcp_config(path: Path, config: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix='.mcp.tmp')
    os.close(fd)
    temporary = Path(name)
    try:
        if IS_WINDOWS:
            _windows_user_only(temporary)
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(config, stream)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
