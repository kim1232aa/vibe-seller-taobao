"""Lightweight acoustic analysis via ffmpeg PCM pipe + numpy (from tiktok-workbench).

Extracts speech pace, pitch (F0), gender guess and emotion intensity without
heavy dependencies (no torch/librosa). Pure analysis is separated from the
ffmpeg extraction so it can be unit-tested with synthetic samples.
"""

from __future__ import annotations

import io
import os
import subprocess
import wave

import numpy as np

from app.video_studio import VideoStudioError
from app.video_studio.media import (
    resolve_ffmpeg_bin,
    subprocess_no_window_kwargs,
)


def format_timestamp(seconds: float) -> str:
    total_ms = int(round(float(seconds) * 1000))
    total_sec = total_ms // 1000
    ms = total_ms % 1000
    mins = total_sec // 60
    secs = total_sec % 60
    return f'{mins:02d}:{secs:02d}.{ms:03d}'


def parse_sec(val: object) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    val = str(val).strip()
    if ':' in val:
        parts = val.split(':')
        mins = float(parts[0])
        secs = float(parts[1].replace('秒', ''))
        return mins * 60 + secs
    try:
        return float(val.replace('秒', ''))
    except (ValueError, TypeError):
        return 0.0


def extract_pcm_16k(video_path: str, ffmpeg_bin: str = 'ffmpeg') -> tuple[int, bytes] | None:
    """Extract 16kHz mono PCM WAV via ffmpeg pipe; None on failure."""
    if not os.path.exists(video_path):
        return None
    resolved_bin = (ffmpeg_bin or '').strip()
    if not resolved_bin or resolved_bin == 'ffmpeg':
        try:
            resolved_bin = resolve_ffmpeg_bin()
        except VideoStudioError:
            return None
    cmd = [
        resolved_bin, '-y', '-i', video_path, '-vn', '-ac', '1', '-ar', '16000',
        '-f', 'wav', 'pipe:1',
    ]
    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **subprocess_no_window_kwargs(),
        )
        audio_bytes, _ = proc.communicate(timeout=30)
        if proc.returncode != 0 or not audio_bytes:
            return None
    except subprocess.TimeoutExpired:
        if proc is not None:
            proc.kill()
            proc.wait(timeout=5)
        return None
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        with wave.open(io.BytesIO(audio_bytes), 'rb') as wf:
            return wf.getframerate(), wf.readframes(wf.getnframes())
    except (wave.Error, EOFError):
        return None


def estimate_f0(chunk: np.ndarray, sr: int) -> float:
    """Median F0 (Hz) via autocorrelation on voiced frames; 0.0 if none."""
    frame_len = int(sr * 0.04)
    hop_len = int(sr * 0.02)
    min_lag = int(sr / 350)
    max_lag = int(sr / 75)
    if len(chunk) < frame_len:
        return 0.0

    energies = []
    for i in range(0, len(chunk) - frame_len, hop_len):
        frame = chunk[i:i + frame_len]
        energies.append(np.sum(frame ** 2) / frame_len)
    if not energies:
        return 0.0
    energy_thresh = np.percentile(energies, 40)

    f0s = []
    for frame_i, i in enumerate(range(0, len(chunk) - frame_len, hop_len)):
        frame = chunk[i:i + frame_len]
        if energies[frame_i] < energy_thresh or energies[frame_i] < 6000:
            continue
        corr = np.correlate(frame - np.mean(frame), frame - np.mean(frame), mode='full')
        corr = corr[len(corr) // 2:]
        if len(corr) < max_lag:
            continue
        peak_lag = min_lag + np.argmax(corr[min_lag:max_lag])
        if corr[peak_lag] > 0.35 * corr[0]:
            f0 = sr / peak_lag
            if 75 <= f0 <= 350:
                f0s.append(f0)
    return float(np.median(f0s)) if f0s else 0.0


def speech_pace(words: int, duration_sec: float) -> tuple[float, str]:
    wps = words / max(0.01, duration_sec)
    if wps >= 3.2:
        return wps, '快'
    if wps >= 2.0:
        return wps, '中'
    return wps, '慢'


def analyze_segments(
    samples: np.ndarray, sr: int, segments: list[dict]
) -> dict:
    """Source-compatible acoustic report with dialogue and per-sentence fields."""
    raw_items = []
    f0_list = []
    for idx, seg in enumerate(segments):
        start_sec = parse_sec(seg.get('start') if seg.get('start') is not None else seg.get('startSec'))
        end_sec = parse_sec(seg.get('end') if seg.get('end') is not None else seg.get('endSec'))
        dur_sec = max(0.01, end_sec - start_sec)
        text = str(seg.get('text', '')).strip()
        chunk = samples[int(start_sec * sr):int(end_sec * sr)]
        median_f0 = estimate_f0(chunk, sr)
        if median_f0 > 0:
            f0_list.append(median_f0)
        words = [w for w in text.split() if w]
        _, pace = speech_pace(len(words), dur_sec)
        raw_items.append({
            'idx': idx,
            'start_sec': start_sec,
            'end_sec': end_sec,
            'dur_sec': dur_sec,
            'f0_hz': median_f0,
            'speech_pace': pace,
            'text': text,
        })

    is_dialogue_detected = False
    turn_speakers: dict[int, tuple[str, str]] = {}
    dialogue_triggers = ["don't touch", 'get it off', 'give me', 'with that', 'wait', 'what is this', 'hey, hey']
    has_dialogue_cue = any(
        any(cue in item['text'].lower() for cue in dialogue_triggers)
        for item in raw_items[:6]
    )
    if len(f0_list) >= 4:
        low_f0s = [f for f in f0_list if f < 175]
        high_f0s = [f for f in f0_list if f >= 175]
        if low_f0s and high_f0s:
            is_dialogue_detected = True
        elif has_dialogue_cue and len(raw_items) >= 4:
            f0_diffs = [
                abs(raw_items[i]['f0_hz'] - raw_items[i + 1]['f0_hz'])
                for i in range(min(5, len(raw_items) - 1))
            ]
            if max(f0_diffs, default=0) >= 25 or has_dialogue_cue:
                is_dialogue_detected = True

    if is_dialogue_detected or has_dialogue_cue:
        for item in raw_items:
            i = item['idx']
            prev_voice = turn_speakers.get(i - 1, (None, None))[1]
            if prev_voice == 'Voice_A':
                turn_speakers[i] = ('角色B（互动角色/同伴）', 'Voice_B')
            else:
                turn_speakers[i] = ('角色A（主角）', 'Voice_A')

    results = []
    male_count = 0
    female_count = 0
    for item in raw_items:
        idx = item['idx']
        median_f0 = item['f0_hz']
        text = item['text']
        if (is_dialogue_detected or has_dialogue_cue) and idx in turn_speakers:
            speaker_source, voice_id = turn_speakers[idx]
        else:
            voice_id = 'Voice_A'
            is_female = median_f0 >= 170.0
            speaker_source = f"角色A（{'女性主角' if is_female else '男性主角'}）"

        is_female = median_f0 >= 170.0
        if '男性' in speaker_source:
            gender_tag = '男声'
            male_count += 1
        elif '女性' in speaker_source:
            gender_tag = '女声'
            female_count += 1
        else:
            gender_tag = '女声' if is_female else '男声'
            if is_female:
                female_count += 1
            else:
                male_count += 1
            speaker_source = f"角色A（{'女性主角' if is_female else '男性主角'}）"

        is_question = text.endswith('?') or 'what' in text.lower() or 'how' in text.lower()
        if '!' in text or 'grab' in text.lower() or 'discount' in text.lower():
            audio_emotion = '强调'
            emotion_intensity = '7'
        elif is_question:
            audio_emotion = '质疑/好奇' if 'little thing' in text.lower() else '好奇'
            emotion_intensity = '6'
        else:
            audio_emotion = '平静'
            emotion_intensity = '5'
        continuity = '新句开始' if idx == 0 else ('CTA结束' if idx == len(raw_items) - 1 else '延续说明')
        results.append({
            'sentence_id': f'S{idx + 1:02d}',
            'start_sec': format_timestamp(item['start_sec']),
            'end_sec': format_timestamp(item['end_sec']),
            'duration_sec': f"{item['dur_sec']:.3f}秒",
            'f0_hz': round(median_f0, 1),
            'gender': gender_tag,
            'speaker_source': speaker_source,
            'voice_id': voice_id,
            'speaking_style': '',
            'audio_emotion': audio_emotion,
            'emotion_intensity': emotion_intensity,
            'speech_pace': item['speech_pace'],
            'continuity': continuity,
            'text': text,
        })

    has_dialogue = len({r['voice_id'] for r in results}) > 1 or (female_count > 0 and male_count > 0)
    return {
        'has_dialogue': has_dialogue,
        'dialogue_type': '角色互动对白' if has_dialogue else ('单人口播解说' if results else '未知'),
        'sentences': results,
    }


def analyze_audio_acoustics(
    video_path: str, segments: list[dict], ffmpeg_bin: str = 'ffmpeg'
) -> dict | None:
    """Full pipeline: ffmpeg PCM extraction then source-compatible report."""
    extracted = extract_pcm_16k(video_path, ffmpeg_bin=ffmpeg_bin)
    if extracted is None:
        return None
    sr, raw = extracted
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    return analyze_segments(samples, sr, segments)
