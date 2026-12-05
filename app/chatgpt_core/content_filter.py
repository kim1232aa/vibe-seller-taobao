from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .config import DEFAULT_REVIEW_PROMPT, CoreConfig
from .errors import (
    ContentFilterError,
    ContentRejectedError,
    OptionalDependencyError,
)

_TEXT_KEYS = (
    'text',
    'input_text',
    'content',
    'input',
    'instructions',
    'system',
    'prompt',
    'messages',
)


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return '\n'.join(_text(item) for item in value)
    if isinstance(value, dict):
        return '\n'.join(_text(value.get(key)) for key in _TEXT_KEYS)
    return ''


def request_text(*values: object) -> str:
    return '\n'.join(
        part for value in values if (part := _text(value).strip())
    )


class ContentFilter:
    def __init__(
        self,
        config: CoreConfig | None = None,
        *,
        post: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config or CoreConfig()
        self.post = post

    @staticmethod
    def request_text(*values: object) -> str:
        return request_text(*values)

    def _default_post(self, url: str, **kwargs: Any) -> Any:
        try:
            import httpx  # noqa: PLC0415 — optional AI review transport
        except ImportError as exc:
            raise OptionalDependencyError('httpx', 'AI content review') from exc
        return httpx.post(url, **kwargs)

    def check_request(self, text: str) -> None:
        text = str(text or '')
        if not text:
            return
        for word in self.config.sensitive_words:
            if word in text:
                raise ContentRejectedError('检测到敏感词，拒绝本次任务')
        review = self.config.review
        if not review.enabled:
            return
        self.config.require_external()
        base_url = review.base_url.strip().rstrip('/')
        api_key = review.api_key.strip()
        model = review.model.strip()
        if not base_url or not api_key or not model:
            raise ContentFilterError('ai review config is incomplete')
        prompt = str(review.prompt or DEFAULT_REVIEW_PROMPT).strip()
        content = f'{prompt}\n\n用户请求:\n{text}\n\n只回答 ALLOW 或 REJECT。'
        post = self.post or self._default_post
        try:
            response = post(
                f'{base_url}/v1/chat/completions',
                headers={
                    'Authorization': f'Bearer {api_key}',
                    'Content-Type': 'application/json',
                },
                json={
                    'model': model,
                    'messages': [{'role': 'user', 'content': content}],
                    'temperature': 0,
                },
                timeout=review.timeout_seconds,
            )
            result = str(
                response.json()['choices'][0]['message']['content']
            ).strip().lower()
        except Exception as exc:
            raise ContentFilterError(
                f'ai review failed: {type(exc).__name__}',
                status_code=502,
            ) from exc
        if result.startswith((
            'allow',
            'pass',
            'true',
            'yes',
            '通过',
            '允许',
            '安全',
        )):
            return
        raise ContentRejectedError('AI 审核未通过，拒绝本次任务')


def check_request(text: str, *, config: CoreConfig | None = None) -> None:
    ContentFilter(config).check_request(text)
