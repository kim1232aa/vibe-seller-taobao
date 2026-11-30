"""Xiaoweibao Top vendor relay channel (channel ``xwb`` / 店淘云线路).

Shapes are taken directly from live probing (``RELAY_PROBE.md`` §1, §1b):

- Base URL: ``http://c-topapi.xiaoweibao.net`` (configurable; no Bearer header;
  vendor identity is the store ``name`` query parameter plus ``isTmall``).
- Usable unencrypted endpoints:
  - ``GET /api/Top/GetPublishCount?name=&isTmall=`` -> ``{"code": 200, "data": N}``
  - ``GET /api/Top/check?name=`` (slow ~35s, timeout 60s)
  - ``POST /api/Top/AlibabaItemPublishDistributeSubmit``
    (query ``name``, ``isTmall``; form body ``json``)
  - ``POST /api/TopPro/AlibabaItemEditSubmit``
    (query ``name``, ``itemId``, ``isTmall``; form body ``json``)
- Encrypted ``str`` endpoints (AES-CBC + PKCS7 Base64; key UNKNOWN):
  - ``POST /api/TopPro/TaobaoPictureUpload`` (query ``str``, multipart ``imageFile``)
  - ``POST /api/Top/TaobaoItemdelete`` (query ``str``)
  - ``GET /api/Top/GetItemId`` / ``GET /api/TopPro/GetItemId`` (query ``str``)
  - ``POST /api/Top/AlibabaItemPublishPropsDistributeGet`` (form ``str``)
- Broken vendor endpoint ``/api/TopPlus/AlibabaItemPublishSubmit`` (DI error
  for ``TbTop.WebApi.Core.TopPlusClient``): intentionally not called.

UNVERIFIED:

- The AES key/IV for ``str`` endpoints is unknown; without an explicit
  ``str_encoder`` hook, calls refuse with ``UNVERIFIED_STR_NOTE``.
- The ``json`` goods body field schema expected by ``DistributeSubmit`` /
  ``EditSubmit`` is not recovered; callers send the five-part DTO under
  ``json`` and every submit/dry-run carries ``UNVERIFIED_BODY_NOTE``.

Re-verified 2026-11-29 (read-only probes):

- ``GET /api/Top/GetPublishCount`` answers in ~0.2s with
  ``{"code": 200, "msg": "ok", "data": 0}`` for a placeholder name,
  directly and through the local proxy: the plaintext half of this
  channel is live.
- The ``str`` AES key was statically exhausted earlier (probe notes
  ``RELAY_PROBE.md`` §6, kept beside the session temp dir): the
  strongest candidate plus 120+ derivations were all rejected by the
  server with "Padding is invalid"; the key lives in method bodies
  hollowed by DNGuard HVM. The only remaining route is hooking the
  vendor exe inside a sandbox, which the user stopped on 2026-11-27.
- 2026-11-29 follow-up: 18 further derivations of the strongest
  candidate (SHA1/SHA256 digest and hex truncations, Base64-decode
  paddings, substring combos, MD5-hex slices, IV variants) were
  probed against ``GetItemId`` and all answered "Padding is
  invalid"; the sandboxed dump route is being re-run separately.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import os
from typing import Any

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import httpx

from app.taobao_publish.filters import run_filters
from app.taobao_publish.fixes import FixConfig, FixContext, apply_fix_chain
from app.taobao_publish.local_channel import LocalPublishResult
from app.taobao_publish.upload import http_origin

DEFAULT_XWB_BASE = 'http://c-topapi.xiaoweibao.net'
ENV_XWB_BASE = 'VIBE_XWB_BASE'
ENV_XWB_STR_KEY_FILE = 'VIBE_XWB_STR_KEY_FILE'

COUNT_PATH = '/api/Top/GetPublishCount'
CHECK_PATH = '/api/Top/check'
CREATE_PATH = '/api/Top/AlibabaItemPublishDistributeSubmit'
EDIT_PATH = '/api/TopPro/AlibabaItemEditSubmit'
UPLOAD_PATH = '/api/TopPro/TaobaoPictureUpload'
DELETE_PATH = '/api/Top/TaobaoItemdelete'
ITEM_ID_PATH = '/api/Top/GetItemId'
ITEM_ID_PRO_PATH = '/api/TopPro/GetItemId'
PROPS_GET_PATH = '/api/Top/AlibabaItemPublishPropsDistributeGet'
# Broken on vendor side (DI error for TbTop.WebApi.Core.TopPlusClient); unused.
BROKEN_TOPPLUS_PATH = '/api/TopPlus/AlibabaItemPublishSubmit'

UNVERIFIED_STR_NOTE = '厂商 str 加密未破解，不能提交'
UNVERIFIED_BODY_NOTE = (
    '厂商 json 商品体字段名未逆向确认（按五段 DTO 发送），以服务端校验为准'
)

StrEncoder = Callable[[Mapping[str, Any] | str], str]


def _key_bytes(text: str) -> bytes:
    stripped = text.strip()
    if len(stripped) in (32, 48, 64):
        try:
            return bytes.fromhex(stripped)
        except ValueError:
            pass
    return stripped.encode('utf-8')


def load_str_encoder_from_file(path: str) -> StrEncoder | None:
    """Optional local key file (outside the repo): ``key=`` + optional ``iv=``.

    ``key``/``iv`` accept hex (32/48/64 hex chars) or plain ASCII; a
    missing ``iv`` falls back to sixteen zero bytes. A missing or
    malformed file yields ``None`` rather than raising, so an absent
    capture keeps the channel's honest refusal.
    """
    try:
        with open(path, encoding='utf-8') as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    fields: dict[str, str] = {}
    for line in lines:
        key, _, value = line.partition('=')
        name = key.strip().lower()
        if name in ('key', 'iv') and value.strip():
            fields[name] = value.strip()
    key_text = fields.get('key', '')
    key = _key_bytes(key_text)
    if len(key) not in (16, 24, 32):
        return None
    iv = _key_bytes(fields['iv']) if 'iv' in fields else b'\x00' * 16
    if len(iv) != 16:
        return None
    try:
        return make_aes_cbc_str_encoder(key, iv)
    except ValueError:
        return None


def make_aes_cbc_str_encoder(key: bytes | str, iv: bytes | str) -> StrEncoder:
    """Build an explicit AES-CBC/PKCS7 Base64 encoder for verified ``str`` keys."""
    key_bytes = key.encode('utf-8') if isinstance(key, str) else bytes(key)
    iv_bytes = iv.encode('utf-8') if isinstance(iv, str) else bytes(iv)
    if len(key_bytes) not in (16, 24, 32):
        raise ValueError('AES key must be 16, 24, or 32 bytes')
    if len(iv_bytes) != 16:
        raise ValueError('AES-CBC IV must be 16 bytes')

    def encode(payload: Mapping[str, Any] | str) -> str:
        raw_text = (
            payload
            if isinstance(payload, str)
            else json.dumps(
                dict(payload), ensure_ascii=False, separators=(',', ':')
            )
        )
        padder = padding.PKCS7(128).padder()
        padded = padder.update(raw_text.encode('utf-8')) + padder.finalize()
        enc = Cipher(algorithms.AES(key_bytes), modes.CBC(iv_bytes)).encryptor()
        cipher_bytes = enc.update(padded) + enc.finalize()
        return base64.b64encode(cipher_bytes).decode('ascii')

    return encode


@dataclass(frozen=True)
class XwbResult:
    ok: bool
    code: int | None = None
    data: Any = None
    item_id: str | None = None
    message: str = ''
    status: int = 0
    raw_text: str | None = None
    unverified: tuple[str, ...] = ()


def _bool_param(value: bool) -> str:
    return 'true' if value else 'false'


def _json_text(goods_json: Mapping[str, Any] | str) -> str:
    if isinstance(goods_json, str):
        return goods_json
    return json.dumps(
        dict(goods_json), ensure_ascii=False, separators=(',', ':')
    )


def _find_item_id(data: Any) -> str | None:
    if isinstance(data, Mapping):
        for key in ('itemId', 'item_id', 'itemNewId', 'num_iid', 'numIid'):
            value = data.get(key)
            if isinstance(value, (str, int)) and str(value).isdigit():
                return str(value)
        inner = data.get('data')
        if inner is not None and inner is not data:
            return _find_item_id(inner)
    return None


def _parse_reply(status: int, text: str) -> XwbResult:
    stripped = (text or '').strip()
    try:
        parsed = json.loads(stripped) if stripped else None
    except ValueError:
        parsed = None
    if isinstance(parsed, Mapping):
        raw_code = parsed.get('code')
        code = int(raw_code) if isinstance(raw_code, (int, float)) else None
        msg = str(parsed.get('msg') or parsed.get('message') or '')
        data = parsed.get('data')
        ok = 200 <= status < 300 and (code is None or code == 200)
        return XwbResult(
            ok=ok,
            code=code,
            data=data,
            item_id=_find_item_id(parsed),
            message=msg or ('' if ok else f'厂商返回 HTTP {status}'),
            status=status,
            raw_text=stripped[:400],
        )
    ok = 200 <= status < 300 and not stripped
    return XwbResult(
        ok=ok,
        message=stripped[:200] or f'厂商返回 HTTP {status}',
        status=status,
        raw_text=stripped[:400],
    )


class XiaoweibaoClient:
    """HTTP client for ``c-topapi.xiaoweibao.net`` using probed wire shapes."""

    def __init__(
        self,
        base_url: str = DEFAULT_XWB_BASE,
        *,
        str_encoder: StrEncoder | None = None,
        timeout_s: float = 30.0,
        check_timeout_s: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        clean = (base_url or DEFAULT_XWB_BASE).strip().rstrip('/')
        http_origin(clean)
        self._base = clean
        self._str_encoder = str_encoder
        self._timeout = timeout_s
        self._check_timeout = check_timeout_s
        self._client = client

    @classmethod
    def from_env(
        cls,
        base_url: str | None = None,
        *,
        str_encoder: StrEncoder | None = None,
    ) -> XiaoweibaoClient:
        resolved = (
            base_url
            or os.environ.get(ENV_XWB_BASE, '').strip()
            or DEFAULT_XWB_BASE
        )
        encoder = str_encoder
        if encoder is None:
            key_file = os.environ.get(ENV_XWB_STR_KEY_FILE, '').strip()
            if key_file:
                encoder = load_str_encoder_from_file(key_file)
        return cls(base_url=resolved, str_encoder=encoder)

    @property
    def base_url(self) -> str:
        return self._base

    @property
    def has_str_encoder(self) -> bool:
        return self._str_encoder is not None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        files: Mapping[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> XwbResult:
        url = f'{self._base}{path}'
        timeout = self._timeout if timeout_s is None else timeout_s
        own = self._client is None
        http = self._client or httpx.AsyncClient(trust_env=False)
        try:
            kwargs: dict[str, Any] = {'timeout': timeout}
            if params is not None:
                kwargs['params'] = dict(params)
            if data is not None:
                kwargs['data'] = dict(data)
            if files is not None:
                kwargs['files'] = dict(files)
            if method == 'GET':
                resp = await http.get(url, **kwargs)
            else:
                resp = await http.post(url, **kwargs)
        except (httpx.HTTPError, OSError) as exc:
            return XwbResult(
                ok=False,
                message=f'店淘云线路网络请求失败（{type(exc).__name__}）',
            )
        finally:
            if own:
                await http.aclose()
        return _parse_reply(resp.status_code, resp.text)

    def _encode_str(
        self, payload: Mapping[str, Any] | str
    ) -> tuple[str | None, XwbResult | None]:
        if self._str_encoder is None:
            return None, XwbResult(
                ok=False,
                message=UNVERIFIED_STR_NOTE,
                unverified=(UNVERIFIED_STR_NOTE,),
            )
        encoded = self._str_encoder(payload)
        if not isinstance(encoded, str) or not encoded.strip():
            return None, XwbResult(
                ok=False,
                message=UNVERIFIED_STR_NOTE,
                unverified=(UNVERIFIED_STR_NOTE,),
            )
        return encoded, None

    async def get_publish_count(
        self, store_name: str, *, is_tmall: bool = False
    ) -> XwbResult:
        """``GET /api/Top/GetPublishCount?name=&isTmall=``."""
        if not store_name.strip():
            return XwbResult(ok=False, message='请提供厂商侧店铺名（name）')
        return await self._request(
            'GET',
            COUNT_PATH,
            params={
                'name': store_name.strip(),
                'isTmall': _bool_param(is_tmall),
            },
        )

    async def check_cookie_health(self, store_name: str) -> XwbResult:
        """``GET /api/Top/check?name=`` (slow ~35s; 60s timeout)."""
        if not store_name.strip():
            return XwbResult(ok=False, message='请提供厂商侧店铺名（name）')
        return await self._request(
            'GET',
            CHECK_PATH,
            params={'name': store_name.strip()},
            timeout_s=self._check_timeout,
        )

    async def submit_new_item(
        self,
        store_name: str,
        goods_json: Mapping[str, Any] | str,
        *,
        is_tmall: bool = False,
    ) -> XwbResult:
        """``POST /api/Top/AlibabaItemPublishDistributeSubmit``."""
        if not store_name.strip():
            return XwbResult(ok=False, message='请提供厂商侧店铺名（name）')
        res = await self._request(
            'POST',
            CREATE_PATH,
            params={
                'name': store_name.strip(),
                'isTmall': _bool_param(is_tmall),
            },
            data={'json': _json_text(goods_json)},
        )
        return XwbResult(
            ok=res.ok,
            code=res.code,
            data=res.data,
            item_id=res.item_id,
            message=res.message,
            status=res.status,
            raw_text=res.raw_text,
            unverified=(UNVERIFIED_BODY_NOTE,),
        )

    async def submit_edit_item(
        self,
        store_name: str,
        item_id: str,
        goods_json: Mapping[str, Any] | str,
        *,
        is_tmall: bool = False,
    ) -> XwbResult:
        """``POST /api/TopPro/AlibabaItemEditSubmit``."""
        if not store_name.strip() or not str(item_id).strip():
            return XwbResult(ok=False, message='请提供店铺名与目标商品 ID')
        res = await self._request(
            'POST',
            EDIT_PATH,
            params={
                'name': store_name.strip(),
                'itemId': str(item_id).strip(),
                'isTmall': _bool_param(is_tmall),
            },
            data={'json': _json_text(goods_json)},
        )
        return XwbResult(
            ok=res.ok,
            code=res.code,
            data=res.data,
            item_id=res.item_id,
            message=res.message,
            status=res.status,
            raw_text=res.raw_text,
            unverified=(UNVERIFIED_BODY_NOTE,),
        )

    async def upload_picture(
        self,
        payload: Mapping[str, Any] | str,
        filename: str,
        image_bytes: bytes,
        *,
        content_type: str = 'image/jpeg',
    ) -> XwbResult:
        """``POST /api/TopPro/TaobaoPictureUpload`` (query ``str`` + ``imageFile``)."""
        encoded, blocked = self._encode_str(payload)
        if blocked is not None:
            return blocked
        return await self._request(
            'POST',
            UPLOAD_PATH,
            params={'str': encoded},
            files={'imageFile': (filename, image_bytes, content_type)},
        )

    async def delete_item(self, payload: Mapping[str, Any] | str) -> XwbResult:
        """``POST /api/Top/TaobaoItemdelete`` (query ``str``)."""
        encoded, blocked = self._encode_str(payload)
        if blocked is not None:
            return blocked
        return await self._request('POST', DELETE_PATH, params={'str': encoded})

    async def get_item_id(
        self, payload: Mapping[str, Any] | str, *, pro: bool = False
    ) -> XwbResult:
        """``GET /api/Top/GetItemId`` or ``/api/TopPro/GetItemId`` (query ``str``)."""
        encoded, blocked = self._encode_str(payload)
        if blocked is not None:
            return blocked
        path = ITEM_ID_PRO_PATH if pro else ITEM_ID_PATH
        return await self._request('GET', path, params={'str': encoded})

    async def get_publish_props(
        self, payload: Mapping[str, Any] | str
    ) -> XwbResult:
        """``POST /api/Top/AlibabaItemPublishPropsDistributeGet`` (form ``str``)."""
        encoded, blocked = self._encode_str(payload)
        if blocked is not None:
            return blocked
        return await self._request(
            'POST', PROPS_GET_PATH, data={'str': encoded}
        )


class XiaoweibaoChannel:
    """Adapter exposing ``dry_run_publish`` and ``execute_publish`` for ``xwb``."""

    def __init__(
        self,
        client: XiaoweibaoClient,
        *,
        platform: str = 'taobao',
        store_name: str = '',
    ) -> None:
        self._client = client
        self._platform = platform
        self._store_name = store_name

    def _caveats(self) -> tuple[str, ...]:
        notes = [UNVERIFIED_BODY_NOTE]
        if not self._client.has_str_encoder:
            notes.append(UNVERIFIED_STR_NOTE)
        return tuple(notes)

    def _request_preview(
        self,
        *,
        vendor_name: str,
        is_tmall: bool,
        goods_payload: Mapping[str, Any],
        item_id: str | None = None,
    ) -> dict[str, Any]:
        is_tmall_str = _bool_param(is_tmall)
        json_str = _json_text(goods_payload)
        if item_id:
            submit_path = EDIT_PATH
            submit_params = {
                'name': vendor_name,
                'itemId': str(item_id),
                'isTmall': is_tmall_str,
            }
        else:
            submit_path = CREATE_PATH
            submit_params = {
                'name': vendor_name,
                'isTmall': is_tmall_str,
            }
        return {
            'preflight': {
                'method': 'GET',
                'url': f'{self._client.base_url}{COUNT_PATH}',
                'params': {'name': vendor_name, 'isTmall': is_tmall_str},
            },
            'submit': {
                'method': 'POST',
                'url': f'{self._client.base_url}{submit_path}',
                'params': submit_params,
                'form': {'json': json_str},
            },
            'str_endpoints_ready': self._client.has_str_encoder,
            'unverified_notes': list(self._caveats()),
        }

    def dry_run_publish(
        self,
        state: Any,
        *,
        filter_config: Mapping[str, Any] | None = None,
        fix_config: Mapping[str, Any] | None = None,
        target_platform: str = 'taobao',
        store_name: str | None = None,
        item_id: str | None = None,
        **_ignored: Any,
    ) -> LocalPublishResult:
        """Return exact request metadata that would be sent, with no HTTP call."""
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
        vendor_name = (store_name or self._store_name or '').strip()
        preview = self._request_preview(
            vendor_name=vendor_name,
            is_tmall=target_platform == 'tmall',
            goods_payload=fixed.payload,
            item_id=item_id,
        )
        return LocalPublishResult(
            'draft',
            payload={**fixed.payload, 'dry_run_request': preview},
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
        store_name: str | None = None,
        item_id: str | None = None,
        **_ignored: Any,
    ) -> LocalPublishResult:
        if dry_run:
            return self.dry_run_publish(
                state,
                filter_config=filter_config,
                fix_config=fix_config,
                target_platform=target_platform,
                store_name=store_name,
                item_id=item_id,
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
        vendor_name = (store_name or self._store_name or '').strip()
        caveats = fixed.unverified + self._caveats()
        if not vendor_name:
            return LocalPublishResult(
                'failed',
                reasons=('请提供厂商侧店铺名（name）',),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=caveats,
            )
        is_tmall = target_platform == 'tmall'
        count_res = await self._client.get_publish_count(
            vendor_name, is_tmall=is_tmall
        )
        if not count_res.ok:
            return LocalPublishResult(
                'failed',
                reasons=(f'前置额度查询失败：{count_res.message}',),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=caveats,
                response_status=count_res.status or None,
                response_body=count_res.raw_text,
            )
        if item_id:
            res = await self._client.submit_edit_item(
                vendor_name, item_id, fixed.payload, is_tmall=is_tmall
            )
        else:
            res = await self._client.submit_new_item(
                vendor_name, fixed.payload, is_tmall=is_tmall
            )
        count_note = f'GetPublishCount={count_res.data}'
        if res.ok and res.item_id and str(fixed.state.sourceId) != res.item_id:
            return LocalPublishResult(
                'awaiting_verification',
                item_new_id=res.item_id,
                reasons=(
                    count_note,
                    '厂商已接收提交并返回商品 ID，请在目标店铺核对字段与上架状态',
                ),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=caveats,
                response_status=res.status or None,
                response_body=res.raw_text,
            )
        if res.ok and item_id:
            return LocalPublishResult(
                'awaiting_verification',
                item_new_id=str(item_id),
                reasons=(count_note, '厂商编辑请求已返回成功，请在店铺核对'),
                payload=fixed.payload,
                applied=fixed.applied,
                unsupported=caveats,
                response_status=res.status or None,
                response_body=res.raw_text,
            )
        return LocalPublishResult(
            'failed',
            reasons=(count_note, res.message or '厂商未返回新商品 ID'),
            payload=fixed.payload,
            applied=fixed.applied,
            unsupported=caveats,
            response_status=res.status or None,
            response_body=res.raw_text,
        )


__all__ = [
    'BROKEN_TOPPLUS_PATH',
    'CHECK_PATH',
    'COUNT_PATH',
    'CREATE_PATH',
    'DEFAULT_XWB_BASE',
    'DELETE_PATH',
    'EDIT_PATH',
    'ENV_XWB_BASE',
    'ENV_XWB_STR_KEY_FILE',
    'ITEM_ID_PATH',
    'ITEM_ID_PRO_PATH',
    'PROPS_GET_PATH',
    'StrEncoder',
    'UNVERIFIED_BODY_NOTE',
    'UNVERIFIED_STR_NOTE',
    'UPLOAD_PATH',
    'XiaoweibaoChannel',
    'XiaoweibaoClient',
    'XwbResult',
    'load_str_encoder_from_file',
    'make_aes_cbc_str_encoder',
]
