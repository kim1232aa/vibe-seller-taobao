"""Browser-page Yinhe upload and form-save transport for Material Center."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import mimetypes
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from app.browser.external_cdp import assert_external_action_allowed
from app.main_3_4.cdp_driver import CdpDriverError
from app.main_3_4.http_mtop import MtopErrorKind, extract_punish_url
from app.main_3_4.http_qianniu_types import QianniuHttpError
from app.main_3_4.http_qianniu_upload import upload_image_in_page
from app.main_3_4.qianniu_material_browser import (
    MaterialQuery,
    MaterialReadError,
    _collect_frames,
    _pick_frame,
    _safe_cleanup,
    _seller_home_url,
)
from app.main_3_4.session_provider import resolve_session_for_store
from app.main_3_4.x5sec import (
    bring_page_to_front,
    challenge_tab,
    open_challenge,
    record_pending_challenge,
    remember_challenge_opened,
)
from app.material_center.qianniu_sync import (
    QianniuMaterialCenterRow,
    fetch_material_center_item_with_meta,
)
from app.models.store import Store
from app.taobao_publish.upload_transport import page_upload_chunks

_YINHE_ORIGIN = 'https://sale.taobao.com'
_UPLOAD_IMAGE_URL = f'{_YINHE_ORIGIN}/dpss/yinhe/upload/uploadImage.do'
_SAVE_FORM_URL = f'{_YINHE_ORIGIN}/dpss/yinhe/form/save.do'
_MATERIAL_MGMT_URL = (
    'https://myseller.taobao.com/home.htm/material-center/material-management'
)

_PAGE_UPLOAD_YINHE_JS = r"""
async ({chunks, name, mime, url}) => {
  const visibleChallenge = [...document.querySelectorAll(
    '#baxia-dialog-content, #nc_1_wrapper, iframe[src*="/punish"]'
  )].some(el => el.getClientRects().length > 0);
  if (/\b(?:punish|captcha|verify)\b|__x5sec/i.test(location.pathname)
      || visibleChallenge) {
    return {error: 'human_required', status: 0, body: ''};
  }
  const readTbToken = () => {
    const m = /(?:^|;\s*)_tb_token_=([^;]+)/.exec(document.cookie || '');
    if (m && m[1]) {
      try { return decodeURIComponent(m[1]); } catch { return m[1]; }
    }
    const wt = window._tb_token_ || window.__tb_token__ || window.token?.value;
    if (typeof wt === 'string' && wt.trim()) return wt.trim();
    const inp = document.querySelector('input[name="_tb_token_"]');
    return inp && typeof inp.value === 'string' ? inp.value.trim() : '';
  };
  const parts = [];
  for (const c of chunks) {
    const raw = atob(c);
    const arr = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) arr[i] = raw.charCodeAt(i);
    parts.push(arr);
  }
  const tok = readTbToken();
  const target = new URL(url, 'https://sale.taobao.com');
  if (tok && !target.searchParams.has('_tb_token_')) {
    target.searchParams.set('_tb_token_', tok);
  }
  const fd = new FormData();
  fd.append('filename', name);
  if (tok) fd.append('_tb_token_', tok);
  fd.append('file', new Blob(parts, {type: mime}), name);
  try {
    const r = await fetch(target.toString(), {
      method: 'POST',
      body: fd,
      credentials: 'include',
      redirect: 'manual',
      signal: AbortSignal.timeout(45000),
    });
    if (r.type === 'opaqueredirect') return {status: 302, body: ''};
    return {status: r.status, body: await r.text()};
  } catch (e) {
    return {status: 0, body: '', error: String(e)};
  }
}
"""

_PAGE_SAVE_FORM_JS = r"""
async ({url, fields}) => {
  const visibleChallenge = [...document.querySelectorAll(
    '#baxia-dialog-content, #nc_1_wrapper, iframe[src*="/punish"]'
  )].some(el => el.getClientRects().length > 0);
  if (/\b(?:punish|captcha|verify)\b|__x5sec/i.test(location.pathname)
      || visibleChallenge) {
    return {error: 'human_required', status: 0, body: ''};
  }
  const readTbToken = () => {
    const m = /(?:^|;\s*)_tb_token_=([^;]+)/.exec(document.cookie || '');
    if (m && m[1]) {
      try { return decodeURIComponent(m[1]); } catch { return m[1]; }
    }
    const wt = window._tb_token_ || window.__tb_token__ || window.token?.value;
    if (typeof wt === 'string' && wt.trim()) return wt.trim();
    const inp = document.querySelector('input[name="_tb_token_"]');
    return inp && typeof inp.value === 'string' ? inp.value.trim() : '';
  };
  const tok = readTbToken();
  const merged = {...fields};
  if (tok && !merged._tb_token_) merged._tb_token_ = tok;
  const encoded = Object.entries(merged)
    .filter(([, v]) => v !== null && v !== undefined)
    .map(([k, v]) => [k, typeof v === 'object' ? JSON.stringify(v) : v])
    .map(([k, v]) => `${k}=${typeof v === 'string' ? encodeURIComponent(v) : v}`)
    .join('&');
  try {
    const r = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
        Accept: 'application/json',
      },
      body: encoded,
      credentials: 'include',
      redirect: 'manual',
      signal: AbortSignal.timeout(30000),
    });
    if (r.type === 'opaqueredirect') return {status: 302, body: ''};
    return {status: r.status, body: await r.text()};
  } catch (e) {
    return {status: 0, body: '', error: String(e)};
  }
}
"""


class MaterialWritebackError(RuntimeError):
    """Structured error raised during Material Center Qianniu writeback."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        punish_url: str | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.punish_url = punish_url
        super().__init__(message)


class YinheWritebackTransport(Protocol):
    """Abstract transport for testing or executing Qianniu Material writeback."""

    async def fetch_item_and_meta(
        self, item_id: str
    ) -> tuple[QianniuMaterialCenterRow, dict[str, dict[str, Any]]] | None: ...

    async def upload_image(
        self,
        file_path: Path,
        *,
        upload_action: str | None = None,
    ) -> str: ...

    async def save_field(
        self,
        meta: Mapping[str, Any],
        value: Any,
    ) -> None: ...


def _normalize_alicdn_url(raw_url: object) -> str | None:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    cleaned = raw_url.strip()
    if cleaned.startswith('//'):
        cleaned = 'https:' + cleaned
    parsed = urlsplit(cleaned)
    host = (parsed.hostname or '').lower()
    if parsed.scheme != 'https' or not host.endswith('.alicdn.com'):
        return None
    return cleaned


def _extract_uploaded_url_from_body(body: Any) -> str | None:
    if not isinstance(body, Mapping):
        return None
    if body.get('success') is False:
        return None
    for candidate in (
        body.get('imgUrl'),
        body.get('url'),
        body.get('data'),
        (body.get('data') or {}).get('imgUrl')
        if isinstance(body.get('data'), Mapping)
        else None,
        (body.get('data') or {}).get('url')
        if isinstance(body.get('data'), Mapping)
        else None,
        (body.get('object') or {}).get('url')
        if isinstance(body.get('object'), Mapping)
        else None,
    ):
        url = _normalize_alicdn_url(candidate)
        if url:
            return url
    return None


def _parse_json_safe(raw: str) -> Any:
    import json  # noqa: PLC0415

    text = raw.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _inspect_raw_response(
    raw: Mapping[str, Any], *, action_label: str
) -> dict[str, Any]:
    err = raw.get('error')
    if err == 'human_required':
        raise MaterialWritebackError(
            'human_required',
            '千牛要求滑块/安全验证，请先到浏览器完成人工验证后重试。',
        )
    if err == 'session_unavailable':
        raise MaterialWritebackError(
            'session_unavailable',
            '千牛登录已失效，请先打开店铺浏览器登录千牛后再试。',
        )
    status = int(raw.get('status') or 0)
    body_text = str(raw.get('body') or '')
    body = _parse_json_safe(body_text)
    punish_url = extract_punish_url('', body, body_text, origin=_YINHE_ORIGIN)
    if punish_url or any(
        marker in body_text
        for marker in (
            'baxia-dialog-content',
            'nc_1_wrapper',
            'FAIL_SYS_USER_VALIDATE',
            '_____tmd_____/punish',
        )
    ):
        raise MaterialWritebackError(
            'human_required',
            '千牛触发安全验证，请先点右上角「过验证」人工完成后重试。',
            punish_url=punish_url,
        )
    if status == 302 or any(
        marker in body_text
        for marker in ('loginmyseller.taobao.com', '扫码登录', '密码登录')
    ):
        raise MaterialWritebackError(
            'session_unavailable',
            '千牛登录态已过期，请先打开店铺浏览器重新登录。',
        )
    if err:
        raise MaterialWritebackError(
            'network_error', f'{action_label}网络异常：{err}'
        )
    if not 200 <= status < 300:
        raise MaterialWritebackError(
            'network_error', f'{action_label}返回 HTTP {status}，请稍后重试。'
        )
    if not isinstance(body, dict):
        raise MaterialWritebackError(
            'parse_error',
            f'{action_label}返回内容无法解析，请确认千牛页面状态。',
        )
    return body


async def _surface_challenge(
    store_id: str, punish_url: str | None, page: Any
) -> None:
    if punish_url:
        record_pending_challenge(store_id, punish_url)
    if page is None:
        return
    try:
        if punish_url:
            tab = await challenge_tab(page, punish_url)
            res = await open_challenge(tab, punish_url=punish_url)
            if res.get('opened'):
                remember_challenge_opened(
                    store_id, tab, punish_url, res.get('x5sec_before')
                )
        else:
            await bring_page_to_front(page)
    except Exception:
        pass


class BrowserYinheWritebackTransport:
    """Executes Material Center uploads and ``form/save.do`` inside store Chrome."""

    def __init__(self, store: Store, manager: Any) -> None:
        self._store = store
        self._manager = manager
        self._opened: Any = None
        self._cleanup: Any = None
        self._frame: Any = None

    async def __aenter__(self) -> BrowserYinheWritebackTransport:
        return self

    async def __aexit__(self, *_args: object) -> None:
        await _safe_cleanup(self._cleanup)
        self._cleanup = None
        self._frame = None
        self._opened = None

    async def _ensure_frame(self) -> tuple[Any, Any]:
        if self._frame is not None and self._opened is not None:
            return self._opened, self._frame
        opened, cleanup = await resolve_session_for_store(
            self._store,
            manager=self._manager,
            route_url=_seller_home_url(self._store),
        )
        if opened is None:
            raise MaterialWritebackError(
                'session_unavailable',
                '请先打开已绑定的店铺浏览器并确认千牛已登录。',
            )
        assert_external_action_allowed(opened.session, 'open_tab')
        self._opened = opened
        self._cleanup = cleanup

        frame, err = await _pick_frame(
            _collect_frames(opened.driver), query=MaterialQuery.MATERIALS
        )
        if frame is None and err != 'human_required':
            open_page = getattr(opened.driver, 'open_page', None)
            if callable(open_page):
                try:
                    await open_page(_MATERIAL_MGMT_URL)
                except CdpDriverError:
                    pass
                frame, err = await _pick_frame(
                    _collect_frames(opened.driver),
                    query=MaterialQuery.MATERIALS,
                )
        if err == 'human_required':
            await _surface_challenge(
                self._store.id, None, getattr(opened.driver, 'page', None)
            )
            raise MaterialWritebackError(
                'human_required',
                '千牛触发安全验证，请先到浏览器人工拖滑块完成后再试。',
            )
        if frame is None:
            raise MaterialWritebackError(
                'session_unavailable',
                '未找到已登录的千牛页面，请先打开店铺浏览器登录。',
            )
        self._frame = frame
        return opened, frame

    async def fetch_item_and_meta(
        self, item_id: str
    ) -> tuple[QianniuMaterialCenterRow, dict[str, dict[str, Any]]] | None:
        try:
            return await fetch_material_center_item_with_meta(
                self._store, self._manager, item_id
            )
        except MaterialReadError as exc:
            if exc.code == 'human_required':
                raise MaterialWritebackError(
                    'human_required',
                    '千牛要求滑块/安全验证，请先点「过验证」人工完成后重试。',
                ) from exc
            if exc.code == 'session_unavailable':
                raise MaterialWritebackError(
                    'session_unavailable',
                    '请先打开已绑定的店铺浏览器并确认千牛已登录。',
                ) from exc
            raise MaterialWritebackError(
                'network_error', f'查询千牛商品素材失败（{exc.code}）。'
            ) from exc

    async def upload_image(
        self,
        file_path: Path,
        *,
        upload_action: str | None = None,
    ) -> str:
        opened, frame = await self._ensure_frame()
        raw_bytes = await asyncio.to_thread(file_path.read_bytes)
        mime = mimetypes.guess_type(file_path.name)[0] or 'image/jpeg'
        chunks = page_upload_chunks(raw_bytes)
        page = getattr(opened.driver, 'page', None)

        urls: list[str] = []
        if upload_action:
            action = upload_action.strip()
            if action.startswith('/'):
                urls.append(f'{_YINHE_ORIGIN}{action}')
            elif action.startswith('https://'):
                urls.append(action)
        urls.append(_UPLOAD_IMAGE_URL)

        last_err: str | None = None
        for endpoint in urls:
            raw = await frame.evaluate(
                _PAGE_UPLOAD_YINHE_JS,
                {
                    'chunks': chunks,
                    'name': file_path.name,
                    'mime': mime,
                    'url': endpoint,
                },
            )
            try:
                body = _inspect_raw_response(raw, action_label='上传素材图')
            except MaterialWritebackError as exc:
                if exc.code in ('human_required', 'session_unavailable'):
                    if exc.code == 'human_required':
                        await _surface_challenge(
                            self._store.id, exc.punish_url, page
                        )
                    raise
                last_err = exc.message
                continue
            url = _extract_uploaded_url_from_body(body)
            if url:
                return url
            msg = str(body.get('message') or body.get('msg') or '').strip()
            last_err = msg or '上传接口未返回可用图片地址'

        if page is not None:
            try:
                uploaded = await upload_image_in_page(file_path, page)
                return uploaded.url
            except QianniuHttpError as exc:
                if exc.kind is MtopErrorKind.HUMAN_REQUIRED:
                    await _surface_challenge(
                        self._store.id, exc.punish_url, page
                    )
                    raise MaterialWritebackError(
                        'human_required',
                        '上传图片触发千牛安全验证，请到浏览器人工完成后重试。',
                        punish_url=exc.punish_url,
                    ) from exc
                raise MaterialWritebackError(
                    'upload_failed', f'上传图片到淘宝空间失败：{exc}'
                ) from exc

        raise MaterialWritebackError(
            'upload_failed', last_err or '上传素材图片到千牛失败。'
        )

    async def save_field(self, meta: Mapping[str, Any], value: Any) -> None:
        opened, frame = await self._ensure_frame()
        page = getattr(opened.driver, 'page', None)
        post_form_data = {str(meta['material_key']): value}
        fields: dict[str, Any] = {
            'bizId': meta.get('biz_id'),
            'bizType': meta.get('biz_type'),
            'domainId': meta.get('domain_id'),
            'domainType': meta.get('domain_type'),
            'operatorType': 1,
            'postFormDatas': [
                {
                    'templateId': meta.get('template_id'),
                    'postFormData': post_form_data,
                }
            ],
        }
        if meta.get('making_context') is not None:
            fields['makingContext'] = meta['making_context']
        if meta.get('version_info') is not None:
            fields['versionInfo'] = meta['version_info']

        raw = await frame.evaluate(
            _PAGE_SAVE_FORM_JS,
            {'url': _SAVE_FORM_URL, 'fields': fields},
        )
        try:
            body = _inspect_raw_response(raw, action_label='保存素材到千牛')
        except MaterialWritebackError as exc:
            if exc.code == 'human_required':
                await _surface_challenge(self._store.id, exc.punish_url, page)
            raise
        if body.get('success') is not True or body.get('code') == 101:
            msg = str(body.get('message') or body.get('msg') or '').strip()
            raise MaterialWritebackError(
                'save_failed', msg or '千牛拒绝保存该素材，请检查格式要求。'
            )
