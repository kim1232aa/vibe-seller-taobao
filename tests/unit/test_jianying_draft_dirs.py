"""Draft folder discovery and macOS draft_info.json compatibility."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.video import jianying_draft

pytestmark = pytest.mark.unit

MAC_SUFFIX = (
    'Movies',
    'JianyingPro',
    'User Data',
    'Projects',
    'com.lveditor.draft',
)


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    monkeypatch.delenv('JIANYING_DRAFT_DIRS', raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda _cls: home))
    return home


def test_finds_macos_default_jianying_draft_directory(isolated_home):
    target = isolated_home.joinpath(*MAC_SUFFIX)
    target.mkdir(parents=True)
    found = jianying_draft.get_installed_draft_dirs()
    assert ('JianYingPro', str(target)) in found


def test_finds_macos_capcut_directory(isolated_home):
    target = (
        isolated_home
        / 'Movies'
        / 'CapCut'
        / 'User Data'
        / 'Projects'
        / 'com.lveditor.draft'
    )
    target.mkdir(parents=True)
    found = jianying_draft.get_installed_draft_dirs()
    assert ('CapCut', str(target)) in found


def test_legacy_drafts_glob_still_works(isolated_home):
    legacy = isolated_home / 'Movies' / 'JianyingProDrafts'
    legacy.mkdir(parents=True)
    found = jianying_draft.get_installed_draft_dirs()
    assert ('JianYingPro', str(legacy)) in found


def test_no_directories_means_empty_result_not_fabricated(isolated_home):
    assert jianying_draft.get_installed_draft_dirs() == []


def test_mirror_draft_info_copies_content_for_macos_editor(tmp_path):
    draft = tmp_path / 'draft'
    draft.mkdir()
    payload = {'tracks': [], 'duration': 1000}
    (draft / 'draft_content.json').write_text(
        json.dumps(payload), encoding='utf-8'
    )
    jianying_draft.ensure_mac_draft_info(draft)
    info = draft / 'draft_info.json'
    assert json.loads(info.read_text(encoding='utf-8')) == payload
    original = (draft / 'draft_content.json').read_text(encoding='utf-8')
    jianying_draft.ensure_mac_draft_info(draft)
    assert (draft / 'draft_content.json').read_text(
        encoding='utf-8'
    ) == original


def test_mirror_draft_info_does_not_overwrite_an_existing_file(tmp_path):
    draft = tmp_path / 'draft'
    draft.mkdir()
    (draft / 'draft_content.json').write_text('{"a": 1}', encoding='utf-8')
    (draft / 'draft_info.json').write_text('{"keep": true}', encoding='utf-8')
    jianying_draft.ensure_mac_draft_info(draft)
    assert json.loads(
        (draft / 'draft_info.json').read_text(encoding='utf-8')
    ) == {'keep': True}


def test_mirror_draft_info_is_a_noop_without_draft_content(tmp_path):
    draft = tmp_path / 'draft'
    draft.mkdir()
    jianying_draft.ensure_mac_draft_info(draft)
    assert not (draft / 'draft_info.json').exists()
