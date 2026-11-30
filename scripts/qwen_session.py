"""Read QwenWork task transcripts from its local runtime database.

The desktop app stores task metadata and messages in ``agents.db``. This
module reads only ``sub_chats`` and ``messages`` in SQLite read-only mode;
it never opens the credential tables or the auth files beside the database.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

_REDACT_KEYS = (
    'access_token',
    'refresh_token',
    'sessionkey',
    'merchantkey',
    'sellerid',
    'authorization',
    'password',
    'secret',
    'cookie',
    'token',
)
_REDACT = re.compile(
    r'(?i)\b(' + '|'.join(_REDACT_KEYS) + r')\b\s*[:=]?\s*[^\s,;}]+'
)


@dataclass(frozen=True)
class SessionMessage:
    sequence: int
    role: str
    texts: list[str]
    tools: list[dict[str, str]]


@dataclass(frozen=True)
class QwenSession:
    session_id: str
    sub_chat_id: str
    chat_id: str
    name: str
    messages: list[SessionMessage]
    latest_assistant_text: str


def redact_text(text: str) -> str:
    """Mask values that follow a credential-shaped key name."""
    return _REDACT.sub(r'\1=<redacted>', text)


def _candidate_paths() -> list[Path]:
    home = Path.home()
    if sys.platform == 'win32':
        appdata = os.environ.get('APPDATA')
        roots = [Path(appdata) / 'QwenWorkCN'] if appdata else []
        roots.append(home / '.qwenworkcn')
    elif sys.platform == 'darwin':
        roots = [
            home / 'Library' / 'Application Support' / 'QwenWorkCN',
            home / '.qwenworkcn',
        ]
    else:
        config = os.environ.get('XDG_CONFIG_HOME')
        roots = [
            Path(config) if config else home / '.config' / 'QwenWorkCN',
            home / '.qwenworkcn',
        ]
    return [root / 'data' / 'agents.db' for root in roots]


def find_agents_db(explicit: str | Path | None = None) -> Path:
    """Resolve the QwenWork runtime database without inventing a path."""
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise FileNotFoundError(path)
        return path
    env = os.environ.get('QWENWORK_AGENTS_DB')
    if env:
        path = Path(env).expanduser()
        if path.is_file():
            return path
    candidates = _candidate_paths()
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        'QwenWork agents.db not found; checked: '
        + ', '.join(str(path) for path in candidates)
    )


def _connect(path: Path) -> sqlite3.Connection:
    uri = f'file:{path.resolve().as_posix()}?mode=ro'
    return sqlite3.connect(uri, uri=True)


def _parse_parts(raw: str | None) -> tuple[list[str], list[dict[str, str]]]:
    try:
        parts = json.loads(raw or '[]')
    except (TypeError, ValueError):
        return [], []
    texts: list[str] = []
    tools: list[dict[str, str]] = []
    for part in parts if isinstance(parts, list) else ():
        if not isinstance(part, dict):
            continue
        if part.get('type') == 'text' and isinstance(part.get('text'), str):
            texts.append(part['text'])
        name = part.get('toolName')
        if isinstance(name, str) and name:
            tool = {'name': name}
            if isinstance(part.get('state'), str):
                tool['state'] = part['state']
            tools.append(tool)
    return texts, tools


def read_session(
    session_id: str, *, db_path: str | Path | None = None
) -> QwenSession | None:
    """Return one task transcript, or ``None`` when the ID is unknown."""
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError('session_id must be a nonempty string')
    path = find_agents_db(db_path)
    con = _connect(path)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            'select id, name, chat_id, session_id from sub_chats '
            'where session_id = ?',
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        messages: list[SessionMessage] = []
        for item in con.execute(
            'select sequence, role, parts from messages '
            'where sub_chat_id = ? order by sequence',
            (row['id'],),
        ):
            texts, tools = _parse_parts(item['parts'])
            messages.append(
                SessionMessage(
                    sequence=int(item['sequence']),
                    role=str(item['role']),
                    texts=texts,
                    tools=tools,
                )
            )
    finally:
        con.close()

    latest = ''
    for message in reversed(messages):
        if message.role == 'assistant' and message.texts:
            latest = '\n'.join(message.texts)
            break
    return QwenSession(
        session_id=session_id,
        sub_chat_id=str(row['id']),
        chat_id=str(row['chat_id']),
        name=str(row['name'] or ''),
        messages=messages,
        latest_assistant_text=latest,
    )


def _json_payload(session: QwenSession) -> dict[str, object]:
    return {
        'session_id': session.session_id,
        'sub_chat_id': session.sub_chat_id,
        'chat_id': session.chat_id,
        'name': session.name,
        'messages': [
            {
                'sequence': message.sequence,
                'role': message.role,
                'texts': [redact_text(text) for text in message.texts],
                'tools': message.tools,
            }
            for message in session.messages
        ],
        'latest_assistant_text': redact_text(
            session.latest_assistant_text
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Read a QwenWork task transcript from its local database.'
    )
    parser.add_argument('session_id')
    parser.add_argument('--db', help='Path to agents.db')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    session = read_session(args.session_id, db_path=args.db)
    if session is None:
        print(f'Session not found: {args.session_id}')
        return 1
    if args.json:
        print(json.dumps(_json_payload(session), ensure_ascii=False, indent=2))
        return 0
    print(f'Session: {session.name} ({session.session_id})')
    print(f'Chat: {session.chat_id}  Sub-chat: {session.sub_chat_id}')
    print(f'Messages: {len(session.messages)}')
    for message in session.messages:
        tools = ', '.join(tool['name'] for tool in message.tools)
        suffix = f' tools=[{tools}]' if tools else ''
        print(f'  {message.sequence} {message.role}{suffix}')
    print('\nLatest assistant reply:')
    print(redact_text(session.latest_assistant_text))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
