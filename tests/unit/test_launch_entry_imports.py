"""Modules started or imported on their own must not depend on import order."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    'module',
    [
        'app.mcp_server',
        'app.main',
        'app.cli',
        'app.desktop_launcher',
        'app.vision',
        'app.chatgpt_core',
    ],
)
def test_module_imports_in_a_fresh_interpreter(module, tmp_path):
    result = subprocess.run(
        [sys.executable, '-c', f'import {module}'],
        cwd=ROOT,
        env={**os.environ, 'VIBE_HOME': str(tmp_path), 'PYTHONUTF8': '1'},
        capture_output=True,
        encoding='utf-8',
        errors='replace',
        timeout=120,
    )

    assert result.returncode == 0, result.stderr[-2000:]
