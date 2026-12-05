"""Batch edit through the store page SDK, with observable key negotiation."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
import json
import logging
import re
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from app.main_3_4 import http_mtop
from app.main_3_4.mtop_scan_transport import build_page_mtop_script
from app.taobao_publish import submit_endpoints as endpoints
from app.taobao_publish.private_status import endpoint_status

logger = logging.getLogger(__name__)
ENDPOINT = 'batchFastEdit'
ID_KEYS = ('itemIds', 'auctionids')
_API = {
    'taobao': endpoints.TAOBAO_BATCH_FAST_EDIT_API,
    'tmall': endpoints.TMALL_BATCH_FAST_EDIT_API,
}
_OPERATIONS = {
    'up': 'batchUpShelf',
    'down': 'batchDownShelf',
    'delete': 'batchDelete',
    'restore': 'recycleItem',
}
_PARAMETER_CODES = frozenset({
    'INVALID_PARAMETER',
    'PARAM_ERROR',
    'MISSING_PARAMETER',
    'FAIL_SYS_PARAM_INVALID',
    'FAIL_SYS_ILLEGAL_ARGUMENT',
})


@dataclass(frozen=True)
class BatchRequestShape:
    key: str
    container: Literal['jsonBody', 'data'] = 'jsonBody'
    encoding: Literal['list', 'csv'] = 'list'


def _mapping(raw: Any) -> Mapping[str, Any]:
    if isinstance(raw, str) and len(raw) <= 32768:
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return {}
    return raw if isinstance(raw, Mapping) else {}


def _request_shape(data: Mapping[str, Any]) -> BatchRequestShape | None:
    matches = []
    for container, fields in (
        ('jsonBody', _mapping(data.get('jsonBody'))),
        ('data', data),
    ):
        for key in ID_KEYS:
            if key not in fields:
                continue
            value = fields[key]
            if isinstance(value, list) and all(
                type(item) in (str, int)
                and re.fullmatch(r'[1-9][0-9]{0,39}', str(item))
                for item in value
            ):
                matches.append(BatchRequestShape(key, container, 'list'))
            elif isinstance(value, str) and re.fullmatch(
                r'[1-9][0-9]{0,39}(?:,[1-9][0-9]{0,39})*',
                value,
            ):
                matches.append(BatchRequestShape(key, container, 'csv'))
            else:
                return None
    return matches[0] if len(matches) == 1 else None


def observe_batch_request(
    url: str,
    method: str,
    post_data: str | None,
) -> tuple[str, str, BatchRequestShape] | None:
    """Extract only the key and encoding from a matching official page POST."""
    if method != 'POST' or not post_data or len(post_data) > 32768:
        return None
    try:
        target = urlsplit(url)._replace(query='', fragment='').geturl()
        values = parse_qs(post_data, max_num_fields=16).get('data', ())
        data = _mapping(values[0]) if len(values) == 1 else {}
        if not isinstance(data.get('url'), str):
            return None
        inner = urlsplit(data['url'])
        query = parse_qs(inner.query, keep_blank_values=True, max_num_fields=8)
    except ValueError:
        return None
    if inner.scheme or inner.netloc or inner.fragment:
        return None
    platform = next(
        (
            name
            for name, api in _API.items()
            if endpoints.mtop_url(api) == target
        ),
        None,
    )
    if platform is None:
        return None
    for operation, action in _OPERATIONS.items():
        if query != {'optType': [action], 'action': ['submit']}:
            continue
        try:
            path = endpoints.batch_fast_edit_path(platform, action)
        except ValueError:
            return None
        if inner.path == urlsplit(path).path and (
            shape := _request_shape(data)
        ):
            return platform, operation, shape
    return None


def _response_status(raw: Any) -> tuple[str, bool, str | None]:
    unknown = 'unverified_response', True, 'unverified_response'
    if not isinstance(raw, Mapping):
        return unknown
    error = raw.get('error')
    if error in ('sdk_unavailable', 'session_unavailable', 'human_required'):
        return error, False, error
    if error == 'network_error':
        return 'unverified_response', True, error
    status, body = raw.get('status'), raw.get('body')
    if type(status) is not int:
        return unknown
    if block := http_mtop.response_block(status, '', body):
        return block.value, True, block.value
    if not 200 <= status < 300:
        return 'unverified_response', True, 'unexpected_http_status'
    if not isinstance(body, Mapping):
        return unknown
    ret = body.get('ret')
    if (
        not isinstance(ret, list)
        or not ret
        or not all(isinstance(value, str) for value in ret)
    ):
        return unknown
    codes = {value.partition('::')[0] for value in ret}
    scopes = endpoints.submit_response_objects(body)
    accepted = any(scope.get('success') is True for scope in scopes)
    if accepted:
        if endpoints.submit_data_has_error(body):
            return 'unverified_response', True, 'conflicting_response'
        return 'accepted', True, None
    if codes <= _PARAMETER_CODES or (
        codes == {'SUCCESS'}
        and endpoints.submit_data_has_error(body)
        and any(
            type(scope.get(key)) is str and scope[key] in _PARAMETER_CODES
            for scope in scopes
            for key in ('errorCode', 'errCode', 'code')
        )
    ):
        return 'parameter_rejected', True, 'parameter_rejected'
    if endpoints.submit_data_has_error(body):
        return 'failed', True, 'api_rejected'
    return unknown


async def batch_fast_edit(
    page: Any,
    platform: str,
    operation: str,
    item_ids: Sequence[str],
    *,
    preferred_key: str = 'itemIds',
    observed_shape: BatchRequestShape | None = None,
    observed_request: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        path = endpoints.batch_fast_edit_path(platform, _OPERATIONS[operation])
        api = _API[platform]
    except (KeyError, ValueError):
        return endpoint_status(
            ENDPOINT,
            'not_called',
            fallback_reason='unsupported_operation',
            used_key=None,
            attempts=[],
        )
    if (
        preferred_key not in ID_KEYS
        or not item_ids
        or any(
            not isinstance(item_id, str)
            or not re.fullmatch(
                r'[1-9][0-9]{0,39}',
                item_id,
            )
            for item_id in item_ids
        )
    ):
        raise ValueError('Invalid batch edit key or item IDs')
    if observed_shape is None and observed_request is not None:
        observed_shape = _request_shape(observed_request)
    shape = observed_shape or BatchRequestShape(preferred_key)
    key_source = 'page_request' if observed_shape else 'configured_preference'
    other = next(key for key in ID_KEYS if key != shape.key)
    attempts = []
    for candidate in (shape, replace(shape, key=other)):
        ids = (
            ','.join(item_ids)
            if candidate.encoding == 'csv'
            else list(item_ids)
        )
        fields = {candidate.key: ids}
        data: dict[str, Any] = {'url': path}
        if candidate.container == 'jsonBody':
            data['jsonBody'] = http_mtop.serialize_mtop_data(fields)
        else:
            data.update(fields)
        logger.info(
            'Batch edit requesting key=%s source=%s', candidate.key, key_source
        )
        try:
            raw = await page.evaluate(build_page_mtop_script(data, api=api))
            status, called, reason = _response_status(raw)
        except Exception as exc:
            logger.warning(
                'Batch edit execution failed: %s', type(exc).__name__
            )
            status, called, reason = (
                'unverified_response',
                True,
                'request_failed',
            )
        attempts.append({
            'key': candidate.key,
            'status': status,
            'called': called,
            'reason': reason,
        })
        if status != 'parameter_rejected':
            break
    return endpoint_status(
        ENDPOINT,
        'failed' if status == 'parameter_rejected' else status,
        called=any(attempt['called'] for attempt in attempts),
        fallback_reason=reason or attempts[0]['reason'],
        used_key=next(
            (row['key'] for row in reversed(attempts) if row['called']), None
        ),
        attempts=attempts,
        key_source=key_source,
    )
