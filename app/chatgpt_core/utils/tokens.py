from __future__ import annotations

import re
from typing import Any

_TOKEN_RE = re.compile(
    r'[\u3400-\u9fff]|[A-Za-z0-9_]+|[^\s]',
    flags=re.UNICODE,
)


def count_text_tokens(text: str, model: str = '') -> int:
    """Offline token estimate used when no tokenizer package is installed."""
    del model
    return len(_TOKEN_RE.findall(str(text or '')))


def count_message_tokens(
    messages: list[dict[str, Any]],
    model: str = '',
) -> int:
    total = 0
    for message in messages:
        total += 3
        for key, value in message.items():
            if not isinstance(value, str):
                continue
            total += count_text_tokens(value, model)
            if key == 'name':
                total += 1
    return total + 3
