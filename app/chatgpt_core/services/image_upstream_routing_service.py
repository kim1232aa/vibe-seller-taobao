from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
import json
import logging
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING, Any

from .image_quota_errors import is_image_quota_unavailable

if TYPE_CHECKING:
    from ..runtime import BridgeRuntime

logger = logging.getLogger(__name__)

DEFAULT_UPSTREAMS: list[dict[str, Any]] = [
    {
        'id': 'sub2_responses',
        'name': 'Sub2 图分组 / Plus 文本会话',
        'role': '主力',
        'enabled': True,
        'description': (
            '走中转 Base URL 的 /v1/responses，并强制使用 image_generation '
            '工具。适合 Plus 文本会话框生图。'
        ),
    },
    {
        'id': 'api_backend',
        'name': 'API 中转 / Images 接口',
        'role': '替补',
        'enabled': True,
        'description': (
            '走中转 Base URL 的 /v1/images/generations，'
            '适合 OpenAI 兼容图片接口。'
        ),
    },
    {
        'id': 'local_pool',
        'name': '本地号池',
        'role': '兜底',
        'enabled': True,
        'description': (
            '走本机 OAuth 号池，内部会按账号轮询并在 token 失败时继续换号。'
        ),
    },
]
DEFAULT_BY_ID = {item['id']: item for item in DEFAULT_UPSTREAMS}
ROLE_BY_ORDER = ['主力', '替补', '兜底']


class ImageUpstreamRoutingService:
    """Route image requests across relay and local account-pool upstreams.

    The order comes from runtime configuration or an optional JSON file; no
    file is read unless the caller explicitly passes a path.
    """

    def __init__(
        self,
        runtime: BridgeRuntime,
        path: Path | None = None,
        *,
        api_backend: Any = None,
    ) -> None:
        self.runtime = runtime
        self.path = path
        self._api_backend = api_backend

    def _read_raw(self) -> dict[str, Any]:
        if self.path is None or not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError, UnicodeError) as exc:
            logger.warning({
                'event': 'image_upstream_routing_load_failed',
                'error': str(exc),
            })
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, upstreams: list[dict[str, Any]]) -> dict[str, Any]:
        if self.path is None:
            return {'upstreams': upstreams, 'updated_at': int(time.time())}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {'upstreams': upstreams, 'updated_at': int(time.time())}
        temporary = self.path.with_suffix(self.path.suffix + '.tmp')
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
        temporary.replace(self.path)
        return data

    def _normalize_upstreams(self, upstreams: Any) -> list[dict[str, Any]]:
        incoming = upstreams if isinstance(upstreams, list) else []
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in incoming:
            if not isinstance(item, dict):
                continue
            upstream_id = str(item.get('id') or '').strip()
            if upstream_id not in DEFAULT_BY_ID or upstream_id in seen:
                continue
            base = deepcopy(DEFAULT_BY_ID[upstream_id])
            base['enabled'] = bool(item.get('enabled', base.get('enabled', True)))
            result.append(base)
            seen.add(upstream_id)
        for default in DEFAULT_UPSTREAMS:
            if default['id'] not in seen:
                result.append(deepcopy(default))
        for index, item in enumerate(result):
            item['priority'] = index + 1
            item['role'] = (
                ROLE_BY_ORDER[index]
                if index < len(ROLE_BY_ORDER)
                else f'第 {index + 1} 路'
            )
        return result

    def get_config(self) -> dict[str, Any]:
        raw = self._read_raw()
        if raw.get('upstreams'):
            upstreams = self._normalize_upstreams(raw.get('upstreams'))
        else:
            order = list(self.runtime.config.image_upstream_order)
            upstreams = self._normalize_upstreams(
                [{'id': item} for item in order]
            )
        return {
            'upstreams': upstreams,
            'updated_at': raw.get('updated_at') or int(time.time()),
        }

    def update_config(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        self._write(self._normalize_upstreams(items))
        return self.get_status()

    def api_backend(self) -> Any:
        if self._api_backend is None:
            from ..openai_api_backend import (  # noqa: PLC0415 — import cycle
                OpenAIAPIBackend,
            )

            store = None
            try:
                store = self.runtime.image_store()
            except Exception:
                store = None
            self._api_backend = OpenAIAPIBackend(
                self.runtime.config,
                image_store=store,
            )
        return self._api_backend

    def _api_backend_configured(self) -> bool:
        try:
            return bool(self.api_backend().is_enabled())
        except Exception:
            return False

    def _local_pool_ready_count(self) -> int:
        try:
            with self.runtime.accounts._lock:
                return len(self.runtime.accounts._list_ready_candidate_tokens())
        except Exception:
            return 0

    def _decorate_status(self, upstream: dict[str, Any]) -> dict[str, Any]:
        item = dict(upstream)
        upstream_id = item.get('id')
        if upstream_id in {'sub2_responses', 'api_backend'}:
            configured = self._api_backend_configured()
            item['configured'] = configured
            item['status'] = '可用' if configured else '未配置中转 API'
        elif upstream_id == 'local_pool':
            ready_count = self._local_pool_ready_count()
            item['configured'] = ready_count > 0
            item['ready_accounts'] = ready_count
            item['status'] = (
                f'可用账号 {ready_count} 个'
                if ready_count
                else '无可用本地账号'
            )
        else:
            item['configured'] = False
            item['status'] = '未知上游'
        return item

    def get_status(self) -> dict[str, Any]:
        config = self.get_config()
        return {
            'upstreams': [
                self._decorate_status(item) for item in config['upstreams']
            ],
            'updated_at': config.get('updated_at'),
        }

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        text = str(exc or '').strip() or exc.__class__.__name__
        text = re.sub(
            r'Bearer\s+[A-Za-z0-9._\-]+',
            'Bearer ***',
            text,
            flags=re.IGNORECASE,
        )
        return text[:500]

    def generate(
        self,
        body: dict[str, Any],
        local_pool_handler: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        backend = self.api_backend()
        return self._route(
            body,
            {
                'local_pool': local_pool_handler,
                'sub2_responses': backend.responses_image_generation,
                'api_backend': backend.image_generation,
            },
        )

    def edit(
        self,
        body: dict[str, Any],
        local_pool_handler: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        backend = self.api_backend()
        return self._route(
            body,
            {
                'local_pool': local_pool_handler,
                'api_backend': backend.image_edit,
            },
        )

    def _route(
        self,
        body: dict[str, Any],
        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]] | None],
    ) -> dict[str, Any]:
        request_body = dict(body)
        force_local_pool = bool(request_body.pop('_force_local_pool', False))
        attempts: list[dict[str, Any]] = []
        last_error: Exception | None = None
        enabled_count = 0
        current_config = self.get_config()
        if force_local_pool:
            local_handler = handlers.get('local_pool')
            if local_handler is None:
                raise RuntimeError('local image account pool is unavailable')
            started = time.time()
            try:
                result = local_handler(request_body)
                data = self._require_data(result)
            except Exception as exc:
                raise RuntimeError(self._safe_error(exc)) from exc
            attempts.append({
                'id': 'local_pool',
                'name': DEFAULT_BY_ID['local_pool'].get('name'),
                'status': 'success',
                'elapsed_ms': int((time.time() - started) * 1000),
            })
            return {
                **result,
                'data': data,
                'image_upstream': 'local_pool',
                'image_upstream_attempts': attempts,
            }
        for upstream in current_config['upstreams']:
            upstream_id = str(upstream.get('id') or '')
            if not upstream.get('enabled'):
                attempts.append({
                    'id': upstream_id,
                    'name': upstream.get('name'),
                    'status': 'skipped',
                    'reason': 'disabled',
                })
                continue
            enabled_count += 1
            handler = handlers.get(upstream_id)
            if handler is None:
                attempts.append({
                    'id': upstream_id,
                    'name': upstream.get('name'),
                    'status': 'skipped',
                    'reason': 'unsupported',
                })
                continue
            decorated = self._decorate_status(upstream)
            if upstream_id != 'local_pool' and not decorated.get('configured'):
                attempts.append({
                    'id': upstream_id,
                    'name': upstream.get('name'),
                    'status': 'skipped',
                    'reason': decorated.get('status'),
                })
                continue
            started = time.time()
            try:
                result = handler(request_body)
                data = self._require_data(result)
            except Exception as exc:
                last_error = exc
                safe_error = self._safe_error(exc)
                logger.warning({
                    'event': 'image_upstream_failed',
                    'upstream': upstream_id,
                    'error': safe_error,
                })
                attempts.append({
                    'id': upstream_id,
                    'name': upstream.get('name'),
                    'status': 'failed',
                    'error': safe_error,
                    'elapsed_ms': int((time.time() - started) * 1000),
                })
                if upstream_id == 'local_pool' and not is_image_quota_unavailable(
                    exc
                ):
                    raise
                continue
            attempts.append({
                'id': upstream_id,
                'name': upstream.get('name'),
                'status': 'success',
                'elapsed_ms': int((time.time() - started) * 1000),
            })
            return {
                **result,
                'data': data,
                'image_upstream': upstream_id,
                'image_upstream_attempts': attempts,
            }
        if enabled_count <= 0:
            raise RuntimeError('没有启用的生图上游')
        if last_error is not None:
            raise RuntimeError(
                '所有生图上游均失败: ' + self._safe_error(last_error)
            ) from last_error
        raise RuntimeError('没有已配置且可用的生图上游')

    @staticmethod
    def _require_data(result: Any) -> list[dict[str, Any]]:
        if not isinstance(result, dict):
            raise RuntimeError('上游返回了非 JSON 图片结果')
        data = result.get('data')
        if not isinstance(data, list) or not data:
            raise RuntimeError('上游未返回图片 data')
        return data
