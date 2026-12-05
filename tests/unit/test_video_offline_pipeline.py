"""Offline FFmpeg → acoustic analysis → JianYing draft smoke test."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from app.main_3_4.acoustic import analyze_audio_acoustics
from app.video.jianying_draft import generate_draft

pytestmark = pytest.mark.unit


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg unavailable')
def test_local_video_to_draft_pipeline(tmp_path):
    pytest.importorskip('pyJianYingDraft')
    stage7 = tmp_path / 'stage7'
    stage7.mkdir()
    video = stage7 / 'merged-video.mp4'
    subprocess.run(
        [
            'ffmpeg', '-v', 'error', '-y',
            '-f', 'lavfi', '-i', 'color=c=blue:s=320x240:d=1',
            '-f', 'lavfi', '-i', 'sine=frequency=210:duration=1',
            '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(video),
        ],
        check=True,
        capture_output=True,
    )
    audio_dir = tmp_path / 'audio'
    audio_dir.mkdir()
    subprocess.run(
        [
            'ffmpeg', '-v', 'error', '-y', '-f', 'lavfi',
            '-i', 'sine=frequency=210:duration=1',
            str(audio_dir / 'voiceover.mp3'),
        ],
        check=True,
        capture_output=True,
    )
    (audio_dir / 'voiceover.srt').write_text(
        '1\n00:00:00,000 --> 00:00:01,000\n测试字幕\n', encoding='utf-8'
    )

    acoustic = analyze_audio_acoustics(
        str(video), [{'start': 0.0, 'end': 1.0, 'text': 'test voice'}]
    )
    assert acoustic is not None
    assert len(acoustic['sentences']) == 1

    result = generate_draft(tmp_path, 'offline_demo', ratio='3:4')
    assert (tmp_path / 'drafts' / 'offline_demo' / 'draft_content.json').is_file()
    assert (tmp_path / 'drafts' / 'offline_demo.zip').is_file()
    assert result['copied_targets'] == []
