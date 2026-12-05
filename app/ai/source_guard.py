"""Keep task agents out of vibe-seller's own source code.

Observed in CI: a planning agent read ``/proc/<pid>/cmdline``, found the
server's source checkout, opened the e2e test that mirrored its task
("This is the exact test my plan must satisfy"), then spent seven minutes
reading gate modules to work out what they would accept -- and missed
its deadline. Its own reasoning noted the prompt tells it not to dig into
platform source; a prompt is advice, and this is the line in code.

The gates are enforced on what an agent delivers. Reading their source
does not help an agent do the task; it helps it fit a deliverable to a
checker, which is the failure every gate exists to catch. Nothing an
agent is told to use lives here: skills, knowledge and wrappers are
copies under the vibe-seller home, never paths into the package.

Protected: the ``app`` package, and when it runs from a source checkout,
that checkout's ``tests/`` (they describe the gates just as well). Also the
app's own data dir: observed, a planner spent its first six minutes in
``vibe_seller.db`` and the mailbox databases instead of planning — and the
frozen ad approvals live there too. The one exception is the task's own
mailboxes: ``vibe_seller_email_info`` hands it their database paths to
query, so those files (``app.email.access.readable_mailbox_files``) read
normally and every other mailbox's stays refused. Paths are compared as
written, not resolved, so a symlinked skill copy that happens to point
into the package still reads normally.

Windows spells one path several ways (either slash, any case, Git Bash's
``/c/...``), so all of them are matched there.
"""

import os
from pathlib import Path
import re

import app
from app.config import DATA_DIR, VIBE_SELLER_DIR

_APP_DIR = Path(app.__file__).resolve().parent
_CHECKOUT = _APP_DIR.parent
SOURCE_DIRS = (_APP_DIR,) + (
    (_CHECKOUT / 'tests',) if (_CHECKOUT / 'pyproject.toml').is_file() else ()
)
PROTECTED_DIRS = SOURCE_DIRS + (DATA_DIR,)

_HOME = Path.home().as_posix()
_WINDOWS = os.sep == '\\'
_PATH_FLAGS = re.IGNORECASE if _WINDOWS else 0

# Running from a source checkout, the checkout ROOT is protected too, not
# only its ``app``/``tests``: observed in CI, an agent read the checkout
# path from its environment, ran ``cd <checkout> && sed … app/ai/…`` with
# a RELATIVE path the package match never sees, and spent ten minutes in
# the gate modules. Its ``.venv`` stays usable (an agent may run the app's
# interpreter by absolute path), and if the vibe-seller home itself lives
# inside the checkout the root is left alone rather than blocking the
# task's own files.
_ROOT = (
    _CHECKOUT
    if (_CHECKOUT / 'pyproject.toml').is_file()
    and not str(VIBE_SELLER_DIR.resolve()).startswith(str(_CHECKOUT) + os.sep)
    else None
)
_VENV = _CHECKOUT / '.venv'


# Windows takes either separator, doubled too in a quoted shell string.
_SEP = r'[/\\]+' if _WINDOWS else '/'
_END = r"""(?=$|[\s'";|&)]|""" + _SEP + ')'


def _pattern(spelling: str) -> str:
    return _SEP.join(re.escape(part) for part in spelling.split('/'))


def _spellings(d: Path) -> tuple[str, ...]:
    s = d.as_posix()
    spellings = [s]
    if s.startswith(_HOME + '/'):
        spellings.append('~' + s[len(_HOME) :])
    if _WINDOWS and d.drive.endswith(':'):
        spellings.append(f'/{d.drive[0]}{s[2:]}')
    return tuple(spellings)


# A protected path in a shell command, ending at a path boundary — so
# ``…/app`` is caught but ``…/apple`` is not.
_PROTECTED_IN_CMD = re.compile(
    '(?:'
    + '|'.join(_pattern(s) for d in PROTECTED_DIRS for s in _spellings(d))
    + ')'
    + _END,
    _PATH_FLAGS,
)

_ROOT_IN_CMD = (
    re.compile(
        '(?:'
        + '|'.join(_pattern(s) for s in _spellings(_ROOT))
        + ')(?!'
        + _SEP
        + r'\.venv'
        + _END
        + ')'
        + _END,
        _PATH_FLAGS,
    )
    if _ROOT
    else None
)

_DATA_DENY = (
    "Blocked: `{path}` is vibe-seller's own data, not data for this task. "
    "Your mailboxes' databases are the db_path values "
    '`vibe_seller_email_info` gives (other mailboxes are not yours), '
    'store files and knowledge are in your working directory, and other '
    'tasks are not yours to read.'
)

_DENY = (
    "Blocked: `{path}` is vibe-seller's own source code, not data for this "
    'task. The checks your result must pass are enforced on what you '
    'deliver, and reading their code will not get you there -- do the '
    'task as the request and your loaded skills describe it. Task files, '
    'skills and knowledge are in your working directory.'
)


def _native(path: str) -> str:
    p = os.path.expanduser(path)
    if _WINDOWS:
        p = re.sub(r'^[/\\]([a-zA-Z])(?=[/\\]|$)', r'\1:', p)
    return os.path.normcase(os.path.normpath(p))


def _under(path: str, dirs: tuple[Path, ...]) -> bool:
    p = _native(path)
    bases = (os.path.normcase(str(d)) for d in dirs)
    return any(p == b or p.startswith(b + os.sep) for b in bases)


def is_data_deny(reason: str) -> bool:
    """Whether *reason* refused a path in the data dir (not source)."""
    return _DATA_DENY.split('{path}')[1] in reason


def _deny(path: str) -> str:
    data = _under(path, (DATA_DIR,))
    return (_DATA_DENY if data else _DENY).format(path=path)


def _without(cmd: str, readable: tuple[str, ...]) -> str:
    """*cmd* with each readable path (in either spelling) taken out.

    Not where it is followed by ``/..``: that climbs back out of it.
    """
    for path in readable:
        for spelling in _spellings(Path(path)):
            cmd = re.sub(
                _pattern(spelling) + '(?!' + _SEP + r'\.\.)',
                '<mailbox>',
                cmd,
                flags=_PATH_FLAGS,
            )
    return cmd


def source_access_deny(
    tool_name: str, tool_input, readable: tuple[str, ...] = ()
) -> str | None:
    """Deny reason when a tool call reaches into vibe-seller's source.

    *readable*: the task's own mailbox files, the one part of the data
    dir it may read (``app.email.access.readable_mailbox_files``).
    """
    if not isinstance(tool_input, dict):
        return None
    if tool_name == 'Bash':
        cmd = _without(str(tool_input.get('command', '')), readable)
        m = _PROTECTED_IN_CMD.search(cmd) or (
            _ROOT_IN_CMD.search(cmd) if _ROOT_IN_CMD else None
        )
        return _deny(m.group(0)) if m else None
    if tool_name in ('Read', 'Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
        path = tool_input.get('file_path') or tool_input.get('notebook_path')
    elif tool_name in ('Grep', 'Glob'):
        path = tool_input.get('path')
    else:
        return None
    if not path or not os.path.isabs(os.path.expanduser(str(path))):
        return None
    p = str(path)
    if _under(p, tuple(Path(r) for r in readable)):
        return None
    if _under(p, PROTECTED_DIRS) or (
        _ROOT and _under(p, (_ROOT,)) and not _under(p, (_VENV,))
    ):
        return _deny(p)
    return None
