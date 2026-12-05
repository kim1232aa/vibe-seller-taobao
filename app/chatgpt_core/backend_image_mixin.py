from __future__ import annotations

import base64
from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path
import random
import re
import time
from typing import Any

from .errors import ImagePollTimeoutError, RetrySentinelError
from .utils.helper import ensure_ok, iter_sse_payloads, new_uuid

FILE_SERVICE_ID_RE = re.compile(r'file-service://([A-Za-z0-9_-]+)')
REAL_IMAGE_FILE_ID_RE = re.compile(r'\bfile_00000000[a-f0-9]{24}\b')
SEDIMENT_ID_RE = re.compile(r'sediment://([A-Za-z0-9_-]+)')
RETRY_SENTINEL_FAILURE_RE = re.compile(
    r'\bretry\s+sentinel\s+failure\b',
    re.IGNORECASE,
)
IMAGE_STREAM_CONNECT_TIMEOUT_SECONDS = 15
IMAGE_STREAM_IDLE_TIMEOUT_SECONDS = 45
IMAGE_STREAM_TOTAL_TIMEOUT_MS = 180_000
UPLOAD_PACING_SECONDS = 0.5
TRANSIENT_POLL_STATUSES = {429, 500, 502, 503, 504}
STATUS_FROM_ERROR_RE = re.compile(r'status=(\d+)')


def local_image_path(image: str) -> Path | None:
    """Resolve a short single-line string to an existing local image file."""
    if (
        image
        and len(image) < 512
        and not image.startswith('data:')
        and '\n' not in image
        and '\r' not in image
    ):
        file_path = Path(os.path.expanduser(image))
        if file_path.exists() and file_path.is_file():
            return file_path
    return None


def _curl_total_timeout_option() -> Any | None:
    try:
        from curl_cffi import CurlOpt  # noqa: PLC0415 — optional TLS transport
    except ImportError:
        return None
    return CurlOpt.TIMEOUT_MS


@contextmanager
def image_stream_total_timeout(session: Any):
    """Cap the whole image stream, then restore the session's own ceiling."""
    curl_options = getattr(session, 'curl_options', None)
    option = _curl_total_timeout_option()
    if option is None or not isinstance(curl_options, dict):
        yield
        return
    missing = object()
    previous = curl_options.get(option, missing)
    curl_options[option] = IMAGE_STREAM_TOTAL_TIMEOUT_MS
    try:
        yield
    finally:
        if previous is missing:
            curl_options.pop(option, None)
        else:
            curl_options[option] = previous


class ImageBackendMixin:
    def _image_model_slug(self, model: str) -> str:
        model = str(model or '').strip()
        if not model:
            return 'auto'
        if model in {'gpt-image-2', 'codex-gpt-image-2'}:
            return model
        return 'auto'

    def _image_headers(
        self,
        path: str,
        requirements: Any,
        conduit_token: str = '',
        accept: str = '*/*',
    ) -> dict[str, str]:
        headers = {
            'Content-Type': 'application/json',
            'Accept': accept,
            'OpenAI-Sentinel-Chat-Requirements-Token': requirements.token,
        }
        if requirements.proof_token:
            headers['OpenAI-Sentinel-Proof-Token'] = requirements.proof_token
        if conduit_token:
            headers['X-Conduit-Token'] = conduit_token
        if accept == 'text/event-stream':
            headers['X-Oai-Turn-Trace-Id'] = new_uuid()
        return self._headers(path, headers)

    def _prepare_image_conversation(
        self,
        prompt: str,
        requirements: Any,
        model: str,
        quality: str = 'medium',
        conversation_id: str | None = None,
        parent_message_id: str | None = None,
    ) -> str:
        path = '/backend-api/f/conversation/prepare'
        payload = {
            'action': 'next',
            'fork_from_shared_post': False,
            'parent_message_id': parent_message_id or new_uuid(),
            'model': self._image_model_slug(model),
            'client_prepare_state': 'success',
            'timezone_offset_min': -480,
            'timezone': 'Asia/Shanghai',
            'conversation_mode': {'kind': 'primary_assistant'},
            'system_hints': ['picture_v2'],
            'metadata': {'image_generation_quality': quality},
            'partial_query': {
                'id': new_uuid(),
                'author': {'role': 'user'},
                'content': {'content_type': 'text', 'parts': [prompt]},
                'metadata': {'image_generation_quality': quality},
            },
            'supports_buffering': True,
            'supported_encodings': ['v1'],
            'client_contextual_info': {'app_name': 'chatgpt.com'},
        }
        if conversation_id:
            payload['conversation_id'] = conversation_id
        response = self.session.post(
            self.base_url + path,
            headers=self._image_headers(path, requirements),
            json=payload,
            timeout=60,
        )
        ensure_ok(response, path)
        return str(response.json().get('conduit_token') or '')

    @staticmethod
    def _decode_image_base64(image: str) -> bytes:
        file_path = local_image_path(image)
        if file_path is not None:
            return file_path.read_bytes()
        payload = (
            image.split(',', 1)[1]
            if image.startswith('data:') and ',' in image
            else image
        )
        return base64.b64decode(payload)

    @staticmethod
    def _mime_from_data_url(value: str) -> str:
        if not isinstance(value, str) or not value.startswith('data:'):
            return ''
        header, _, _ = value.partition(',')
        return header.split(';', 1)[0].removeprefix('data:') or ''

    def _upload_image(
        self,
        image: str,
        file_name: str = 'image.png',
    ) -> dict[str, Any]:
        from PIL import Image  # noqa: PLC0415 — Pillow is an optional extra

        data = self._decode_image_base64(image)
        file_path = local_image_path(image)
        if file_path is not None:
            file_name = file_path.name
        with Image.open(BytesIO(data)) as opened:
            width, height = opened.size
            mime_type = Image.MIME.get(opened.format, 'image/png')
        path = '/backend-api/files'
        response = self.session.post(
            self.base_url + path,
            headers=self._headers(path, {
                'Content-Type': 'application/json',
                'Accept': 'application/json',
            }),
            json={
                'file_name': file_name,
                'file_size': len(data),
                'use_case': 'multimodal',
                'width': width,
                'height': height,
            },
            timeout=60,
        )
        ensure_ok(response, path)
        metadata = response.json()
        getattr(self, 'sleep', time.sleep)(UPLOAD_PACING_SECONDS)
        response = self.session.put(
            metadata['upload_url'],
            headers={
                'Content-Type': mime_type,
                'x-ms-blob-type': 'BlockBlob',
                'x-ms-version': '2020-04-08',
                'Origin': self.base_url,
                'Referer': self.base_url + '/',
                'User-Agent': self.user_agent,
                'Accept': 'application/json, text/plain, */*',
                'Accept-Language': 'en-US,en;q=0.8',
            },
            data=data,
            timeout=120,
        )
        ensure_ok(response, 'image_upload')
        path = f'/backend-api/files/{metadata["file_id"]}/uploaded'
        response = self.session.post(
            self.base_url + path,
            headers=self._headers(path, {
                'Content-Type': 'application/json',
                'Accept': 'application/json',
            }),
            data='{}',
            timeout=60,
        )
        ensure_ok(response, path)
        return {
            'file_id': metadata['file_id'],
            'file_name': file_name,
            'file_size': len(data),
            'mime_type': mime_type,
            'width': width,
            'height': height,
        }

    def _start_image_generation(
        self,
        prompt: str,
        requirements: Any,
        conduit_token: str,
        model: str,
        references: list[dict[str, Any]] | None = None,
        quality: str = 'medium',
        conversation_id: str | None = None,
        parent_message_id: str | None = None,
    ) -> Any:
        references = references or []
        parts = [{
            'content_type': 'image_asset_pointer',
            'asset_pointer': f'file-service://{item["file_id"]}',
            'width': item['width'],
            'height': item['height'],
            'size_bytes': item['file_size'],
        } for item in references]
        parts.append(prompt)
        content = (
            {'content_type': 'multimodal_text', 'parts': parts}
            if references
            else {'content_type': 'text', 'parts': [prompt]}
        )
        metadata = {
            'developer_mode_connector_ids': [],
            'selected_github_repos': [],
            'selected_all_github_repos': False,
            'system_hints': ['picture_v2'],
            'serialization_metadata': {'custom_symbol_offsets': []},
            'image_generation_quality': quality,
        }
        if references:
            metadata['attachments'] = [{
                'id': item['file_id'],
                'mimeType': item['mime_type'],
                'name': item['file_name'],
                'size': item['file_size'],
                'width': item['width'],
                'height': item['height'],
            } for item in references]
        payload = {
            'action': 'next',
            'messages': [{
                'id': new_uuid(),
                'author': {'role': 'user'},
                'create_time': time.time(),
                'content': content,
                'metadata': metadata,
            }],
            'parent_message_id': parent_message_id or new_uuid(),
            'model': self._image_model_slug(model),
            'client_prepare_state': 'sent',
            'timezone_offset_min': -480,
            'timezone': 'Asia/Shanghai',
            'conversation_mode': {'kind': 'primary_assistant'},
            'enable_message_followups': True,
            'system_hints': ['picture_v2'],
            'image_generation_quality': quality,
            'supports_buffering': True,
            'supported_encodings': ['v1'],
            'client_contextual_info': {
                'is_dark_mode': False,
                'time_since_loaded': 1200,
                'page_height': 1072,
                'page_width': 1724,
                'pixel_ratio': 1.2,
                'screen_height': 1440,
                'screen_width': 2560,
                'app_name': 'chatgpt.com',
            },
            'paragen_cot_summary_display_override': 'allow',
            'force_parallel_switch': 'auto',
            'history_and_training_disabled': False,
        }
        if conversation_id:
            payload['conversation_id'] = conversation_id
        path = '/backend-api/f/conversation'
        with image_stream_total_timeout(self.session):
            response = self.session.post(
                self.base_url + path,
                headers=self._image_headers(
                    path,
                    requirements,
                    conduit_token,
                    'text/event-stream',
                ),
                json=payload,
                timeout=(
                    IMAGE_STREAM_CONNECT_TIMEOUT_SECONDS,
                    IMAGE_STREAM_IDLE_TIMEOUT_SECONDS,
                ),
                stream=True,
            )
        ensure_ok(response, path)
        return response

    def _get_conversation(self, conversation_id: str) -> dict[str, Any]:
        path = f'/backend-api/conversation/{conversation_id}'
        response = self.session.get(
            self.base_url + path,
            headers=self._headers(path, {'Accept': 'application/json'}),
            timeout=60,
        )
        ensure_ok(response, path)
        return response.json()

    def get_current_node(self, conversation_id: str) -> str | None:
        if not conversation_id:
            return None
        try:
            return self._get_conversation(conversation_id).get('current_node')
        except Exception:
            return None

    @staticmethod
    def _add_unique(values: list[str], candidates: list[str]) -> None:
        for candidate in candidates:
            if candidate and candidate not in values:
                values.append(candidate)

    @classmethod
    def _extract_image_reference_ids(
        cls,
        payload: Any,
    ) -> tuple[list[str], list[str]]:
        file_ids: list[str] = []
        sediment_ids: list[str] = []

        def walk(value: Any) -> None:
            if isinstance(value, str):
                cls._add_unique(file_ids, FILE_SERVICE_ID_RE.findall(value))
                cls._add_unique(file_ids, REAL_IMAGE_FILE_ID_RE.findall(value))
                cls._add_unique(
                    sediment_ids,
                    SEDIMENT_ID_RE.findall(value),
                )
            elif isinstance(value, dict):
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(payload)
        return file_ids, sediment_ids

    @classmethod
    def _has_image_asset_pointer(cls, payload: Any) -> bool:
        if isinstance(payload, dict):
            if payload.get('content_type') == 'image_asset_pointer':
                return True
            if str(payload.get('asset_pointer') or '').startswith(
                ('file-service://', 'sediment://')
            ):
                return True
            return any(cls._has_image_asset_pointer(item) for item in payload.values())
        if isinstance(payload, list):
            return any(cls._has_image_asset_pointer(item) for item in payload)
        return False

    def _extract_image_tool_records(
        self,
        data: dict[str, Any],
    ) -> list[dict[str, Any]]:
        records = []
        for message_id, node in (data.get('mapping') or {}).items():
            message = (node or {}).get('message') or {}
            author = message.get('author') or {}
            metadata = message.get('metadata') or {}
            content = message.get('content') or {}
            role = str(author.get('role') or '').lower()
            if role not in {'tool', 'assistant'}:
                continue
            is_image = metadata.get('async_task_type') == 'image_gen'
            has_pointer = (
                self._has_image_asset_pointer(content)
                or self._has_image_asset_pointer(metadata)
            )
            if role == 'assistant' and not (is_image or has_pointer):
                continue
            file_ids, sediment_ids = self._extract_image_reference_ids({
                'content': content,
                'metadata': metadata,
            })
            if not is_image and not has_pointer and not file_ids and not sediment_ids:
                continue
            records.append({
                'message_id': message_id,
                'create_time': message.get('create_time') or 0,
                'file_ids': file_ids,
                'sediment_ids': sediment_ids,
            })
        return sorted(records, key=lambda item: item['create_time'])

    def _poll_image_results(
        self,
        conversation_id: str,
        timeout_secs: float = 120.0,
        initial_file_ids: list[str] | None = None,
        initial_sediment_ids: list[str] | None = None,
        stop_checker: Any = None,
    ) -> tuple[list[str], list[str]]:
        clock = getattr(self, 'clock', time.time)
        sleeper = getattr(self, 'sleep', time.sleep)
        started = clock()
        attempt = 0
        file_ids: list[str] = []
        sediment_ids: list[str] = []
        self._add_unique(file_ids, initial_file_ids or [])
        self._add_unique(sediment_ids, initial_sediment_ids or [])
        last_hit = None

        def remaining() -> float:
            return timeout_secs - (clock() - started)

        def interruptible_sleep(seconds: float) -> None:
            deadline = clock() + max(0.0, seconds)
            while clock() < deadline:
                if stop_checker and stop_checker():
                    raise InterruptedError('用户中止任务')
                sleeper(min(0.25, max(0.0, deadline - clock())))

        def retry_sleep() -> bool:
            wait = min(
                (2 ** min(attempt, 4)) + random.uniform(0, 0.5),
                16.0,
                max(0.0, remaining()),
            )
            if wait <= 0:
                return False
            interruptible_sleep(wait)
            return True

        initial_wait = self.config.image_poll_initial_wait_seconds
        if file_ids or sediment_ids:
            interruptible_sleep(min(2.0, max(0.0, remaining())))
        elif initial_wait:
            wait = min(
                initial_wait + random.uniform(0, 1.0),
                max(0.0, remaining()),
            )
            interruptible_sleep(wait)
        while remaining() > 0:
            if stop_checker and stop_checker():
                raise InterruptedError('用户中止任务')
            attempt += 1
            try:
                conversation = self._get_conversation(conversation_id)
            except RuntimeError as exc:
                status = self._transient_status_from_error(exc)
                if status in TRANSIENT_POLL_STATUSES and retry_sleep():
                    continue
                if self._is_transport_error(exc) and retry_sleep():
                    continue
                raise
            for record in self._extract_image_tool_records(conversation):
                self._add_unique(file_ids, record['file_ids'])
                self._add_unique(sediment_ids, record['sediment_ids'])
            if file_ids or sediment_ids:
                hit = (tuple(file_ids), tuple(sediment_ids))
                if hit == last_hit:
                    return file_ids, sediment_ids
                last_hit = hit
                interruptible_sleep(min(2.0, max(0.0, remaining())))
                continue
            wait = min(
                self.config.image_poll_interval_seconds,
                max(0.0, remaining()),
            )
            if wait <= 0:
                break
            interruptible_sleep(wait)
        raise ImagePollTimeoutError(
            f'ChatGPT 生图超时（已等待 {timeout_secs} 秒），请稍后重试或换账号。'
        )

    @staticmethod
    def _transient_status_from_error(error: Exception) -> int | None:
        match = STATUS_FROM_ERROR_RE.search(str(error))
        if not match:
            return None
        try:
            return int(match.group(1))
        except ValueError:
            return None

    def _is_transport_error(self, error: Exception) -> bool:
        name = type(error).__name__.lower()
        if any(
            marker in name
            for marker in ('connection', 'timeout', 'requestexception')
        ):
            return True
        text = str(error).lower()
        return any(
            marker in text
            for marker in ('curl:', 'connection error', 'timed out')
        )

    def _get_file_download_url(self, file_id: str) -> str:
        path = f'/backend-api/files/{file_id}/download'
        response = self.session.get(
            self.base_url + path,
            headers=self._headers(path, {'Accept': 'application/json'}),
            timeout=60,
        )
        ensure_ok(response, path)
        data = response.json()
        return str(data.get('download_url') or data.get('url') or '')

    def _get_attachment_download_url(
        self,
        conversation_id: str,
        attachment_id: str,
    ) -> str:
        path = (
            f'/backend-api/conversation/{conversation_id}'
            f'/attachment/{attachment_id}/download'
        )
        response = self.session.get(
            self.base_url + path,
            headers=self._headers(path, {'Accept': 'application/json'}),
            timeout=60,
        )
        ensure_ok(response, path)
        data = response.json()
        return str(data.get('download_url') or data.get('url') or '')

    def _resolve_image_urls(
        self,
        conversation_id: str,
        file_ids: list[str],
        sediment_ids: list[str],
    ) -> list[str]:
        urls = []
        for file_id in file_ids:
            if file_id == 'file_upload':
                continue
            try:
                url = self._get_file_download_url(file_id)
            except Exception:
                continue
            if url:
                urls.append(url)
        if urls or not conversation_id:
            return urls
        for sediment_id in sediment_ids:
            try:
                url = self._get_attachment_download_url(
                    conversation_id,
                    sediment_id,
                )
            except Exception:
                continue
            if url:
                urls.append(url)
        return urls

    def resolve_conversation_image_urls(
        self,
        conversation_id: str,
        file_ids: list[str],
        sediment_ids: list[str],
        poll: bool = True,
        stop_checker: Any = None,
    ) -> list[str]:
        file_ids = [item for item in file_ids if item != 'file_upload']
        sediment_ids = list(sediment_ids)
        if poll and conversation_id:
            try:
                polled = self._poll_image_results(
                    conversation_id,
                    self.config.image_poll_timeout_seconds,
                    file_ids,
                    sediment_ids,
                    stop_checker,
                )
            except InterruptedError:
                raise
            except ImagePollTimeoutError:
                if not file_ids and not sediment_ids:
                    raise
            except Exception:
                if not file_ids and not sediment_ids:
                    raise
            else:
                self._add_unique(file_ids, polled[0])
                self._add_unique(sediment_ids, polled[1])
        return self._resolve_image_urls(
            conversation_id,
            file_ids,
            sediment_ids,
        )

    def download_image_bytes(self, urls: list[str]) -> list[bytes]:
        images = []
        for url in urls:
            response = self.session.get(url, timeout=120)
            ensure_ok(response, 'image_download')
            images.append(response.content)
        return images

    def _stream_picture_conversation(
        self,
        prompt: str,
        model: str,
        images: list[str],
        quality: str = 'medium',
        conversation_id: str | None = None,
        parent_message_id: str | None = None,
    ):
        if not self.access_token:
            raise RuntimeError('access_token is required for image endpoints')
        references = [
            self._upload_image(image, f'image_{index}.png')
            for index, image in enumerate(images, start=1)
        ]
        max_retries = max(0, int(self.config.image_sentinel_max_retries))
        for attempt in range(max_retries + 1):
            response = None
            emitted = False
            try:
                self._bootstrap()
                requirements = self._get_chat_requirements()
                conduit = self._prepare_image_conversation(
                    prompt,
                    requirements,
                    model,
                    quality,
                    conversation_id,
                    parent_message_id,
                )
                response = self._start_image_generation(
                    prompt,
                    requirements,
                    conduit,
                    model,
                    references,
                    quality,
                    conversation_id,
                    parent_message_id,
                )
                for payload in iter_sse_payloads(response):
                    if not emitted and RETRY_SENTINEL_FAILURE_RE.search(payload):
                        raise RetrySentinelError(payload)
                    emitted = True
                    yield payload
                return
            except Exception as exc:
                can_retry = (
                    attempt < max_retries
                    and not emitted
                    and RETRY_SENTINEL_FAILURE_RE.search(str(exc)) is not None
                )
                if not can_retry:
                    raise
            finally:
                if response is not None:
                    response.close()
