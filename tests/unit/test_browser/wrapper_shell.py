"""Run a generated browser-use wrapper the way this OS runs it."""

from pathlib import Path
import re

from app.platform import IS_WINDOWS, find_posix_bash


def wrapper_argv(wrapper: Path, *args: str) -> list[str]:
    """POSIX executes the script itself; Windows hands it to Git Bash."""
    if not IS_WINDOWS:
        return [str(wrapper), *args]
    bash = find_posix_bash()
    assert bash, 'Git Bash is required to run the generated wrapper'
    return [bash, wrapper.as_posix(), *args]


def point_real_bu(script: str, stub: Path | str) -> str:
    """Repoint ``REAL_BU`` without reading the path as a regex template."""
    line = f'REAL_BU="{Path(stub).as_posix()}"'
    return re.sub(r'REAL_BU="[^"]*"', lambda _: line, script)
