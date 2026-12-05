"""Tests for the ported TTS and JianYing draft helpers."""

from __future__ import annotations

import json

import pytest

from app.video import jianying_draft as jd, tts

pytestmark = pytest.mark.unit


def test_clean_spoken_text_strips_markup_and_speaker():
    raw = '[Character A]: Hello<br>world<br>[人物B]：你好'
    cleaned = tts.clean_spoken_text(raw)
    assert '[' not in cleaned
    assert '<br>' not in cleaned
    assert 'Hello' in cleaned
    assert '你好' in cleaned


def test_resolve_voice_aliases_and_default():
    assert tts.resolve_voice('zh-cn-xiaoxiao') == 'zh-CN-XiaoxiaoNeural'
    assert tts.resolve_voice('en-US-JennyNeural') == 'en-US-JennyNeural'
    assert tts.resolve_voice(None) == tts.DEFAULT_VOICE


def test_sanitize_srt_text_removes_overlap():
    content = (
        '1\n00:00:00,000 --> 00:00:02,000\n第一句\n\n'
        '2\n00:00:01,500 --> 00:00:03,000\n第二句\n'
    )
    cleaned = jd.sanitize_srt_text(content)
    lines = cleaned.splitlines()
    # First cue end must be clamped before the second cue start.
    assert '00:00:01,480' in lines[1]
    assert '第二句' in cleaned


def test_sanitize_srt_text_passthrough_without_matches():
    assert jd.sanitize_srt_text('not an srt') == 'not an srt'


def test_canvas_sizes_include_taobao_3_4():
    assert jd.get_canvas_size('3:4') == (1080, 1440)
    assert jd.get_canvas_size('1:1') == (1080, 1080)
    assert jd.get_canvas_size('16:9') == (1920, 1080)
    assert jd.get_canvas_size('9:16') == (1080, 1920)


def test_generate_draft_requires_video_asset(tmp_path):
    pytest.importorskip('pyJianYingDraft')
    with pytest.raises(FileNotFoundError):
        jd.generate_draft(tmp_path, 'demo')


def test_draft_name_cannot_escape_project(tmp_path):
    with pytest.raises(ValueError):
        jd.generate_draft(tmp_path, '../outside')
    with pytest.raises(ValueError):
        jd.generate_draft(tmp_path, 'nested/demo')


def test_find_assets_prefers_stage7(tmp_path):
    stage7 = tmp_path / 'stage7'
    stage7.mkdir()
    video = stage7 / 'merged-video.mp4'
    video.write_bytes(b'fake')
    assert jd.find_video_asset(tmp_path) == str(video.resolve())
    assert jd.find_audio_asset(tmp_path) == ''
    assert jd.find_srt_asset(tmp_path) == ''


def test_draft_uses_selected_remote_result_with_multiple_files(tmp_path):
    stage7 = tmp_path / 'stage7'
    stage7.mkdir()
    for name in ('A-old.mp4', 'merged-video.mp4', 'Z-current.mp4'):
        (stage7 / name).write_bytes(b'video')
    (tmp_path / 'project.json').write_text(
        json.dumps({'video': {'rel_path': 'stage7/Z-current.mp4'}}),
        encoding='utf-8',
    )
    assert jd.find_video_asset(tmp_path) == str((stage7 / 'Z-current.mp4').resolve())
    (stage7 / 'Z-current.mp4').unlink()
    assert not jd.find_video_asset(tmp_path)


def test_legacy_muse_with_subtitles_is_selected_without_a_group(tmp_path):
    stage7 = tmp_path / 'stage7'
    stage7.mkdir()
    video = stage7 / 'merged-video.mp4'
    video.write_bytes(b'video')
    (stage7 / 'merged-subtitles.srt').write_text('1\n', encoding='utf-8')
    (tmp_path / 'project.json').write_text('{}', encoding='utf-8')
    assert jd.find_video_asset(tmp_path, mode='muse') == str(video.resolve())


def test_muse_group_gate_requires_completed_matching_assets(tmp_path):
    group_id = 'vgrp_' + 'a' * 32
    group_dir = tmp_path / 'stage7' / 'muse-groups' / group_id
    group_dir.mkdir(parents=True)
    video = group_dir / 'merged-video.mp4'
    srt = group_dir / 'merged-subtitles.srt'
    video.write_bytes(b'fake')
    srt.write_text('1\n', encoding='utf-8')
    state = {
        'muse': {
            'group': {'id': group_id, 'status': 'completed'},
            'merge': {
                'status': 'done',
                'videoFile': f'stage7/muse-groups/{group_id}/merged-video.mp4',
                'srtFile': f'stage7/muse-groups/{group_id}/merged-subtitles.srt',
            },
        }
    }
    (tmp_path / 'project.json').write_text(json.dumps(state), encoding='utf-8')
    assert jd.find_video_asset(tmp_path, mode='muse') == str(video.resolve())
    assert jd.find_srt_asset(tmp_path, mode='muse') == str(srt.resolve())

    state['muse']['group']['status'] = 'running'
    (tmp_path / 'project.json').write_text(json.dumps(state), encoding='utf-8')
    assert jd.find_video_asset(tmp_path, mode='muse') == ''
    assert jd.find_srt_asset(tmp_path, mode='muse') == ''


def test_draft_summary_json_helper():
    raw = jd.draft_summary_json({'draft_name': 'Demo', 'has_video': True})
    assert json.loads(raw) == {'draft_name': 'Demo', 'has_video': True}
