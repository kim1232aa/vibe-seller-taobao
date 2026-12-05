"""Tests for the ffmpeg/numpy acoustic analysis helpers."""

from __future__ import annotations

import numpy as np
import pytest

from app.main_3_4 import acoustic as ac

pytestmark = pytest.mark.unit


def test_parse_sec_variants():
    assert ac.parse_sec('1:02.5') == 62.5
    assert ac.parse_sec('3秒') == 3.0
    assert ac.parse_sec(2) == 2.0
    assert ac.parse_sec(None) == 0.0
    assert ac.parse_sec('bad') == 0.0


def test_format_timestamp_preserves_milliseconds():
    assert ac.format_timestamp(1.5) == '00:01.500'
    assert ac.format_timestamp(61.25) == '01:01.250'


def test_source_word_count_contract_is_not_silently_localized():
    sr = 16000
    samples = np.zeros(sr, dtype=np.float32)
    result = ac.analyze_segments(
        samples, sr, [{'start': 0.0, 'end': 1.0, 'text': 'one two three four'}]
    )
    sentence = result['sentences'][0]
    assert sentence['speech_pace'] == '快'
    assert sentence['sentence_id'] == 'S01'


def test_speech_pace_thresholds():
    assert ac.speech_pace(32, 10) == (3.2, '快')
    assert ac.speech_pace(20, 10)[1] == '中'
    assert ac.speech_pace(5, 10)[1] == '慢'


def test_estimate_f0_on_synthetic_200hz_tone():
    sr = 16000
    t = np.arange(int(sr * 0.3)) / sr
    samples = (np.sin(2 * np.pi * 200 * t) * 12000).astype(np.float32)
    f0 = ac.estimate_f0(samples, sr)
    assert 180 <= f0 <= 220


def test_estimate_f0_on_silence_returns_zero():
    sr = 16000
    samples = np.zeros(sr // 2, dtype=np.float32)
    assert ac.estimate_f0(samples, sr) == 0.0


def test_analyze_segments_marks_gender_and_emotion():
    sr = 16000
    t = np.arange(sr) / sr
    samples = (np.sin(2 * np.pi * 210 * t) * 12000).astype(np.float32)
    segments = [
        {'start': 0.0, 'end': 0.5, 'text': 'really surprising discount!'},
        {'start': 0.5, 'end': 1.0, 'text': 'why is this happening?'},
    ]
    report = ac.analyze_segments(samples, sr, segments)
    results = report['sentences']
    assert len(results) == 2
    assert results[0]['gender'] == '女声'
    assert results[0]['audio_emotion'] == '强调'
    assert results[0]['emotion_intensity'] == '7'
    assert results[1]['audio_emotion'] == '好奇'
    assert results[0]['speech_pace'] in ('快', '中', '慢')
    assert results[0]['continuity'] == '新句开始'
    assert results[1]['continuity'] == 'CTA结束'


def test_dialogue_cue_assigns_alternating_voices():
    sr = 16000
    samples = np.zeros(sr * 2, dtype=np.float32)
    segments = [
        {'start': i * 0.5, 'end': (i + 1) * 0.5, 'text': text}
        for i, text in enumerate(['wait', 'what is this', 'give me', 'okay'])
    ]
    report = ac.analyze_segments(samples, sr, segments)
    assert report['has_dialogue'] is True
    assert report['dialogue_type'] == '角色互动对白'
    assert [s['voice_id'] for s in report['sentences']] == [
        'Voice_A', 'Voice_B', 'Voice_A', 'Voice_B'
    ]


def test_missing_video_returns_none(tmp_path):
    assert ac.analyze_audio_acoustics(str(tmp_path / 'none.mp4'), []) is None


def test_extract_pcm_16k_resolves_ffmpeg_bin_from_env_and_fails_soft(
    tmp_path, monkeypatch
):
    dummy_vid = tmp_path / 'demo.mp4'
    dummy_vid.write_bytes(b'video')
    custom_ffmpeg = tmp_path / 'custom_ffmpeg'
    custom_ffmpeg.write_bytes(b'bin')

    seen_cmds = []

    class _FakeProc:
        returncode = 1

        def communicate(self, timeout=30):
            del timeout
            return b'', b''

    def _fake_popen(cmd, **_kwargs):
        seen_cmds.append(cmd)
        return _FakeProc()

    monkeypatch.setenv('FFMPEG_BIN', str(custom_ffmpeg))
    monkeypatch.setenv('PATH', '')
    monkeypatch.setattr(ac.subprocess, 'Popen', _fake_popen)
    assert ac.extract_pcm_16k(str(dummy_vid)) is None
    assert seen_cmds and seen_cmds[0][0] == str(custom_ffmpeg)

    # Missing configured FFMPEG_BIN returns None instead of raising
    monkeypatch.setenv('FFMPEG_BIN', str(tmp_path / 'missing_ffmpeg'))
    assert ac.extract_pcm_16k(str(dummy_vid)) is None
