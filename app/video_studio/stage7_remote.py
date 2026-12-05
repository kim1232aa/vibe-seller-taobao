"""Stage 7 remote video generation: submit, persist task id, poll, download.

Ported from the upstream workbench ``internal/stage7`` (client.go, service.go,
image.go). The upstream task id is stored on the project *before* polling so a
restart resumes the same task instead of submitting (and billing) again.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote, urlsplit
from weakref import WeakValueDictionary

import httpx
from PIL import Image, ImageOps

from app.video_studio import VideoStudioError, storage, video_versions
from app.video_studio.schemas import RemoteTaskRecord, VideoState

STEP = 'stage7'
_RUN_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
PROVIDER = 'stage7_remote'
DEFAULT_BASE_URL = 'https://video.example.com'
MAX_BODY_BYTES = 1024 * 1024
MAX_MODELS_BODY_BYTES = 8 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 1024 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 15 * 60.0
MAX_REFERENCE_IMAGES = 9
MAX_EDGE = 1280
JPEG_QUALITY = 70
LOCAL_VIDEO_MODEL = 'taobao-main-video'
FALLBACK_VIDEO_MODELS = ('seedance-2.5', 'seedance-2.0')
VALID_MODELS = FALLBACK_VIDEO_MODELS
VALID_PROTOCOLS = ('auto', 'seedance', 'openai_videos')
MODEL_ID_RE = re.compile(r'^[A-Za-z0-9._:-]{1,80}$')
VALID_RATIOS = ('9:16', '16:9', '1:1')
OPENAI_VALID_RATIOS = ('9:16', '16:9')
VALID_DURATIONS = ('5', '10', '15', '30')
_SIZE_FOR_RATIO = {'16:9': '1280x720', '9:16': '720x1280', '1:1': '1024x1024'}
_OPENAI_SIZE_FOR_RATIO = {'16:9': '1280x720', '9:16': '720x1280'}
_TASK_ID_KEYS = ('task_id', 'taskId', 'id')
_MESSAGE_KEYS = ('message', 'notice', 'detail')
_TASK_MESSAGE_KEYS = ('message', 'notice', 'fail_reason', 'detail')
_UNSAFE_NAME = re.compile(r'[^A-Za-z0-9._-]')


def is_valid_model_id(model: str) -> bool:
    cleaned = (model or '').strip()
    return bool(
        cleaned and '..' not in cleaned and MODEL_ID_RE.fullmatch(cleaned)
    )


def validate_model_id(model: str) -> str:
    cleaned = (model or '').strip()
    if not is_valid_model_id(cleaned):
        raise VideoStudioError(
            'STAGE7_INVALID',
            '模型 ID 格式无效（仅允许字母、数字及 . _ : -，长度 1–80）',
            status_code=400,
        )
    return cleaned


def validate_protocol(protocol: str | None) -> str:
    cleaned = (protocol or 'auto').strip().lower()
    if cleaned not in VALID_PROTOCOLS:
        raise VideoStudioError(
            'STAGE7_INVALID',
            f'协议无效（可选：{" / ".join(VALID_PROTOCOLS)}）',
            status_code=400,
        )
    return cleaned


def resolve_protocol(model: str, protocol: str = 'auto') -> str:
    proto = validate_protocol(protocol)
    if proto in ('seedance', 'openai_videos'):
        return proto
    if (model or '').strip().lower().startswith('seedance-'):
        return 'seedance'
    return 'openai_videos'


@dataclass(frozen=True)
class RemoteVideoConfig:
    base_url: str
    api_key: str
    protocol: str = 'auto'

    @classmethod
    def from_env(cls) -> RemoteVideoConfig:
        raw_proto = (
            os.environ.get('VIDEO_API_PROTOCOL', '').strip().lower() or 'auto'
        )
        return cls(
            base_url=os.environ.get('VIDEO_API_BASE_URL', '').strip()
            or DEFAULT_BASE_URL,
            api_key=os.environ.get('VIDEO_API_KEY', '').strip(),
            protocol=raw_proto if raw_proto in VALID_PROTOCOLS else 'auto',
        )

    def validate(self) -> str:
        base = self.base_url.strip()
        if not base or not self.api_key.strip():
            raise _not_configured('视频接口未配置')
        parts = urlsplit(base)
        if parts.scheme.lower() not in ('http', 'https') or not parts.hostname:
            raise _not_configured('视频接口配置无效')
        if parts.username or parts.password:
            raise _not_configured('视频接口配置无效: 不得包含用户信息')
        if parts.query or parts.fragment:
            raise _not_configured('视频接口配置无效: 不得包含查询参数或片段')
        validate_protocol(self.protocol)
        return f'{parts.scheme.lower()}://{parts.netloc}'

    def video_path(self) -> str:
        return self.video_paths()[0]

    def video_paths(self) -> tuple[str, ...]:
        singular = '/v1/video/generations'
        if self._legacy_host():
            return (singular,)
        return ('/v1/videos/generations', singular)

    def task_path(self, task_id: str) -> str:
        return self.task_paths(task_id)[0]

    def task_paths(self, task_id: str) -> tuple[str, ...]:
        safe = quote(task_id, safe='')
        if self._legacy_host():
            return (f'/v1/videos/tasks/{safe}',)
        return (
            f'/v1/videos/generations/{safe}',
            f'/v1/video/generations/{safe}',
            f'/api/tasks/{safe}',
        )

    def models_path(self) -> str:
        return '/v1/models'

    def openai_videos_path(self) -> str:
        return '/v1/videos'

    def openai_video_path(self, task_id: str) -> str:
        safe = quote(task_id, safe='')
        return f'/v1/videos/{safe}'

    def openai_video_content_path(self, task_id: str) -> str:
        safe = quote(task_id, safe='')
        return f'/v1/videos/{safe}/content'

    def _legacy_host(self) -> bool:
        lowered = self.base_url.lower()
        return '345s.club' in lowered or 'jiasu' in lowered


@dataclass(frozen=True)
class RemoteVideoResult:
    task_id: str
    rel_path: str
    url: str
    message: str


def _not_configured(message: str) -> VideoStudioError:
    return VideoStudioError('STAGE7_NOT_CONFIGURED', message, status_code=409)


def _upstream(
    message: str, *, upstream: str = '', retryable: bool = False
) -> VideoStudioError:
    text = f'{message}：{upstream}' if upstream else message
    return VideoStudioError(
        'STAGE7_UPSTREAM',
        text,
        status_code=502,
        retryable=retryable,
        upstream_message=upstream,
    )


def normalize_status(value: Any) -> str:
    text = str(value or '').strip().lower()
    if text in ('succeeded', 'success', 'completed', 'complete', 'done'):
        return 'done'
    if text in ('failed', 'failure', 'error', 'cancelled', 'canceled'):
        return 'failed'
    if text in ('queued', 'pending', 'not_start', 'submitted', 'queue'):
        return 'queue'
    return 'run'


def _layers(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    layers = [payload]
    task = payload.get('task')
    if isinstance(task, dict):
        layers.append(task)
    data = payload.get('data')
    if isinstance(data, dict):
        layers.append(data)
        data_task = data.get('task')
        if isinstance(data_task, dict):
            layers.append(data_task)
    return layers


def _scalar(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ''
    if isinstance(value, (int, float)):
        return str(int(value))
    return value.strip() if isinstance(value, str) else ''


def extract_task_id(payload: Any) -> str:
    for layer in _layers(payload):
        for key in _TASK_ID_KEYS:
            found = _scalar(layer.get(key))
            if found:
                return found
    return ''


def extract_status(payload: Any) -> str:
    for layer in _layers(payload):
        status = layer.get('status')
        if isinstance(status, str) and status:
            return status
    return ''


def extract_progress(payload: Any) -> int:
    for layer in _layers(payload):
        raw = layer.get('progress')
        if isinstance(raw, bool) or raw is None:
            continue
        try:
            return int(float(str(raw).strip()))
        except ValueError:
            continue
    return 0


def _first_url(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip()
        return text if text.lower().startswith(('http://', 'https://')) else ''
    if isinstance(value, list):
        for item in value:
            found = _first_url(item)
            if found:
                return found
    if isinstance(value, dict):
        for key in (
            'url',
            'download_url',
            'file_url',
            'result_url',
            'video_url',
        ):
            found = _first_url(value.get(key))
            if found:
                return found
    return ''


def _first_list_item(value: Any) -> Any:
    return value[0] if isinstance(value, list) and value else None


def extract_url(payload: Any) -> str:
    layers = _layers(payload)
    candidates = []
    for layer in layers:
        data = _first_list_item(layer.get('data'))
        content = layer.get('content')
        candidates.append((
            layer.get('video_url'),
            data.get('url') if isinstance(data, dict) else None,
            content.get('video_url') if isinstance(content, dict) else None,
            _first_list_item(layer.get('outputs')),
        ))
    for field_values in zip(*candidates, strict=True):
        for value in field_values:
            found = _first_url(value)
            if found:
                return found
    for layer in layers:
        for key in ('file_urls', 'result_urls', 'files', 'result'):
            found = _first_url(layer.get(key))
            if found:
                return found
    return ''


def _failure_detail(layers: list[dict[str, Any]]) -> str:
    errors = [
        layer['error']
        for layer in layers
        if isinstance(layer.get('error'), dict)
    ]
    for key in ('message', 'code'):
        for error in errors:
            found = _scalar(error.get(key))
            if found:
                return found
    for layer in layers:
        found = _scalar(layer.get('fail_reason'))
        if found:
            return found
    return ''


def extract_message(payload: Any, status: str) -> str:
    layers = _layers(payload)
    if status == 'failed':
        detail = _failure_detail(layers)
        if detail:
            return detail
    for layer in layers:
        keys = _MESSAGE_KEYS if layer is payload else _TASK_MESSAGE_KEYS
        for key in keys:
            text = layer.get(key)
            if isinstance(text, str) and text.strip():
                return text.strip()
    return '视频生成失败' if status == 'failed' else ''


def upstream_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text.strip()[:500]
    detail = _failure_detail(_layers(body))
    if detail:
        return detail
    if isinstance(body, dict):
        for key in ('message', 'detail'):
            if isinstance(body.get(key), str) and body[key].strip():
                return body[key].strip()
    return ''


def compress_reference(path: Path) -> str:
    raw = path.read_bytes()
    if not raw:
        raise VideoStudioError(
            'STAGE7_INVALID', '参考图文件为空', status_code=400
        )
    try:
        with Image.open(io.BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source)
            if image.mode in ('RGBA', 'LA', 'P'):
                rgba = image.convert('RGBA')
                canvas = Image.new('RGB', rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[-1])
                image = canvas
            else:
                image = image.convert('RGB')
            if max(image.size) > MAX_EDGE:
                image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.BILINEAR)
            out = io.BytesIO()
            image.save(out, format='JPEG', quality=JPEG_QUALITY)
    except VideoStudioError:
        raise
    except Exception as exc:
        raise VideoStudioError(
            'STAGE7_INVALID', '参考图无效或不受支持', status_code=400
        ) from exc
    return 'data:image/jpeg;base64,' + base64.b64encode(out.getvalue()).decode()


async def _request(
    client: httpx.AsyncClient,
    config: RemoteVideoConfig,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None,
    failure: str,
    retries: int = 2,
    fallback_paths: tuple[str, ...] = (),
) -> tuple[Any, bytes]:
    origin = config.validate()
    headers = {
        'Authorization': f'Bearer {config.api_key.strip()}',
        'Accept': 'application/json',
        'Content-Type': 'application/json',
    }
    remaining_paths = iter(fallback_paths)
    last: VideoStudioError | None = None
    for attempt in range(retries + 1):
        try:
            while True:
                response = await client.request(
                    method,
                    origin + path,
                    json=body,
                    headers=headers,
                    timeout=60.0,
                )
                if response.status_code != 404:
                    break
                fallback_path = next(remaining_paths, None)
                if fallback_path is None:
                    break
                path = fallback_path
        except httpx.HTTPError as exc:
            last = _upstream('视频接口连接失败', retryable=True)
            last.__cause__ = exc
        else:
            if len(response.content) > MAX_BODY_BYTES:
                last = _upstream('视频接口响应超过大小限制', retryable=True)
            elif response.is_success:
                try:
                    return response.json(), response.content
                except ValueError:
                    return {}, response.content
            else:
                note = _redact_secret(
                    upstream_message(response) or f'HTTP {response.status_code}',
                    config.api_key.strip(),
                )
                retryable = (
                    response.status_code >= 500 or response.status_code == 429
                )
                last = _upstream(failure, upstream=note, retryable=retryable)
                last.detail_extra['http_status'] = response.status_code
                if not retryable:
                    raise last
        if attempt < retries:
            await asyncio.sleep(min(0.5 * (2**attempt), 5.0))
    assert last is not None
    raise last


def _save_record(
    project_id: str,
    *,
    task_id: str,
    status: str,
    message: str | None = None,
    output_path: str | None = None,
    ratio: str | None = None,
    request_hash: str = '',
    request_id: str = '',
) -> None:
    now = storage.now_iso()

    def _mutate(project):
        previous = project.remote_tasks.get(STEP)
        if previous and status != 'submitted' and previous.task_id != task_id:
            return project
        record = RemoteTaskRecord(
            input_hash=request_hash
            or (previous.input_hash if previous else ''),
            request_id=request_id
            or (
                previous.request_id
                if previous and previous.task_id == task_id
                else ''
            ),
            step=STEP,
            task_id=task_id,
            provider=PROVIDER,
            status=status,
            message=message,
            output_path=output_path,
            created_at=previous.created_at if previous else now,
            updated_at=now,
        )
        tasks = dict(project.remote_tasks)
        tasks[STEP] = record
        updated = project.model_copy(update={'remote_tasks': tasks})
        if status == 'completed' and output_path:
            return storage.select_video_output(
                updated,
                VideoState(
                    rel_path=output_path,
                    aspect_ratio=ratio or project.aspect_ratio,
                    resolution='720p',
                    input_hash=f'{PROVIDER}:{task_id}',
                    composed_at=now,
                ),
            )
        return updated

    storage.update_project_sync(project_id, _mutate)


def _redact_secret(text: str, secret: str) -> str:
    clean_secret = (secret or '').strip()
    if clean_secret and clean_secret in text:
        return text.replace(clean_secret, '***')
    return text


def _openai_failure_message(payload: Any) -> str:
    for layer in _layers(payload):
        err = layer.get('error')
        if isinstance(err, dict):
            code = _scalar(err.get('code'))
            msg = _scalar(err.get('message'))
            if code and msg:
                return f'{code}: {msg}' if code != msg else msg
            if msg:
                return msg
            if code:
                return code
        elif isinstance(err, str) and err.strip():
            return err.strip()
    return extract_message(payload, 'failed')


def parse_duration_range(raw: Any) -> dict[str, int | None]:
    result: dict[str, int | None] = {
        'min': None,
        'max': None,
        'step': None,
        'default': None,
    }
    if isinstance(raw, Mapping):
        for key in ('min', 'max', 'step', 'default'):
            val = raw.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                result[key] = val
            elif isinstance(val, str) and val.strip().isdigit():
                result[key] = int(val.strip())
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, str) or '=' not in item:
                continue
            k, v = item.split('=', 1)
            k = k.strip().lower()
            v = v.strip()
            if k in result and v.isdigit():
                result[k] = int(v)
    if (
        result['min'] is not None
        and result['max'] is not None
        and (result['step'] is None or result['step'] <= 0)
    ):
        result['step'] = 1
    return result


def extract_video_models(payload: Any) -> list[dict[str, Any]]:
    """Extract only models carrying video generation ``capability_options``."""
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, Mapping):
        rows = payload.get('data')
        if not isinstance(rows, list):
            rows = payload.get('models')
    else:
        return []
    if not isinstance(rows, list):
        return []
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        cap_opts = row.get('capability_options')
        if not isinstance(cap_opts, Mapping):
            continue
        raw_dur = cap_opts.get('video_duration_range')
        raw_tasks = cap_opts.get('video_tasks')
        if not raw_dur and not raw_tasks:
            continue
        model_id = str(row.get('id') or '').strip()
        if not is_valid_model_id(model_id) or model_id in seen:
            continue
        seen.add(model_id)
        aliases = [
            str(a).strip()
            for a in (row.get('aliases') or [])
            if isinstance(a, str) and is_valid_model_id(a)
        ]
        aspect_ratios = [
            str(x).strip()
            for x in (cap_opts.get('video_aspect_ratios') or [])
            if isinstance(x, str) and x.strip()
        ]
        resolutions = [
            str(x).strip()
            for x in (cap_opts.get('video_output_resolutions') or [])
            if isinstance(x, str) and x.strip()
        ]
        tasks = [
            str(x).strip()
            for x in (raw_tasks or [])
            if isinstance(x, str) and x.strip()
        ]
        models.append({
            'id': model_id,
            'aliases': aliases,
            'duration_range': parse_duration_range(raw_dur),
            'aspect_ratios': aspect_ratios,
            'resolutions': resolutions,
            'tasks': tasks,
            'protocol': resolve_protocol(model_id),
        })
    return models


async def fetch_video_models(
    config: RemoteVideoConfig,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Fetch ``GET {origin}/v1/models`` and return video-capable models."""
    origin = config.validate()
    api_key = config.api_key.strip()
    protocol = validate_protocol(config.protocol)
    url = origin + config.models_path()
    headers = {
        'Authorization': f'Bearer {api_key}',
        'Accept': 'application/json',
    }
    owns_client = client is None
    active = client or httpx.AsyncClient(timeout=15.0)
    try:
        response = await active.get(url, headers=headers, timeout=15.0)
    except httpx.HTTPError as exc:
        err = _upstream('获取视频模型列表失败', retryable=True)
        err.__cause__ = exc
        raise err
    finally:
        if owns_client:
            await active.aclose()

    if len(response.content) > MAX_MODELS_BODY_BYTES:
        raise _upstream('视频模型列表响应超过大小限制', retryable=True)
    if not response.is_success:
        note = _redact_secret(
            upstream_message(response) or f'HTTP {response.status_code}',
            api_key,
        )
        raise _upstream(
            '获取视频模型列表失败',
            upstream=note,
            retryable=response.status_code >= 500 or response.status_code == 429,
        )
    try:
        payload = response.json()
    except ValueError:
        raise _upstream('视频模型列表响应格式无效')
    models = extract_video_models(payload)
    return {
        'models': models,
        'count': len(models),
        'protocol': protocol,
    }


def _optional_reference_paths(
    project_id: str, asset_ids: list[str]
) -> list[Path]:
    project = storage.get_project_sync(project_id)
    by_id = {asset.asset_id: asset for asset in project.assets}
    ordered = [by_id[item] for item in asset_ids if item in by_id] or list(
        project.assets
    )
    return [
        storage.resolve_project_file_sync(project_id, asset.rel_path)
        for asset in ordered[:MAX_REFERENCE_IMAGES]
    ]


def _reference_paths(project_id: str, asset_ids: list[str]) -> list[Path]:
    paths = _optional_reference_paths(project_id, asset_ids)
    if not paths:
        raise VideoStudioError(
            'STAGE7_INVALID', '至少需要一张参考图', status_code=400
        )
    return paths


def _format_duration_range(dr: Mapping[str, Any]) -> str:
    min_d = dr.get('min')
    max_d = dr.get('max')
    step_d = dr.get('step')
    if min_d is not None and max_d is not None:
        base = f'{min_d}–{max_d} 秒'
    elif min_d is not None:
        base = f'≥ {min_d} 秒'
    elif max_d is not None:
        base = f'≤ {max_d} 秒'
    else:
        return ''
    if isinstance(step_d, int) and step_d > 1:
        return f'{base}（步长 {step_d} 秒）'
    return base


def validate_video_params(
    *,
    model: str,
    ratio: str,
    duration: str,
    protocol: str = 'auto',
    capabilities: Mapping[str, Any] | None = None,
) -> tuple[str, str, str, str]:
    cleaned_model = validate_model_id(model)
    if cleaned_model == LOCAL_VIDEO_MODEL:
        raise VideoStudioError(
            'STAGE7_INVALID',
            f'{LOCAL_VIDEO_MODEL} 为本地合成模型，不能提交到远程视频接口',
            status_code=400,
        )
    resolved_proto = resolve_protocol(cleaned_model, protocol)
    cleaned_ratio = (ratio or '').strip()
    cleaned_dur = (duration or '').strip()
    if not cleaned_dur.isdigit() or int(cleaned_dur) <= 0:
        raise VideoStudioError(
            'STAGE7_INVALID', '时长无效，必须为正整数秒数', status_code=400
        )
    dur_int = int(cleaned_dur)

    dr = (
        capabilities.get('duration_range')
        if isinstance(capabilities, Mapping)
        else None
    )
    if isinstance(dr, Mapping) and (
        dr.get('min') is not None or dr.get('max') is not None
    ):
        min_d = dr.get('min')
        max_d = dr.get('max')
        step_d = dr.get('step')
        range_text = _format_duration_range(dr)
        if (min_d is not None and dur_int < int(min_d)) or (
            max_d is not None and dur_int > int(max_d)
        ):
            raise VideoStudioError(
                'STAGE7_INVALID',
                f'模型 {cleaned_model} 合法时长范围为 {range_text}，当前时长 {dur_int} 秒超出范围',
                status_code=400,
            )
        if (
            min_d is not None
            and isinstance(step_d, int)
            and step_d > 1
            and (dur_int - int(min_d)) % step_d != 0
        ):
            raise VideoStudioError(
                'STAGE7_INVALID',
                f'模型 {cleaned_model} 合法时长范围为 {range_text}，当前时长 {dur_int} 秒不符合步长要求',
                status_code=400,
            )
    elif resolved_proto == 'seedance' and cleaned_dur not in VALID_DURATIONS:
        raise VideoStudioError('STAGE7_INVALID', '时长无效', status_code=400)

    if resolved_proto == 'openai_videos':
        if cleaned_ratio not in _OPENAI_SIZE_FOR_RATIO:
            raise VideoStudioError(
                'STAGE7_INVALID',
                f'OpenAI Videos 协议当前仅支持 9:16 (720x1280) 和 16:9 (1280x720)，不支持画幅 {cleaned_ratio or "空"}',
                status_code=400,
            )
        if isinstance(capabilities, Mapping):
            aspects = [
                str(a).strip()
                for a in (capabilities.get('aspect_ratios') or [])
                if str(a).strip()
            ]
            if aspects and cleaned_ratio not in aspects:
                raise VideoStudioError(
                    'STAGE7_INVALID',
                    f'模型 {cleaned_model} 支持画幅为 {" / ".join(aspects)}，不支持 {cleaned_ratio}',
                    status_code=400,
                )
    elif cleaned_ratio not in VALID_RATIOS:
        raise VideoStudioError(
            'STAGE7_INVALID',
            f'比例无效，视频模型仅支持 {" / ".join(VALID_RATIOS)}，不支持 {cleaned_ratio or "空"}',
            status_code=400,
        )

    return cleaned_model, cleaned_ratio, cleaned_dur, resolved_proto


async def _download(
    client: httpx.AsyncClient,
    url: str,
    target: Path,
    *,
    headers: dict[str, str] | None = None,
    secret: str = '',
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f'.{target.name}.tmp')
    written = 0
    try:
        async with client.stream(
            'GET',
            url,
            headers=headers,
            timeout=DOWNLOAD_TIMEOUT_S,
            follow_redirects=True,
        ) as response:
            if not response.is_success:
                await response.aread()
                note = _redact_secret(upstream_message(response), secret)
                raise _upstream(
                    f'视频下载失败 HTTP {response.status_code}',
                    upstream=note,
                )
            with tmp.open('wb') as handle:
                async for chunk in response.aiter_bytes(32 * 1024):
                    written += len(chunk)
                    if written > MAX_DOWNLOAD_BYTES:
                        raise _upstream('视频大小超过限制')
                    handle.write(chunk)
        if written == 0:
            raise _upstream('下载的视频为空')
        tmp.replace(target)
    except httpx.HTTPError as exc:
        raise _upstream('视频下载连接失败', retryable=True) from exc
    finally:
        tmp.unlink(missing_ok=True)


def _keep_unverified_task(
    project_id: str, record: RemoteTaskRecord, ratio: str
) -> None:
    """Keep the id of a task whose inputs were never recorded."""
    digest = hashlib.sha256(record.task_id.encode()).hexdigest()
    video_versions.save(
        project_id,
        {
            'task_id': f'p7_{digest[:10]}',
            'status': 'failed',
            'model': '',
            'ratio': ratio,
            'created_at': record.created_at or storage.now_iso(),
            'upstream_task_id': record.task_id,
            'message': (
                f'旧视频任务 {record.task_id} 没有记录出片参数，'
                '无法确认与本次请求一致，已按当前参数重新提交'
            ),
        },
    )


async def run_remote_video(project_id: str, **options: Any) -> RemoteVideoResult:
    lock = _RUN_LOCKS.setdefault(project_id, asyncio.Lock())
    async with lock:
        return await _run_remote_video(project_id, **options)


async def _run_remote_video(
    project_id: str,
    *,
    config: RemoteVideoConfig,
    model: str,
    prompt: str,
    ratio: str,
    duration: str,
    asset_ids: list[str] | None = None,
    reference_paths: list[Path] | None = None,
    model_capabilities: Mapping[str, Any] | None = None,
    client: httpx.AsyncClient,
    poll_interval_s: float = 2.0,
    max_wait_s: float = 20 * 60.0,
    request_id: str = '',
    expected_upstream: str = '',
) -> RemoteVideoResult:
    origin = config.validate()
    prompt = prompt.strip()
    if not prompt:
        raise VideoStudioError(
            'STAGE7_INVALID', '提示词不能为空', status_code=400
        )
    model, ratio, duration, protocol = validate_video_params(
        model=model,
        ratio=ratio,
        duration=duration,
        protocol=config.protocol,
        capabilities=model_capabilities,
    )

    def request_identity():
        paths = (
            reference_paths
            if reference_paths is not None
            else _optional_reference_paths(project_id, asset_ids or [])
        )
        images = [
            hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths[
                : 1 if protocol == 'openai_videos' else MAX_REFERENCE_IMAGES
            ]
        ]
        return hashlib.sha256(
            json.dumps([
                origin,
                protocol,
                model,
                prompt,
                ratio,
                duration,
                images,
            ]).encode()
        ).hexdigest()

    request_hash = await asyncio.to_thread(request_identity)
    project = await asyncio.to_thread(storage.get_project_sync, project_id)
    record = project.remote_tasks.get(STEP)
    if record and (
        record.provider != PROVIDER
        or record.status == 'failed'
        or (record.input_hash and record.input_hash != request_hash)
        or (record.status == 'completed' and not record.input_hash)
    ):
        record = None
    if record and not record.input_hash and not expected_upstream:
        await asyncio.to_thread(_keep_unverified_task, project_id, record, ratio)
        record = None
    task_id = record.task_id if record else ''
    resumed = bool(task_id)
    if expected_upstream and expected_upstream != task_id:
        raise VideoStudioError(
            'STAGE7_INPUT_CHANGED',
            '恢复时视频任务或参考素材已更改',
            status_code=409,
        )
    if record and record.status == 'completed' and record.output_path:
        try:
            await asyncio.to_thread(
                storage.resolve_project_file_sync,
                project_id,
                record.output_path,
            )
        except VideoStudioError:
            pass
        else:
            if project.video.rel_path != record.output_path or (
                request_id and record.request_id != request_id
            ):
                await asyncio.to_thread(
                    _save_record,
                    project_id,
                    task_id=task_id,
                    status='completed',
                    message=record.message,
                    output_path=record.output_path,
                    ratio=ratio,
                    request_hash=request_hash,
                    request_id=request_id,
                )
            return RemoteVideoResult(
                task_id, record.output_path, '', record.message or ''
            )

    if not task_id:
        if protocol == 'openai_videos':
            ref_paths = (
                list(reference_paths[:1])
                if reference_paths is not None
                else await asyncio.to_thread(
                    _optional_reference_paths, project_id, asset_ids or []
                )
            )
            first_ref = (
                await asyncio.to_thread(compress_reference, ref_paths[0])
                if ref_paths
                else ''
            )
            body = {
                'model': model,
                'prompt': prompt,
                'seconds': str(duration),
                'size': _OPENAI_SIZE_FOR_RATIO[ratio],
            }
            if first_ref:
                body['input_reference'] = first_ref
            payload, _ = await _request(
                client,
                config,
                'POST',
                config.openai_videos_path(),
                body=body,
                failure=(
                    '视频任务提交失败（含首帧参考图 input_reference）'
                    if first_ref
                    else '视频任务提交失败'
                ),
                retries=0,
            )
        else:
            images = await asyncio.to_thread(
                lambda: [
                    compress_reference(path)
                    for path in (
                        reference_paths
                        if reference_paths is not None
                        else _reference_paths(project_id, asset_ids or [])
                    )[:MAX_REFERENCE_IMAGES]
                ]
            )
            if not images:
                raise VideoStudioError(
                    'STAGE7_INVALID', '至少需要一张参考图', status_code=400
                )
            body = {
                'model': model,
                'prompt': prompt,
                'duration': int(duration),
                'ratio': ratio,
                'aspect_ratio': ratio,
                'resolution': '720p',
                'images': images,
            }
            if ratio in _SIZE_FOR_RATIO:
                body['size'] = _SIZE_FOR_RATIO[ratio]
            video_path, *video_fallbacks = config.video_paths()
            payload, _ = await _request(
                client,
                config,
                'POST',
                video_path,
                body=body,
                failure='视频任务提交失败',
                retries=0,
                fallback_paths=tuple(video_fallbacks),
            )
        task_id = extract_task_id(payload)
        if not task_id:
            raise _upstream('视频接口没有返回任务号')
        await asyncio.to_thread(
            _save_record,
            project_id,
            task_id=task_id,
            status='submitted',
            request_hash=request_hash,
            request_id=request_id,
        )

    if protocol == 'openai_videos':
        task_path = config.openai_video_path(task_id)
        fallback_paths: tuple[str, ...] = ()
    else:
        task_path, *rest_paths = config.task_paths(task_id)
        fallback_paths = tuple(rest_paths)

    waited = 0.0
    while True:
        try:
            payload, _ = await _request(
                client,
                config,
                'GET',
                task_path,
                body=None,
                failure='视频任务查询失败',
                fallback_paths=fallback_paths,
            )
        except VideoStudioError as exc:
            if not resumed or exc.detail_extra.get('http_status') != 404:
                raise
            message = (
                f'视频接口查不到任务 {task_id}，已标记为失败；'
                '再次提交会按当前参数新建任务'
            )
            await asyncio.to_thread(
                _save_record,
                project_id,
                task_id=task_id,
                status='failed',
                message=message,
            )
            raise VideoStudioError(
                'STAGE7_TASK_MISSING', message, status_code=502
            ) from exc
        status = normalize_status(extract_status(payload))
        if protocol == 'openai_videos':
            if status == 'failed':
                message = _openai_failure_message(payload)
                _save_record(
                    project_id,
                    task_id=task_id,
                    status='failed',
                    message=message,
                )
                raise _upstream(message or '视频生成失败')
            if status == 'done':
                message = extract_message(payload, status)
                url = origin + config.openai_video_content_path(task_id)
                break
            progress = extract_progress(payload)
            message = extract_message(payload, status) or (
                f'进度 {progress}%' if progress else ''
            )
        else:
            message = extract_message(payload, status)
            if status == 'failed':
                _save_record(
                    project_id,
                    task_id=task_id,
                    status='failed',
                    message=message,
                )
                raise _upstream(message or '视频生成失败')
            if status == 'done':
                url = extract_url(payload)
                break
        _save_record(
            project_id, task_id=task_id, status='running', message=message
        )
        waited += poll_interval_s
        if waited > max_wait_s:
            raise VideoStudioError(
                'STAGE7_POLL_TIMEOUT',
                f'视频任务 {task_id} 等待超时，任务号已保存，可稍后继续',
                status_code=504,
                retryable=True,
            )
        await asyncio.sleep(poll_interval_s)

    if not url:
        raise _upstream('视频地址无效')
    safe_name = _UNSAFE_NAME.sub('_', task_id) or 'video'
    rel_path = f'stage7/{safe_name}.mp4'
    target = storage.project_dir(project_id) / rel_path
    if not (target.is_file() and target.stat().st_size > 0):
        dl_headers = (
            {'Authorization': f'Bearer {config.api_key.strip()}'}
            if protocol == 'openai_videos'
            else None
        )
        await _download(
            client,
            url,
            target,
            headers=dl_headers,
            secret=config.api_key.strip(),
        )
    await asyncio.to_thread(
        _save_record,
        project_id,
        task_id=task_id,
        status='completed',
        message=message,
        output_path=rel_path,
        ratio=ratio,
        request_hash=request_hash,
        request_id=request_id,
    )
    return RemoteVideoResult(task_id, rel_path, url, message)


def compose_stage7_prompt(project: Any) -> str:
    """Whole screenplay, then each shot prompt, then the constraint words.

    Mirrors the original ``stage6PromptText``: blocks are joined by blank lines.
    """
    template = project.stage6_template
    blocks: list[str] = []
    screenplay = (
        project.script.voiceover_script or project.script.summary or ''
    ).strip()
    if screenplay:
        blocks.append(screenplay)
    for shot in template.shot_prompts:
        text = shot.prompt_en.strip()
        if text:
            blocks.append(text)
    constraints = [
        item.strip() for item in template.constraints if item.strip()
    ]
    if constraints:
        blocks.append('；'.join(constraints))
    return '\n\n'.join(blocks)


def stage7_reference_paths(project: Any) -> list[Path]:
    """Reference images in the exact order the Stage 6 prompt numbers them.

    The prompt text says ``Ref #01``/``#02``; those numbers are the
    ``order`` field of ``stage6_template.reference_order``. Re-grouping
    the files here would shift every number after the first group, so the
    saved ``order`` is authoritative. Frames cut from the source video are
    presentation reference only and stay out of the submission.
    """
    pdir = storage.project_dir(project.id)
    items = [
        item
        for item in project.stage6_template.reference_order
        if item.group != 'reverse_frame'
    ]
    items.sort(key=lambda item: item.order)
    if len(items) > MAX_REFERENCE_IMAGES:
        raise VideoStudioError(
            'STAGE7_INVALID',
            f'参考图共 {len(items)} 张，超过视频接口上限 '
            f'{MAX_REFERENCE_IMAGES} 张，无法保持提示词里的图片编号',
            status_code=400,
        )
    paths: list[Path] = []
    missing: list[str] = []
    for item in items:
        path = pdir / item.rel_path
        if not item.exists or not path.is_file():
            missing.append(f'#{item.order:02d}')
            continue
        paths.append(path)
    if missing:
        raise VideoStudioError(
            'STAGE7_INVALID',
            '参考图缺失：'
            + '、'.join(missing)
            + '；请补回这些素材，否则提示词里的图片编号会错位',
            status_code=400,
        )
    return paths
