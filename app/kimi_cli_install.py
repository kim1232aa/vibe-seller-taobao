"""Project-local Kimi Code CLI install paths and version probe."""

from pathlib import Path
import subprocess

from app.platform import IS_WINDOWS
from app.system_proxy import checked_download_env, npm_target

PACKAGE = ('@moonshot-ai', 'kimi-code')


def download_env() -> dict[str, str]:
    """Return the download environment for npm's configured registry."""
    return checked_download_env((npm_target(),))


def binary_candidates(home: Path, *, windows: bool) -> tuple[Path, ...]:
    """Return the managed binary paths in resolution order."""
    modules = home / 'node_modules'
    if windows:
        return (
            modules.joinpath(*PACKAGE, 'bin', 'kimi.exe'),
            modules / '.bin' / 'kimi.cmd',
        )
    return (modules / '.bin' / 'kimi',)


def binary(home: Path, *, windows: bool = IS_WINDOWS) -> Path:
    """Return the project-local executable, or its expected shim path."""
    candidates = binary_candidates(home, windows=windows)
    return next((path for path in candidates if path.is_file()), candidates[-1])


def runs(cli: Path) -> bool:
    """Whether the installed CLI answers ``--version``."""
    try:
        done = subprocess.run(
            [str(cli), '--version'], capture_output=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def finish(home: Path) -> int:
    """Return 0 if the project-local CLI runs, otherwise 1."""
    return 0 if runs(binary(home)) else 1
