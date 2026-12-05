from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlparse

from .errors import BridgeDisabledError, CredentialRequiredError

DEFAULT_REVIEW_PROMPT = '判断用户请求是否允许。只回答 ALLOW 或 REJECT。'
ROUTE_STRATEGIES = {
    'round_robin',
    'smart',
    'plus_first',
    'plus_only',
    'free_only',
}


def _bool(value: object, default: bool = False) -> bool:
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {'1', 'true', 'yes', 'on'}:
            return True
        if normalized in {'0', 'false', 'no', 'off'}:
            return False
    if value is None:
        return default
    return bool(value)


def _int(value: object, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return default


def _float(value: object, default: float, minimum: float = 0) -> float:
    try:
        return max(minimum, float(value))
    except (TypeError, ValueError):
        return default


def normalize_proxy_url(value: object) -> str:
    candidate = str(value or '').strip()
    if candidate.lower().startswith('socks5://'):
        return 'socks5h://' + candidate[len('socks5://'):]
    return candidate


@dataclass(frozen=True)
class APIBackendConfig:
    enabled: bool = False
    base_url: str = ''
    api_key: str = ''
    default_model: str = 'auto'
    timeout_seconds: int = 300

    def normalized_base_url(self) -> str:
        value = self.base_url.strip().rstrip('/')
        parsed = urlparse(value)
        if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
            raise ValueError('API base_url must be a complete HTTP(S) URL')
        return value

    def require_ready(self) -> None:
        if not self.enabled:
            raise BridgeDisabledError()
        if not self.api_key.strip():
            raise CredentialRequiredError('API key is required')
        self.normalized_base_url()

    def is_ready(self) -> bool:
        try:
            self.require_ready()
        except (BridgeDisabledError, CredentialRequiredError, ValueError):
            return False
        return True


@dataclass(frozen=True)
class ReviewConfig:
    enabled: bool = False
    base_url: str = ''
    api_key: str = ''
    model: str = ''
    prompt: str = DEFAULT_REVIEW_PROMPT
    timeout_seconds: int = 60


@dataclass(frozen=True)
class CoreConfig:
    enabled: bool = False
    allow_anonymous: bool = False
    account_route_strategy: str = 'round_robin'
    image_account_concurrency: int = 1
    auto_remove_invalid_accounts: bool = False
    auto_remove_rate_limited_accounts: bool = False
    default_cooldown_seconds: float = 300.0
    global_system_prompt: str = ''
    sensitive_words: tuple[str, ...] = ()
    review: ReviewConfig = field(default_factory=ReviewConfig)
    api: APIBackendConfig = field(default_factory=APIBackendConfig)
    data_dir: Path | None = None
    images_dir: Path | None = None
    base_url: str = ''
    image_signing_secret: str = ''
    image_poll_timeout_seconds: int = 120
    image_poll_interval_seconds: float = 10.0
    image_poll_initial_wait_seconds: float = 10.0
    image_max_retries: int = 1
    text_response_retries: int = 2
    image_sentinel_max_retries: int = 1
    image_upstream_order: tuple[str, ...] = (
        'sub2_responses',
        'api_backend',
        'local_pool',
    )
    refresh_account_interval_minutes: int = 30
    abnormal_account_cleanup_interval_minutes: int = 30
    proxy: str = ''

    def __post_init__(self) -> None:
        if self.account_route_strategy not in ROUTE_STRATEGIES:
            object.__setattr__(
                self,
                'account_route_strategy',
                'round_robin',
            )
        object.__setattr__(
            self,
            'image_account_concurrency',
            max(1, int(self.image_account_concurrency)),
        )
        object.__setattr__(
            self,
            'image_max_retries',
            max(0, int(self.image_max_retries)),
        )
        object.__setattr__(
            self,
            'text_response_retries',
            max(0, int(self.text_response_retries)),
        )
        object.__setattr__(
            self,
            'image_sentinel_max_retries',
            max(0, int(self.image_sentinel_max_retries)),
        )
        object.__setattr__(
            self,
            'proxy',
            normalize_proxy_url(self.proxy),
        )

    def require_external(self) -> None:
        if not self.enabled:
            raise BridgeDisabledError()

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
    ) -> CoreConfig:
        env = os.environ if environ is None else environ
        data_dir = str(env.get('CHATGPT_CORE_DATA_DIR') or '').strip()
        images_dir = str(env.get('CHATGPT_CORE_IMAGES_DIR') or '').strip()
        words = str(env.get('CHATGPT_CORE_SENSITIVE_WORDS') or '')
        upstream_order = tuple(
            item.strip()
            for item in str(
                env.get('CHATGPT_CORE_IMAGE_UPSTREAMS') or ''
            ).split(',')
            if item.strip()
        ) or (
            'sub2_responses',
            'api_backend',
            'local_pool',
        )
        return cls(
            enabled=_bool(env.get('CHATGPT_CORE_ENABLED')),
            allow_anonymous=_bool(
                env.get('CHATGPT_CORE_ALLOW_ANONYMOUS'),
            ),
            account_route_strategy=str(
                env.get('CHATGPT_CORE_ROUTE_STRATEGY') or 'round_robin'
            ),
            image_account_concurrency=_int(
                env.get('CHATGPT_CORE_IMAGE_CONCURRENCY'),
                1,
                1,
            ),
            auto_remove_invalid_accounts=_bool(
                env.get('CHATGPT_CORE_REMOVE_INVALID'),
            ),
            auto_remove_rate_limited_accounts=_bool(
                env.get('CHATGPT_CORE_REMOVE_RATE_LIMITED'),
            ),
            default_cooldown_seconds=_float(
                env.get('CHATGPT_CORE_COOLDOWN_SECONDS'),
                300.0,
            ),
            global_system_prompt=str(
                env.get('CHATGPT_CORE_SYSTEM_PROMPT') or ''
            ),
            sensitive_words=tuple(
                word.strip() for word in words.split('\n') if word.strip()
            ),
            review=ReviewConfig(
                enabled=_bool(env.get('CHATGPT_CORE_REVIEW_ENABLED')),
                base_url=str(env.get('CHATGPT_CORE_REVIEW_BASE_URL') or ''),
                api_key=str(env.get('CHATGPT_CORE_REVIEW_API_KEY') or ''),
                model=str(env.get('CHATGPT_CORE_REVIEW_MODEL') or ''),
                prompt=str(
                    env.get('CHATGPT_CORE_REVIEW_PROMPT')
                    or DEFAULT_REVIEW_PROMPT
                ),
            ),
            api=APIBackendConfig(
                enabled=_bool(env.get('CHATGPT_CORE_API_ENABLED')),
                base_url=str(env.get('CHATGPT_CORE_API_BASE_URL') or ''),
                api_key=str(env.get('CHATGPT_CORE_API_KEY') or ''),
                default_model=str(
                    env.get('CHATGPT_CORE_API_DEFAULT_MODEL') or 'auto'
                ),
                timeout_seconds=_int(
                    env.get('CHATGPT_CORE_API_TIMEOUT'),
                    300,
                    1,
                ),
            ),
            data_dir=Path(data_dir) if data_dir else None,
            images_dir=Path(images_dir) if images_dir else None,
            base_url=str(env.get('CHATGPT_CORE_BASE_URL') or '').rstrip('/'),
            image_signing_secret=str(
                env.get('CHATGPT_CORE_IMAGE_SIGNING_SECRET') or ''
            ),
            image_poll_timeout_seconds=_int(
                env.get('CHATGPT_CORE_IMAGE_POLL_TIMEOUT'),
                120,
                1,
            ),
            image_poll_interval_seconds=_float(
                env.get('CHATGPT_CORE_IMAGE_POLL_INTERVAL'),
                10.0,
            ),
            image_poll_initial_wait_seconds=_float(
                env.get('CHATGPT_CORE_IMAGE_POLL_INITIAL_WAIT'),
                10.0,
            ),
            image_max_retries=_int(
                env.get('CHATGPT_CORE_IMAGE_MAX_RETRIES'),
                1,
            ),
            text_response_retries=_int(
                env.get('CHATGPT_CORE_TEXT_RESPONSE_RETRIES'),
                2,
            ),
            image_sentinel_max_retries=_int(
                env.get('CHATGPT_CORE_IMAGE_SENTINEL_RETRIES'),
                1,
            ),
            refresh_account_interval_minutes=_int(
                env.get('CHATGPT_CORE_REFRESH_MINUTES'),
                30,
                1,
            ),
            abnormal_account_cleanup_interval_minutes=_int(
                env.get('CHATGPT_CORE_CLEANUP_MINUTES'),
                30,
                1,
            ),
            image_upstream_order=upstream_order,
            proxy=normalize_proxy_url(env.get('CHATGPT_CORE_PROXY') or ''),
        )
