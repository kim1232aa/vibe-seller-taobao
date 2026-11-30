"""Vendor relay protocol as recovered from the reference Go binary.

Every value below is read from ``一刻工具箱-淘宝.exe`` by disassembly; the
evidence address is next to each item. What the binary does *not* contain is
listed at the bottom as ``UNVERIFIED`` — the client refuses to present any of
it as fact.

Recovered (all 确证 unless marked):

- Transport: ``POST`` + ``Content-Type: application/json``, body is a
  ``json.Marshal`` of a Go struct (``pkg/utils.GetReq`` @0x86ef80).
- Session: the caller's session rides on the URL as ``?session=<value>``
  (``pkg/serverApi.WithSession`` @0x8895c0). There is **no**
  ``Authorization`` header anywhere in ``GetReq``.
- Paths (``pkg/serverApi.SubmitSubmitGoodsSimple*`` @0x888b00):
  ``/submit/tBSubmitGoodsSimple`` and ``/submit/submitGoodsSimpleV2``;
  Tmall uses ``/submit/submitGoodsSimpleT``.
  Submit data: ``/api/submit/getSimpleData`` with form keys
  ``goodsId`` and ``seller`` (``sellManager.GetSubmitData`` @0xaa4680).
- Hosts (``pkg/serverApi.getShApi`` / ``getShData`` @0x889180): a
  ``ServerAddrManager`` picks between several; they are plain ``http://``.
- Response: ``RxApiDecrypt`` is AES-128-CFB with IV = first 16 bytes of the
  Base64-decoded body, key by ``signType`` (``pkg/utils.RxApiDecrypt``
  @0x870400). A reply whose ``msg`` equals ``验证失败`` or
  ``invalid authentication response status`` means the session is invalid.

UNVERIFIED (not in the binary in readable form):

- The Go struct's JSON field names for the submit body. The reference build
  fills a ``config.GoodsSimpleData``; its json tags were not located.
  This module posts the five-part DTO under ``data`` and says so.
- How a session is obtained. The reference build gets it from its own
  login flow; this module takes it from configuration.

Re-verified 2026-11-29 (read-only probes, no session configured):

- ``sh-oss.178pay.net/serverInfoTb20250409.txt`` is live and still
  delivers one submit host under ``sh-data.178pay.net``
  (``110.188.21.231:42176``); that host is unreachable directly
  (connect timeout) and through the local proxy (empty-body 502),
  so no submit host is reachable today.
- Preset hosts answer 200 on ``/`` but 404 on every ``/submit/*``
  and ``/api/submit/*`` path (re-confirmed), matching
  ``STALE_HOST_NOTE``.
- The ``RxApiDecrypt`` response keys below are recovered; what a
  live submit still lacks is a reachable host plus a vendor session.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass
import json
import logging
import os
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
import httpx

try:  # cryptography >= 43 moved CFB to ``decrepit``.
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:  # pragma: no cover - older cryptography only
    from cryptography.hazmat.primitives.ciphers.modes import CFB

from app.taobao_publish import form_post
from app.taobao_publish.filters import run_filters
from app.taobao_publish.fixes import FixConfig, FixContext, apply_fix_chain
from app.taobao_publish.local_channel import LocalPublishResult
from app.taobao_publish.submit_contract import GateCode

logger = logging.getLogger(__name__)

ENV_PROVIDER = 'VIBE_RELAY_PROVIDER'
ENV_BASE = 'VIBE_RELAY_BASE'
ENV_SESSION = 'VIBE_RELAY_SESSION'

# Verified against the exe: keys are built from 8-byte immediates
# (RXWHKJ_A+PI_KEY_1, RXWHKJ_A+PI_KEY_2, RXWHKJ_S+PI_TIT_3).
RXWHKJ_KEYS: Mapping[int, bytes] = {
    1: b'RXWHKJ_API_KEY_1',
    2: b'RXWHKJ_API_KEY_2',
    3: b'RXWHKJ_SPI_TIT_3',
}
DEFAULT_SERVER_INFO_URL = 'https://sh-oss.178pay.net/serverInfoTb20250409.txt'
STALE_HOST_NOTE = (
    '一刻预设主机（sh-api.178pay.net / sh-api-ty.178pay.net）的 '
    '/submit/* 与 /api/submit/* 实测返回 404，预设地址已失效；'
    '请刷新 serverInfo 或配置有效中转地址'
)
_MIN_CIPHERTEXT_LEN = 16
_AUTH_FAILURE_MESSAGES = ('验证失败', 'invalid authentication response status')


class RelayDecryptError(RuntimeError):
    """The relay body is neither JSON nor a decryptable payload."""


class CloudRelayError(RuntimeError):
    """The relay refused or answered something unusable."""

    def __init__(self, detail: str, gate: str | None = None) -> None:
        self.gate = gate
        super().__init__(detail)


def rx_cfb_decrypt(ciphertext: str, sign_type: int = 1) -> Any:
    """``RxApiDecrypt``: AES-128-CFB, IV = the first 16 Base64-decoded bytes.

    ``ciphertext`` is the Base64 text exactly as the relay returned it; raw
    bytes are not accepted, because a ``b64encode`` result passed here by
    mistake would silently be treated as ciphertext and decrypt to garbage.
    A result that is neither JSON nor HTML is rejected rather than guessed.
    """
    key = RXWHKJ_KEYS.get(int(sign_type))
    if key is None:
        raise RelayDecryptError(f'unknown RxApiDecrypt signType: {sign_type}')
    if not isinstance(ciphertext, str):
        raise RelayDecryptError('RxApiDecrypt expects Base64 text')
    text = ciphertext.strip()
    try:
        raw = base64.b64decode(text + '=' * (-len(text) % 4), validate=True)
    except (ValueError, TypeError) as exc:
        raise RelayDecryptError('RxApiDecrypt body is not Base64') from exc
    if len(raw) < _MIN_CIPHERTEXT_LEN:
        raise RelayDecryptError('ciphertext too short')
    iv, body = raw[:16], raw[16:]
    try:
        decryptor = Cipher(algorithms.AES(key), CFB(iv)).decryptor()
        plain = (decryptor.update(body) + decryptor.finalize()).decode('utf-8')
    except (ValueError, UnicodeDecodeError) as exc:
        raise RelayDecryptError('RxApiDecrypt failed') from exc
    stripped = plain.strip()
    if stripped[:1] in ('{', '['):
        try:
            return json.loads(stripped)
        except ValueError:
            pass
    if stripped.startswith('<'):
        return stripped
    raise RelayDecryptError('RxApiDecrypt output is neither JSON nor HTML')


def decode_relay_body(text: str) -> Any:
    """Plain JSON first; then the three ``RxApiDecrypt`` key variants."""
    stripped = (text or '').strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    for sign_type in sorted(RXWHKJ_KEYS):
        try:
            return rx_cfb_decrypt(stripped, sign_type)
        except RelayDecryptError:
            continue
    return None


@dataclass(frozen=True)
class RelayPreset:
    create_path: str
    create_tmall_path: str
    get_data_path: str
    hosts: tuple[str, ...]
    hosts_stale: bool = False
    server_info_url: str | None = None
    live_v2_paths: tuple[str, ...] = ()


# Hosts are the binary's own defaults; ``ServerAddrManager.CheckHealth`` picks
# a live one at run time. Live probes show /submit/* and /api/submit/* on these
# hosts return 404 while /v2/* endpoints live there; the Go submit hosts come
# from serverInfoTb20250409.txt.
PRESETS: Mapping[str, RelayPreset] = {
    'yike': RelayPreset(
        create_path='/submit/submitGoodsSimpleV2',
        create_tmall_path='/submit/submitGoodsSimpleT',
        get_data_path='/api/submit/getSimpleData',
        hosts=(
            'http://sh-api.178pay.net',
            'http://sh-api-ty.178pay.net',
        ),
        hosts_stale=True,
        server_info_url=DEFAULT_SERVER_INFO_URL,
        live_v2_paths=(
            '/v2/user/login',
            '/v2/user/shopList',
            '/category/searchCateTaobao',
        ),
    ),
}


def parse_server_info(raw: str) -> list[str]:
    """Extract candidate HTTP(S) base URLs from a ``serverInfo`` JSON text."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    candidates: list[str] = []

    def _add(item: Any) -> None:
        if not isinstance(item, str):
            return
        url = item.strip().rstrip('/')
        if url.startswith(('http://', 'https://')) and url not in candidates:
            candidates.append(url)

    if isinstance(data, Mapping):
        for key, value in data.items():
            if isinstance(value, (list, tuple)):
                for entry in value:
                    _add(entry)
            elif isinstance(value, str):
                _add(value)
            _add(key)
    elif isinstance(data, (list, tuple)):
        for entry in data:
            _add(entry)
    return candidates


async def refresh_relay_hosts(
    server_info_url: str = DEFAULT_SERVER_INFO_URL,
    *,
    probe_timeout_s: float = 3.0,
    client: httpx.AsyncClient | None = None,
) -> tuple[str | None, list[str]]:
    """Fetch serverInfo txt and return ``(first_reachable, all_candidates)``."""
    own_client = client is None
    http = client or httpx.AsyncClient(trust_env=False)
    try:
        resp = await http.get(server_info_url, timeout=probe_timeout_s)
        if resp.status_code >= 400:
            return None, []
        candidates = parse_server_info(resp.text)
        for host in candidates:
            try:
                probe = await http.get(f'{host}/', timeout=probe_timeout_s)
            except (httpx.HTTPError, OSError):
                continue
            if probe.status_code < 500:
                return host, candidates
        return None, candidates
    except (httpx.HTTPError, OSError):
        return None, []
    finally:
        if own_client:
            await http.aclose()


@dataclass(frozen=True)
class RelayResult:
    ok: bool
    item_id: str | None = None
    message: str = ''
    gate: str | None = None
    status: int = 0


def _find_item_id(data: Any) -> str | None:
    if not isinstance(data, Mapping):
        return None
    for key in ('itemId', 'item_id', 'num_iid', 'numIid', 'itemNewId'):
        value = data.get(key)
        if isinstance(value, (str, int)) and str(value).isdigit():
            return str(value)
    inner = data.get('data')
    if isinstance(inner, Mapping):
        return _find_item_id(inner)
    return None


def _message(data: Any, fallback: str) -> str:
    if isinstance(data, Mapping):
        for key in ('msg', 'message', 'errorMessage', 'error'):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
    return fallback


def _auth_failed(data: Any) -> bool:
    if not isinstance(data, Mapping):
        return False
    return data.get('msg') in _AUTH_FAILURE_MESSAGES


class CloudRelayClient:
    """One configured vendor relay; refuses to run without base and session."""

    UNVERIFIED_BODY_NOTE = (
        '中转请求体字段名未逆向确认（按 data=<五段 DTO> 发送）'
    )

    def __init__(
        self,
        base_url: str,
        session: str,
        *,
        provider: str = 'yike',
        timeout_s: float = 30,
    ) -> None:
        if not base_url or not session:
            raise ValueError(
                '未配置云中转：需要 VIBE_RELAY_BASE 与 VIBE_RELAY_SESSION'
            )
        if provider not in PRESETS:
            raise ValueError(f'未知云中转厂商：{provider}')
        self._base = base_url.rstrip('/')
        self._session = session
        self._preset = PRESETS[provider]
        self._timeout = timeout_s

    @classmethod
    def from_env(cls) -> CloudRelayClient:
        return cls(
            base_url=os.environ.get(ENV_BASE, ''),
            session=os.environ.get(ENV_SESSION, ''),
            provider=os.environ.get(ENV_PROVIDER, 'yike'),
        )

    @property
    def provider(self) -> str:
        return next(
            name for name, preset in PRESETS.items() if preset == self._preset
        )

    @property
    def base_url(self) -> str:
        return self._base

    def is_stale_host(self) -> bool:
        """True when base_url matches a preset host known to 404 /submit/*."""
        stale = {h.rstrip('/').lower() for h in self._preset.hosts}
        return (
            self._preset.hosts_stale and self._base.rstrip('/').lower() in stale
        )

    async def refresh_base_url(
        self,
        *,
        server_info_url: str | None = None,
        probe_timeout_s: float = 3.0,
        client: httpx.AsyncClient | None = None,
    ) -> str | None:
        """Fetch serverInfo txt and switch ``base_url`` if one host replies."""
        url = server_info_url or self._preset.server_info_url
        if not url:
            return None
        chosen, _ = await refresh_relay_hosts(
            url, probe_timeout_s=probe_timeout_s, client=client
        )
        if chosen:
            self._base = chosen.rstrip('/')
        return chosen

    def _url(self, path: str) -> str:
        separator = '&' if '?' in path else '?'
        return f'{self._base}{path}{separator}session={self._session}'

    async def _post(self, path: str, body: Any) -> RelayResult:
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.post(
                    self._url(path),
                    content=json.dumps(body, ensure_ascii=False).encode(
                        'utf-8'
                    ),
                    headers={
                        'Content-Type': 'application/json',
                    },
                    timeout=self._timeout,
                )
        except (httpx.HTTPError, OSError) as exc:
            raise CloudRelayError(
                f'云中转网络请求失败（{type(exc).__name__}）'
            ) from exc
        text = response.text
        gate = form_post.classify_gate(text, status=response.status_code)
        if gate:
            return RelayResult(
                False,
                message=f'云中转需要人工处理：{gate}',
                gate=gate,
                status=response.status_code,
            )
        data = decode_relay_body(text)
        if _auth_failed(data):
            return RelayResult(
                False,
                message='云中转会话失效（session 无效），请更新 VIBE_RELAY_SESSION',
                status=response.status_code,
            )
        if response.status_code == 404:
            return RelayResult(
                False,
                message=(
                    f'厂商中转地址已失效（{self._base}{path} 返回 404；'
                    '请刷新 serverInfo 地址或改用其他发布通道）'
                ),
                status=404,
            )
        if response.status_code >= 400:
            return RelayResult(
                False,
                message=_message(data, f'云中转 HTTP {response.status_code}'),
                status=response.status_code,
            )
        item_id = _find_item_id(data)
        failed = isinstance(data, Mapping) and data.get('success') is False
        return RelayResult(
            ok=bool(item_id) and not failed,
            item_id=item_id,
            message=_message(data, '' if item_id else '云中转未返回商品 ID'),
            status=response.status_code,
        )

    async def get_submit_data(self, goods_id: str, seller: str) -> Any:
        """``sellManager.GetSubmitData``: keys ``goodsId`` and ``seller``."""
        return await self._post(
            self._preset.get_data_path,
            {'goodsId': goods_id, 'seller': seller},
        )

    async def submit(
        self,
        payload: Mapping[str, Any],
        *,
        platform: str = 'taobao',
    ) -> RelayResult:
        path = (
            self._preset.create_tmall_path
            if platform == 'tmall'
            else self._preset.create_path
        )
        return await self._post(path, {'data': dict(payload)})


class CloudRelayChannel:
    """Adapter with the same ``execute_publish`` shape as the local channel."""

    def __init__(
        self,
        client: CloudRelayClient,
        *,
        platform: str = 'taobao',
        timeout_s: float = 30,
    ) -> None:
        self._client = client
        self._platform = platform
        self._timeout = timeout_s

    def _caveats(self) -> tuple[str, ...]:
        notes = [CloudRelayClient.UNVERIFIED_BODY_NOTE]
        if self._client.is_stale_host():
            notes.append(STALE_HOST_NOTE)
        return tuple(notes)

    def dry_run_publish(
        self,
        state: Any,
        *,
        filter_config: Mapping[str, Any] | None = None,
        fix_config: Mapping[str, Any] | None = None,
        target_platform: str = 'taobao',
        **_ignored: Any,
    ) -> LocalPublishResult:
        """Build draft payload and relay caveats without sending HTTP."""
        outcome = run_filters(state, filter_config)
        if not outcome.passed:
            return LocalPublishResult(
                'filtered', reasons=tuple(outcome.reasons)
            )
        config = fix_config
        if not isinstance(config, FixConfig):
            config = FixConfig.model_validate(config or {})
        fixed = apply_fix_chain(
            outcome.filtered_state,
            config,
            context=FixContext(target_platform=target_platform),
        )
        return LocalPublishResult(
            'draft',
            payload=fixed.payload,
            applied=fixed.applied,
            unsupported=fixed.unverified + self._caveats(),
        )

    async def execute_publish(
        self,
        page: Any,
        state: Any,
        *,
        filter_config: Mapping[str, Any] | None = None,
        fix_config: Mapping[str, Any] | None = None,
        target_platform: str = 'taobao',
        endpoint_mode: str = 'v2',
        dry_run: bool = False,
        **_ignored: Any,
    ) -> Any:
        if dry_run:
            return self.dry_run_publish(
                state,
                filter_config=filter_config,
                fix_config=fix_config,
                target_platform=target_platform,
            )
        outcome = run_filters(state, filter_config)
        if not outcome.passed:
            return LocalPublishResult(
                'filtered', reasons=tuple(outcome.reasons)
            )
        config = fix_config
        if not isinstance(config, FixConfig):
            config = FixConfig.model_validate(config or {})
        fixed = apply_fix_chain(
            outcome.filtered_state,
            config,
            context=FixContext(target_platform=target_platform),
        )
        caveat = self._caveats()
        result = await self._client.submit(
            fixed.payload, platform=target_platform
        )
        common = {
            'payload': fixed.payload,
            'applied': fixed.applied,
            'unsupported': fixed.unverified + caveat,
            'response_status': result.status or None,
        }
        if result.gate:
            try:
                gate = GateCode(result.gate)
            except ValueError:
                gate = GateCode.HEADER_UNAVAILABLE
            return LocalPublishResult(
                'gate_required',
                reasons=(result.message,),
                gate_code=gate,
                **common,
            )
        if (
            result.ok
            and result.item_id
            and str(fixed.state.sourceId) != result.item_id
        ):
            return LocalPublishResult(
                'awaiting_verification',
                item_new_id=result.item_id,
                reasons=(
                    '云中转返回新商品 ID，但未确认店铺归属；请在目标店铺核对',
                ),
                **common,
            )
        return LocalPublishResult(
            'failed',
            reasons=(result.message or '云中转未返回商品 ID',),
            **common,
        )


__all__ = [
    'CloudRelayChannel',
    'CloudRelayClient',
    'CloudRelayError',
    'DEFAULT_SERVER_INFO_URL',
    'PRESETS',
    'RelayDecryptError',
    'RelayResult',
    'STALE_HOST_NOTE',
    'decode_relay_body',
    'parse_server_info',
    'refresh_relay_hosts',
    'rx_cfb_decrypt',
]
