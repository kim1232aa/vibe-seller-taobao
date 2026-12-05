from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import re
from typing import Any

from app.utils import captcha as captcha_config

from .accounts import AccountService
from .backend_image_mixin import ImageBackendMixin
from .backend_multimodal import build_conversation_message
from .config import CoreConfig, normalize_proxy_url
from .errors import (
    CredentialRequiredError,
    ImageGenerationError,
    InvalidAccessTokenError,
    OptionalDependencyError,
)
from .utils.helper import ensure_ok, iter_sse_payloads, new_uuid
from .utils.pow import (
    build_legacy_requirements_token,
    build_proof_token,
    parse_pow_resources,
)
from .utils.turnstile import solve_turnstile_token

DEFAULT_CLIENT_VERSION = 'prod-a194cd50d4416d3c0b47c740f206b12ce60f5887'
DEFAULT_CLIENT_BUILD_NUMBER = '6708908'
DEFAULT_POW_SCRIPT = 'https://chatgpt.com/backend-api/sentinel/sdk.js'
DEFAULT_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0'
)
DEFAULT_SEC_CH_UA = (
    '"Microsoft Edge";v="143", "Chromium";v="143", "Not A(Brand";v="24"'
)
RISK_CONTROL_MESSAGE = (
    '触发风控或验证码，请人工到网页端接管验证或更换账号'
)
RISK_CONTROL_MARKERS = (
    'attention required! | cloudflare',
    'just a moment...',
    'cf-mitigated',
    'cf_chl_opt',
    '/cdn-cgi/challenge-platform',
    'enable javascript and cookies to continue',
    'verify you are human',
    'arkose',
    'captcha',
    '触发风控或验证码',
)


class RiskControlError(ImageGenerationError):
    """Raised when Cloudflare, Arkose, or CAPTCHA blocks an upstream call."""

    def __init__(self, detail: str = '') -> None:
        message = (
            f'{RISK_CONTROL_MESSAGE}（{detail}）'
            if detail
            else RISK_CONTROL_MESSAGE
        )
        super().__init__(
            message,
            status_code=403,
            error_type='risk_control',
            code='risk_control_challenge',
        )


def _response_body_lower(response: Any) -> str:
    text = str(getattr(response, 'text', '') or '')
    if not text:
        try:
            payload = response.json()
        except Exception:
            payload = ''
        if payload:
            text = str(payload)
    return text.lower()


def is_risk_control_response(response: Any) -> bool:
    headers = getattr(response, 'headers', None) or {}
    if any(
        str(key).lower() == 'cf-mitigated' and 'challenge' in str(value).lower()
        for key, value in headers.items()
    ):
        return True
    status = int(getattr(response, 'status_code', 0) or 0)
    if status not in {403, 503}:
        return False
    body = _response_body_lower(response)
    if any(marker in body for marker in RISK_CONTROL_MARKERS):
        return True
    return bool(
        status == 403
        and (
            'cloudflare' in body
            or 'cf_chl' in body
            or '<html' in body
            or '<!doctype html' in body
        )
    )


def is_risk_control_error(error: object) -> bool:
    current: object = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, RiskControlError):
            return True
        text = str(current or '').lower()
        if any(marker in text for marker in RISK_CONTROL_MARKERS):
            return True
        if re.search(r'\b(?:status\s*=\s*403|http\s*403)\b', text) and (
            'cloudflare' in text
            or 'challenge' in text
            or '<html' in text
            or '<!doctype' in text
        ):
            return True
        current = getattr(current, '__cause__', None) or getattr(
            current,
            '__context__',
            None,
        )
    return False


@dataclass
class ChatRequirements:
    token: str
    proof_token: str = ''
    turnstile_token: str = ''
    so_token: str = ''
    raw_finalize: dict[str, Any] | None = None


class OpenAIBackendAPI(ImageBackendMixin):
    """Synchronous ChatGPT Web transport used only after explicit enablement."""

    def __init__(
        self,
        access_token: str = '',
        *,
        config: CoreConfig | None = None,
        accounts: AccountService | None = None,
        session: Any = None,
    ) -> None:
        self.config = config or CoreConfig()
        self.config.require_external()
        self.access_token = str(access_token or '').strip()
        if not self.access_token and not self.config.allow_anonymous:
            raise CredentialRequiredError()
        self.accounts = accounts
        self.base_url = 'https://chatgpt.com'
        self.client_version = DEFAULT_CLIENT_VERSION
        self.client_build_number = DEFAULT_CLIENT_BUILD_NUMBER
        self.pow_script_sources: list[str] = []
        self.pow_data_build = ''
        self.last_conversation_id = ''
        self.last_parent_message_id = ''
        self.fp = self._build_fp()
        self.user_agent = self.fp['user-agent']
        self.device_id = self.fp['oai-device-id']
        self.session_id = self.fp['oai-session-id']
        self.session = session or self._create_session()
        self.session.headers.update({
            'User-Agent': self.user_agent,
            'Origin': self.base_url,
            'Referer': self.base_url + '/',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8,en-US;q=0.7',
            'Cache-Control': 'no-cache',
            'Pragma': 'no-cache',
            'Priority': 'u=1, i',
            'Sec-Ch-Ua': self.fp['sec-ch-ua'],
            'Sec-Ch-Ua-Arch': '"x86"',
            'Sec-Ch-Ua-Bitness': '"64"',
            'Sec-Ch-Ua-Full-Version': '"143.0.3650.96"',
            'Sec-Ch-Ua-Full-Version-List': (
                '"Microsoft Edge";v="143.0.3650.96", '
                '"Chromium";v="143.0.7499.147", "Not A(Brand";v="24.0.0.0"'
            ),
            'Sec-Ch-Ua-Mobile': self.fp['sec-ch-ua-mobile'],
            'Sec-Ch-Ua-Model': '""',
            'Sec-Ch-Ua-Platform': self.fp['sec-ch-ua-platform'],
            'Sec-Ch-Ua-Platform-Version': '"19.0.0"',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-origin',
            'OAI-Device-Id': self.device_id,
            'OAI-Session-Id': self.session_id,
            'OAI-Language': 'zh-CN',
            'OAI-Client-Version': self.client_version,
            'OAI-Client-Build-Number': self.client_build_number,
        })
        if self.access_token:
            self.session.headers['Authorization'] = (
                f'Bearer {self.access_token}'
            )

    def _account(self) -> dict[str, Any]:
        if self.accounts is None or not self.access_token:
            return {}
        return self.accounts.get_account(self.access_token) or {}

    def _build_fp(self) -> dict[str, str]:
        account = self._account()
        raw = account.get('fp')
        fingerprint = (
            {str(key).lower(): str(value) for key, value in raw.items()}
            if isinstance(raw, dict)
            else {}
        )
        for key in (
            'user-agent',
            'impersonate',
            'oai-device-id',
            'oai-session-id',
            'sec-ch-ua',
            'sec-ch-ua-mobile',
            'sec-ch-ua-platform',
        ):
            value = str(account.get(key) or '').strip()
            if value:
                fingerprint[key] = value
        fingerprint.setdefault('user-agent', DEFAULT_USER_AGENT)
        fingerprint.setdefault('impersonate', 'chrome110')
        fingerprint.setdefault('oai-device-id', new_uuid())
        fingerprint.setdefault('oai-session-id', new_uuid())
        fingerprint.setdefault('sec-ch-ua', DEFAULT_SEC_CH_UA)
        fingerprint.setdefault('sec-ch-ua-mobile', '?0')
        fingerprint.setdefault('sec-ch-ua-platform', '"Windows"')
        return fingerprint

    def _build_session_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            'impersonate': self.fp['impersonate'],
            'verify': True,
        }
        account = self._account()
        account_proxy = (
            str(account.get('proxy') or '').strip()
            if account.get('proxy_enabled')
            else ''
        )
        proxy = normalize_proxy_url(account_proxy or self.config.proxy)
        if proxy:
            kwargs['proxy'] = proxy
        return kwargs

    def _create_session(self) -> Any:
        try:
            from curl_cffi import (  # noqa: PLC0415 — optional TLS transport
                requests,
            )
        except ImportError as exc:
            raise OptionalDependencyError(
                'curl_cffi',
                'ChatGPT Web backend',
            ) from exc
        return requests.Session(**self._build_session_kwargs())

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> OpenAIBackendAPI:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def _headers(
        self,
        path: str,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers = dict(self.session.headers)
        headers['X-OpenAI-Target-Path'] = path
        headers['X-OpenAI-Target-Route'] = path
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _extract_quota_and_restore_at(
        limits_progress: list[Any],
    ) -> tuple[int, str | None, bool]:
        for item in limits_progress:
            if isinstance(item, dict) and item.get('feature_name') == 'image_gen':
                return (
                    int(item.get('remaining') or 0),
                    str(item.get('reset_after') or '') or None,
                    False,
                )
        return 0, None, True

    def _ensure_response_ok(
        self,
        response: Any,
        path: str,
        context: str = '',
    ) -> None:
        status = int(getattr(response, 'status_code', 0) or 0)
        if self.access_token and status == 401:
            close = getattr(response, 'close', None)
            if callable(close):
                close()
            raise InvalidAccessTokenError(f'{path} failed: HTTP 401')
        if is_risk_control_response(response):
            close = getattr(response, 'close', None)
            if callable(close):
                close()
            raise RiskControlError(f'{context or path} HTTP {status}')
        ensure_ok(response, context or path)

    def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        response = self.session.request(
            method,
            self.base_url + path,
            headers=self._headers(path),
            timeout=20,
            **kwargs,
        )
        self._ensure_response_ok(response, path)
        return response.json()

    def _get_me(self) -> dict[str, Any]:
        return self._request_json('GET', '/backend-api/me')

    def _get_conversation_init(self) -> dict[str, Any]:
        return self._request_json(
            'POST',
            '/backend-api/conversation/init',
            json={
                'gizmo_id': None,
                'requested_default_model': None,
                'conversation_id': None,
                'timezone_offset_min': -480,
            },
        )

    def _get_default_account(self) -> dict[str, Any]:
        path = '/backend-api/accounts/check/v4-2023-04-27'
        payload = self._request_json(
            'GET',
            path,
            params={'timezone_offset_min': -480},
        )
        return ((payload.get('accounts') or {}).get('default') or {}).get(
            'account'
        ) or {}

    def get_user_info(self) -> dict[str, Any]:
        if not self.access_token:
            raise CredentialRequiredError()
        with ThreadPoolExecutor(max_workers=3) as executor:
            me_future = executor.submit(self._get_me)
            init_future = executor.submit(self._get_conversation_init)
            account_future = executor.submit(self._get_default_account)
            me = me_future.result()
            init = init_future.result()
            default_account = account_future.result()
        plan_type = str(default_account.get('plan_type') or 'free')
        limits = init.get('limits_progress')
        limits = limits if isinstance(limits, list) else []
        quota, restore_at, unknown = self._extract_quota_and_restore_at(limits)
        status = '限流' if quota == 0 else '正常'
        if unknown and plan_type.lower() != 'free':
            status = '正常'
        return {
            'email': me.get('email'),
            'user_id': me.get('id'),
            'type': plan_type,
            'quota': quota,
            'image_quota_unknown': unknown,
            'limits_progress': limits,
            'default_model_slug': init.get('default_model_slug'),
            'restore_at': restore_at,
            'status': status,
        }

    def _bootstrap_headers(self) -> dict[str, str]:
        return {
            'User-Agent': self.user_agent,
            'Accept': (
                'text/html,application/xhtml+xml,application/xml;q=0.9,'
                'image/avif,image/webp,*/*;q=0.8'
            ),
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Sec-Ch-Ua': self.session.headers['Sec-Ch-Ua'],
            'Sec-Ch-Ua-Mobile': self.session.headers['Sec-Ch-Ua-Mobile'],
            'Sec-Ch-Ua-Platform': self.session.headers['Sec-Ch-Ua-Platform'],
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Sec-Fetch-User': '?1',
            'Upgrade-Insecure-Requests': '1',
        }

    def _build_requirements(
        self,
        data: dict[str, Any],
        source_p: str = '',
    ) -> ChatRequirements:
        if (data.get('arkose') or {}).get('required'):
            raise RiskControlError('arkose')
        turnstile = data.get('turnstile') or {}
        if (
            turnstile.get('required')
            and not captcha_config.is_captcha_auto_solve_enabled()
        ):
            raise RiskControlError('turnstile')
        proof_token = ''
        proof = data.get('proofofwork') or {}
        if proof.get('required'):
            proof_token = build_proof_token(
                proof.get('seed', ''),
                proof.get('difficulty', ''),
                self.user_agent,
                script_sources=self.pow_script_sources,
                data_build=self.pow_data_build,
            )
        turnstile_token = ''
        if turnstile.get('required') and turnstile.get('dx'):
            turnstile_token = (
                solve_turnstile_token(
                    turnstile['dx'],
                    source_p,
                )
                or ''
            )
        return ChatRequirements(
            token=data.get('token', ''),
            proof_token=proof_token,
            turnstile_token=turnstile_token,
            so_token=data.get('so_token', ''),
            raw_finalize=data,
        )

    def _conversation_headers(
        self,
        path: str,
        requirements: ChatRequirements,
    ) -> dict[str, str]:
        headers = {
            'Accept': 'text/event-stream',
            'Content-Type': 'application/json',
            'OpenAI-Sentinel-Chat-Requirements-Token': requirements.token,
        }
        if requirements.proof_token:
            headers['OpenAI-Sentinel-Proof-Token'] = requirements.proof_token
        if requirements.turnstile_token:
            headers['OpenAI-Sentinel-Turnstile-Token'] = (
                requirements.turnstile_token
            )
        if requirements.so_token:
            headers['OpenAI-Sentinel-SO-Token'] = requirements.so_token
        return self._headers(path, headers)

    def _api_messages_to_conversation_messages(
        self,
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return [
            build_conversation_message(
                self,
                item.get('role', 'user'),
                item.get('content', ''),
                new_uuid=new_uuid,
            )
            for item in messages
        ]

    def _conversation_payload(
        self,
        messages: list[dict[str, Any]],
        model: str,
        timezone: str,
        conversation_id: str | None = None,
        parent_message_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'action': 'next',
            'messages': self._api_messages_to_conversation_messages(messages),
            'model': model,
            'parent_message_id': parent_message_id or new_uuid(),
            'conversation_mode': {'kind': 'primary_assistant'},
            'conversation_origin': None,
            'force_paragen': False,
            'force_paragen_model_slug': '',
            'force_rate_limit': False,
            'force_use_sse': True,
            'history_and_training_disabled': False,
            'reset_rate_limits': False,
            'suggestions': [],
            'supported_encodings': [],
            'system_hints': [],
            'timezone': timezone,
            'timezone_offset_min': -480,
            'variant_purpose': 'comparison_implicit',
            'websocket_request_id': new_uuid(),
            'client_contextual_info': {
                'is_dark_mode': False,
                'time_since_loaded': 120,
                'page_height': 900,
                'page_width': 1400,
                'pixel_ratio': 2,
                'screen_height': 1440,
                'screen_width': 2560,
            },
        }
        if conversation_id:
            payload['conversation_id'] = conversation_id
        return payload

    def stream_conversation(
        self,
        messages: list[dict[str, Any]] | None = None,
        model: str = 'auto',
        prompt: str = '',
        images: list[str] | None = None,
        system_hints: list[str] | None = None,
        image_quality: str | None = None,
        conversation_id: str | None = None,
        parent_message_id: str | None = None,
    ) -> Iterator[str]:
        self.config.require_external()
        system_hints = system_hints or []
        if 'picture_v2' in system_hints:
            yield from self._stream_picture_conversation(
                prompt,
                model,
                images or [],
                image_quality or 'medium',
                conversation_id,
                parent_message_id,
            )
            return
        normalized = messages or [{'role': 'user', 'content': prompt}]
        self._bootstrap()
        requirements = self._get_chat_requirements()
        path, timezone = self._chat_target()
        payload = self._conversation_payload(
            normalized,
            model,
            timezone,
            conversation_id=conversation_id,
            parent_message_id=parent_message_id,
        )
        response = self.session.post(
            self.base_url + path,
            headers=self._conversation_headers(path, requirements),
            json=payload,
            timeout=300,
            stream=True,
        )
        self._ensure_response_ok(response, path)
        try:
            for item in iter_sse_payloads(response):
                self._track_stream_ids(item)
                yield item
        finally:
            response.close()
            self._generate_conversation_title()

    def _stream_picture_conversation(
        self,
        prompt: str,
        model: str,
        images: list[str],
        quality: str = 'medium',
        conversation_id: str | None = None,
        parent_message_id: str | None = None,
    ) -> Iterator[str]:
        try:
            yield from super()._stream_picture_conversation(
                prompt,
                model,
                images,
                quality,
                conversation_id,
                parent_message_id,
            )
        except RuntimeError as exc:
            if (
                not isinstance(exc, InvalidAccessTokenError)
                and self.access_token
                and re.search(r'\bstatus\s*=\s*401\b', str(exc).lower())
            ):
                raise InvalidAccessTokenError(str(exc)) from exc
            if is_risk_control_error(exc) and not isinstance(
                exc,
                RiskControlError,
            ):
                raise RiskControlError(str(exc)[:160]) from exc
            raise

    def _track_stream_ids(self, payload: str) -> None:
        if not isinstance(payload, str) or not payload.startswith('{'):
            return
        try:
            event = json.loads(payload)
        except (ValueError, TypeError):
            return
        if not isinstance(event, dict):
            return
        if event.get('conversation_id'):
            self.last_conversation_id = str(event['conversation_id'])
        message = event.get('message')
        if isinstance(message, dict) and message.get('id'):
            self.last_parent_message_id = str(message['id'])

    def _generate_conversation_title(self) -> None:
        if not (self.last_conversation_id and self.last_parent_message_id):
            return
        path = (
            '/backend-api/conversation/gen_title/'
            f'{self.last_conversation_id}'
        )
        try:
            self.session.post(
                self.base_url + path,
                headers=self._headers(
                    path,
                    {'Content-Type': 'application/json'},
                ),
                json={'message_id': self.last_parent_message_id},
                timeout=5,
            )
        except Exception:
            return

    def _bootstrap(self) -> None:
        response = self.session.get(
            self.base_url + '/',
            headers=self._bootstrap_headers(),
            timeout=30,
        )
        self._ensure_response_ok(response, '/', 'bootstrap')
        scripts, data_build = parse_pow_resources(response.text)
        self.pow_script_sources = scripts or [DEFAULT_POW_SCRIPT]
        self.pow_data_build = data_build

    def _get_chat_requirements(self) -> ChatRequirements:
        authenticated = bool(self.access_token)
        path = (
            '/backend-api/sentinel/chat-requirements'
            if authenticated
            else '/backend-anon/sentinel/chat-requirements'
        )
        context = (
            'auth_chat_requirements'
            if authenticated
            else 'noauth_chat_requirements'
        )
        body = {
            'p': build_legacy_requirements_token(
                self.user_agent,
                self.pow_script_sources,
                self.pow_data_build,
            ),
        }
        response = self.session.post(
            self.base_url + path,
            headers=self._headers(path, {'Content-Type': 'application/json'}),
            json=body,
            timeout=30,
        )
        self._ensure_response_ok(response, path, context)
        requirements = self._build_requirements(
            response.json(),
            '' if authenticated else body['p'],
        )
        if not requirements.token:
            message = (
                'missing auth chat requirements token'
                if authenticated
                else 'missing chat requirements token'
            )
            raise RuntimeError(f'{message}: {requirements.raw_finalize}')
        return requirements

    def _chat_target(self) -> tuple[str, str]:
        if self.access_token:
            return '/backend-api/conversation', 'Asia/Shanghai'
        return '/backend-anon/conversation', 'America/Los_Angeles'

    def list_models(self) -> dict[str, Any]:
        self.config.require_external()
        self._bootstrap()
        authenticated = bool(self.access_token)
        path = (
            '/backend-api/models?history_and_training_disabled=false'
            if authenticated
            else '/backend-anon/models?iim=false&is_gizmo=false'
        )
        route = '/backend-api/models' if authenticated else '/backend-anon/models'
        response = self.session.get(
            self.base_url + path,
            headers=self._headers(route),
            timeout=30,
        )
        self._ensure_response_ok(response, route, 'models')
        data = []
        seen = set()
        for item in response.json().get('models', []):
            if not isinstance(item, dict):
                continue
            slug = str(item.get('slug') or '').strip()
            if not slug or slug in seen:
                continue
            seen.add(slug)
            data.append({
                'id': slug,
                'object': 'model',
                'created': int(item.get('created') or 0),
                'owned_by': str(item.get('owned_by') or 'chatgpt'),
                'permission': [],
                'root': slug,
                'parent': None,
            })
        data.sort(key=lambda item: item['id'])
        return {'object': 'list', 'data': data}
