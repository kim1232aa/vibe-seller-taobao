from __future__ import annotations

from typing import Any


class ChatGPTCoreError(RuntimeError):
    """Base error for the optional ChatGPT protocol bridge."""


class BridgeDisabledError(ChatGPTCoreError):
    def __init__(self) -> None:
        super().__init__(
            'ChatGPT core bridge is disabled; set CHATGPT_CORE_ENABLED=true '
            'and inject credentials explicitly to enable external calls'
        )
        self.status_code = 503


class CredentialRequiredError(ChatGPTCoreError):
    def __init__(self, message: str = 'access_token is required') -> None:
        super().__init__(message)
        self.status_code = 401


class BridgeConfigurationError(ChatGPTCoreError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.status_code = 503


class OptionalDependencyError(ChatGPTCoreError, ImportError):
    def __init__(self, package: str, feature: str) -> None:
        super().__init__(
            f'{feature} requires optional package {package!r}; '
            'install it in the runtime environment or inject a compatible '
            'transport'
        )
        self.package = package
        self.feature = feature


class InvalidAccessTokenError(ChatGPTCoreError):
    pass


class ImagePollTimeoutError(ChatGPTCoreError):
    pass


class RetrySentinelError(ChatGPTCoreError):
    pass


class ImageGenerationError(ChatGPTCoreError):
    def __init__(
        self,
        message: str,
        status_code: int = 502,
        error_type: str = 'server_error',
        code: str | None = 'upstream_error',
        param: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_type = error_type
        self.code = code
        self.param = param

    def to_openai_error(self) -> dict[str, Any]:
        return {
            'error': {
                'message': str(self),
                'type': self.error_type,
                'param': self.param,
                'code': self.code,
            },
        }


class ContentFilterError(ChatGPTCoreError):
    def __init__(
        self,
        message: str,
        status_code: int = 400,
        detail: object = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail if detail is not None else {'error': message}


class ContentRejectedError(ContentFilterError):
    pass
