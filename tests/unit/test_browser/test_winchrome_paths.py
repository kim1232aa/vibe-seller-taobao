"""WSL Chrome discovery and launch paths depend on the Windows account."""

import json
from pathlib import PureWindowsPath
import subprocess
from unittest.mock import Mock

import pytest

from app.browser import winchrome

pytestmark = pytest.mark.unit


def test_wsl_discovers_chrome_and_profile_root_on_the_host(monkeypatch):
    powershell = '/host-system/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
    chrome = r'E:\Installed Apps\Chrome\Application\chrome.exe'
    appdata = r'D:\Profiles\示例用户\AppData\Local'
    monkeypatch.setattr(winchrome.shutil, 'which', lambda _: powershell)
    run = Mock(return_value=subprocess.CompletedProcess(
        [], 0, stdout=json.dumps({'chrome': chrome, 'local_appdata': appdata}),
    ))
    monkeypatch.setattr(winchrome.subprocess, 'run', run)

    executable, root = winchrome.resolve_windows_chrome()

    assert executable == chrome
    assert root == PureWindowsPath(appdata) / 'vibe-seller-chrome'
    assert run.call_args.args[0][0] == powershell
    assert 'cwd' not in run.call_args.kwargs
    assert run.call_args.kwargs['check'] is True


def test_task_uses_a_quoted_profile_path(monkeypatch):
    run = Mock(return_value='created')
    monkeypatch.setattr(winchrome, '_powershell', run)
    winchrome._create_chrome_task(
        'VibeSeller-Chrome-fixture',
        r'E:\Program Files\Chrome\chrome.exe',
        9223,
        r"D:\Profiles\O'Neil Example\chrome-store",
    )
    script = run.call_args.args[0]
    assert r'''"--user-data-dir=D:\Profiles\O''Neil Example\chrome-store"''' in script
