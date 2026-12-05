from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import re
import uuid

from app.workspace.manager import VIBE_SELLER_DIR

EVIDENCE_ROOT = VIBE_SELLER_DIR / 'price_watch' / 'screenshots'


def evidence_path(watch_id: str, screenshot_id: str) -> Path:
    if not re.fullmatch(r'[\w-]{1,100}', watch_id) or not re.fullmatch(
        r'[a-f0-9]{32}',
        screenshot_id,
    ):
        raise ValueError('Invalid price evidence ID')
    return EVIDENCE_ROOT / watch_id / f'{screenshot_id}.png'


def _save(watch_id: str, raw: str) -> str:
    if len(raw) > 12_000_000:
        raise ValueError('Price screenshot exceeds evidence limit')
    payload = base64.b64decode(raw, validate=True)
    if not payload.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Price screenshot is not PNG')
    screenshot_id = uuid.uuid4().hex
    target = evidence_path(watch_id, screenshot_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('xb') as stream:
        stream.write(payload)
    return screenshot_id


async def capture_evidence(watch_id, send) -> str:
    reply = await send(
        'Page.captureScreenshot',
        {
            'format': 'png',
            'captureBeyondViewport': False,
        },
    )
    return await asyncio.to_thread(
        _save, watch_id, str(reply.get('data') or '')
    )
