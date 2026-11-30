"""Read QwenWork task transcripts from its local runtime database."""

import json
from pathlib import Path
import sqlite3
import sys

import pytest

from scripts.qwen_session import (
    find_agents_db,
    read_session,
    redact_text,
)


def _make_db(path, *, session_id='session-1'):
    con = sqlite3.connect(path)
    try:
        con.execute(
            'create table sub_chats ('
            'id text primary key, name text, chat_id text, session_id text, '
            'created_at text, updated_at text)'
        )
        con.execute(
            'create table messages ('
            'id text primary key, chat_id text, sub_chat_id text, '
            'sequence integer, role text, parts text, created_at text)'
        )
        con.execute(
            'insert into sub_chats values (?,?,?,?,?,?)',
            ('sub-1', 'Probe', 'chat-1', session_id, '1', '2'),
        )
        rows = [
            ('m1', 0, 'user', [{'type': 'text', 'text': 'run it'}]),
            (
                'm2',
                1,
                'assistant',
                [
                    {
                        'type': 'tool-Bash',
                        'toolName': 'Bash',
                        'state': 'success',
                        'output': 'secret output',
                    },
                    {'type': 'text', 'text': 'token=abc123 done'},
                ],
            ),
            ('m3', 2, 'assistant', [{'type': 'text', 'text': 'final answer'}]),
        ]
        for message_id, sequence, role, parts in rows:
            con.execute(
                'insert into messages values (?,?,?,?,?,?,?)',
                (
                    message_id,
                    'chat-1',
                    'sub-1',
                    sequence,
                    role,
                    json.dumps(parts),
                    '1',
                ),
            )
        con.commit()
    finally:
        con.close()


def test_read_session_returns_messages_and_tools(tmp_path):
    db = tmp_path / 'agents.db'
    _make_db(db)

    session = read_session('session-1', db_path=db)

    assert session is not None
    assert session.sub_chat_id == 'sub-1'
    assert session.chat_id == 'chat-1'
    assert [m.role for m in session.messages] == [
        'user',
        'assistant',
        'assistant',
    ]
    assert session.messages[1].texts == ['token=abc123 done']
    assert session.messages[1].tools == [
        {'name': 'Bash', 'state': 'success'}
    ]
    assert session.latest_assistant_text == 'final answer'


def test_read_session_returns_none_for_unknown_id(tmp_path):
    db = tmp_path / 'agents.db'
    _make_db(db)

    assert read_session('missing', db_path=db) is None


def test_redact_text_hides_named_secrets():
    text = 'token=abc123 cookie: xyz merchantKey 42 sellerId=99 ok'

    redacted = redact_text(text)

    assert 'abc123' not in redacted
    assert 'xyz' not in redacted
    assert '42' not in redacted
    assert '99' not in redacted
    assert 'ok' in redacted


def test_find_agents_db_prefers_explicit_path(tmp_path):
    db = tmp_path / 'custom.db'
    db.write_bytes(b'')

    assert find_agents_db(db) == db


def test_find_agents_db_rejects_missing_explicit_path(tmp_path):
    with pytest.raises(FileNotFoundError):
        find_agents_db(tmp_path / 'missing.db')


def test_find_agents_db_discovers_windows_appdata(monkeypatch, tmp_path):
    appdata = tmp_path / 'Roaming'
    db = appdata / 'QwenWorkCN' / 'data' / 'agents.db'
    db.parent.mkdir(parents=True)
    db.write_bytes(b'')
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setenv('APPDATA', str(appdata))
    monkeypatch.delenv('QWENWORK_AGENTS_DB', raising=False)
    monkeypatch.setattr(
        Path, 'home', classmethod(lambda cls: tmp_path / 'home')
    )

    assert find_agents_db() == db
