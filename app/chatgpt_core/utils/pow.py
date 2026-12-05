from __future__ import annotations

import base64
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import hashlib
from html.parser import HTMLParser
import json
import random
import re
import time
from typing import Any

from .helper import new_uuid

DEFAULT_POW_SCRIPT = 'https://chatgpt.com/backend-api/sentinel/sdk.js'
CORES = [8, 16, 24, 32]
DOCUMENT_KEYS = ['_reactListeningo743lnnpvdg', 'location']


class ScriptSrcParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.script_sources: list[str] = []
        self.data_build = ''

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag != 'script':
            return
        attributes = dict(attrs)
        source = attributes.get('src')
        if not source:
            return
        self.script_sources.append(source)
        match = re.search(r'c/[^/]*/_', source)
        if match:
            self.data_build = match.group(0)


def parse_pow_resources(html_content: str) -> tuple[list[str], str]:
    parser = ScriptSrcParser()
    parser.feed(html_content)
    sources = parser.script_sources or [DEFAULT_POW_SCRIPT]
    data_build = parser.data_build
    if not data_build:
        match = re.search(r'<html[^>]*data-build="([^"]*)"', html_content)
        if match:
            data_build = match.group(1)
    return sources, data_build


def _legacy_parse_time() -> str:
    now = datetime.now(timezone(timedelta(hours=-5)))
    return now.strftime('%a %b %d %Y %H:%M:%S') + (
        ' GMT-0500 (Eastern Standard Time)'
    )


def build_pow_config(
    user_agent: str,
    script_sources: Sequence[str] | None = None,
    data_build: str = '',
) -> list[Any]:
    navigator_key = random.choice([
        'registerProtocolHandler\u2212'
        'function registerProtocolHandler() { [native code] }',
        'storage\u2212[object StorageManager]',
        'locks\u2212[object LockManager]',
        'appCodeName\u2212Mozilla',
        'permissions\u2212[object Permissions]',
        'share\u2212function share() { [native code] }',
        'webdriver\u2212false',
        'managed\u2212[object NavigatorManagedData]',
        'canShare\u2212function canShare() { [native code] }',
        'vendor\u2212Google Inc.',
        'mediaDevices\u2212[object MediaDevices]',
        'vibrate\u2212function vibrate() { [native code] }',
        'storageBuckets\u2212[object StorageBucketManager]',
        'mediaCapabilities\u2212[object MediaCapabilities]',
        'cookieEnabled\u2212true',
        'virtualKeyboard\u2212[object VirtualKeyboard]',
        'product\u2212Gecko',
        'presentation\u2212[object Presentation]',
        'onLine\u2212true',
        'mimeTypes\u2212[object MimeTypeArray]',
        'credentials\u2212[object CredentialsContainer]',
        'serviceWorker\u2212[object ServiceWorkerContainer]',
        'keyboard\u2212[object Keyboard]',
        'gpu\u2212[object GPU]',
        'doNotTrack',
        'serial\u2212[object Serial]',
        'pdfViewerEnabled\u2212true',
        'language\u2212zh-CN',
        'geolocation\u2212[object Geolocation]',
        'userAgentData\u2212[object NavigatorUAData]',
        'getUserMedia\u2212function getUserMedia() { [native code] }',
        'sendBeacon\u2212function sendBeacon() { [native code] }',
        'hardwareConcurrency\u221232',
        'windowControlsOverlay\u2212[object WindowControlsOverlay]',
    ])
    window_key = random.choice([
        '0',
        'window',
        'self',
        'document',
        'name',
        'location',
        'customElements',
        'history',
        'navigation',
        'innerWidth',
        'innerHeight',
        'scrollX',
        'scrollY',
        'visualViewport',
        'screenX',
        'screenY',
        'outerWidth',
        'outerHeight',
        'devicePixelRatio',
        'screen',
        'chrome',
        'navigator',
        'onresize',
        'performance',
        'crypto',
        'indexedDB',
        'sessionStorage',
        'localStorage',
        'scheduler',
        'alert',
        'atob',
        'btoa',
        'fetch',
        'matchMedia',
        'postMessage',
        'queueMicrotask',
        'requestAnimationFrame',
        'setInterval',
        'setTimeout',
        'caches',
        '__NEXT_DATA__',
        '__BUILD_MANIFEST',
        '__NEXT_PRELOADREADY',
    ])
    source = (
        random.choice(list(script_sources))
        if script_sources
        else DEFAULT_POW_SCRIPT
    )
    return [
        random.choice([3000, 4000, 5000]),
        _legacy_parse_time(),
        4294705152,
        0,
        user_agent,
        source,
        data_build,
        'en-US',
        'en-US,es-US,en,es',
        0,
        navigator_key,
        random.choice(DOCUMENT_KEYS),
        window_key,
        time.perf_counter() * 1000,
        new_uuid(),
        '',
        random.choice(CORES),
        time.time() * 1000 - time.perf_counter() * 1000,
    ]


def _pow_generate(
    seed: str,
    difficulty: str,
    config: list[Any],
    limit: int = 500000,
) -> tuple[str, bool]:
    target = bytes.fromhex(difficulty)
    difficulty_length = len(difficulty) // 2
    seed_bytes = seed.encode()
    static_1 = (
        json.dumps(config[:3], separators=(',', ':'), ensure_ascii=False)[:-1]
        + ','
    ).encode()
    static_2 = (
        ','
        + json.dumps(
            config[4:9],
            separators=(',', ':'),
            ensure_ascii=False,
        )[1:-1]
        + ','
    ).encode()
    static_3 = (
        ','
        + json.dumps(
            config[10:],
            separators=(',', ':'),
            ensure_ascii=False,
        )[1:]
    ).encode()
    for index in range(limit):
        final_json = (
            static_1
            + str(index).encode()
            + static_2
            + str(index >> 1).encode()
            + static_3
        )
        encoded = base64.b64encode(final_json)
        digest = hashlib.sha3_512(seed_bytes + encoded).digest()
        if digest[:difficulty_length] <= target:
            return encoded.decode(), True
    fallback = 'wQ8Lk5FbGpA2NcR9dShT6gYjU7VxZ4D' + base64.b64encode(
        f'"{seed}"'.encode()
    ).decode()
    return fallback, False


def build_legacy_requirements_token(
    user_agent: str,
    script_sources: Sequence[str] | None = None,
    data_build: str = '',
) -> str:
    seed = format(random.random())
    config = build_pow_config(user_agent, script_sources, data_build)
    answer, _ = _pow_generate(seed, '0fffff', config)
    return 'gAAAAAC' + answer


def build_proof_token(
    seed: str,
    difficulty: str,
    user_agent: str,
    script_sources: Sequence[str] | None = None,
    data_build: str = '',
) -> str:
    config = build_pow_config(user_agent, script_sources, data_build)
    answer, solved = _pow_generate(seed, difficulty, config)
    if not solved:
        raise RuntimeError(f'failed to solve proof token: {difficulty}')
    return 'gAAAAAB' + answer
