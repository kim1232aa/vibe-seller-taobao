"""Edge-TTS voiceover + millisecond-aligned SRT subtitles (from TikTok Workbench).

One streaming call produces both the MP3 and the SRT using the engine's own
word/sentence boundary events — no Whisper pass needed.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re

import edge_tts

POPULAR_VOICES = {
    'en-us-christopher': 'en-US-ChristopherNeural',
    'en-us-jenny': 'en-US-JennyNeural',
    'en-us-guy': 'en-US-GuyNeural',
    'en-us-aria': 'en-US-AriaNeural',
    'en-us-eric': 'en-US-EricNeural',
    'zh-cn-xiaoxiao': 'zh-CN-XiaoxiaoNeural',
    'zh-cn-yunjian': 'zh-CN-YunjianNeural',
}

DEFAULT_VOICE = 'zh-CN-XiaoxiaoNeural'


def clean_spoken_text(raw_text: str) -> str:
    """Strip <br>/&nbsp; and speaker prefixes like ``[Character A]:``."""
    if not raw_text:
        return ''
    text = raw_text.replace('<br>', '\n').replace('<br/>', '\n').replace('&nbsp;', ' ')
    cleaned_lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        cleaned = re.sub(r'^\[.*?\]\s*[:：]?\s*', '', line).strip()
        if cleaned:
            cleaned_lines.append(cleaned)
    return ' '.join(cleaned_lines)


def resolve_voice(voice: str | None) -> str:
    if not voice:
        return DEFAULT_VOICE
    return POPULAR_VOICES.get(voice.strip().lower(), voice)


async def generate_voiceover(
    text: str,
    output_mp3: str | Path,
    output_srt: str | Path,
    *,
    voice: str = DEFAULT_VOICE,
    rate: str = '+0%',
) -> dict:
    """Generate MP3 + SRT for ``text``; raises RuntimeError if edge-tts missing."""
    cleaned = clean_spoken_text(text)
    if not cleaned:
        raise ValueError('empty spoken text')

    output_mp3 = Path(output_mp3)
    output_srt = Path(output_srt)
    await asyncio.to_thread(output_mp3.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(output_srt.parent.mkdir, parents=True, exist_ok=True)

    communicate = edge_tts.Communicate(cleaned, voice=resolve_voice(voice), rate=rate)
    submaker = edge_tts.SubMaker()
    audio = bytearray()
    async for chunk in communicate.stream():
        if chunk['type'] == 'audio':
            audio.extend(chunk['data'])
        elif chunk['type'] in ('WordBoundary', 'SentenceBoundary'):
            submaker.feed(chunk)

    await asyncio.to_thread(output_mp3.write_bytes, bytes(audio))
    srt_content = submaker.get_srt()
    if not srt_content:
        srt_content = f'1\n00:00:00,000 --> 00:00:10,000\n{cleaned}\n\n'
    await asyncio.to_thread(output_srt.write_text, srt_content, 'utf-8')

    return {
        'ok': True,
        'voice': resolve_voice(voice),
        'text': cleaned,
        'mp3_path': str(output_mp3),
        'srt_path': str(output_srt),
        'size_bytes': len(audio),
    }
