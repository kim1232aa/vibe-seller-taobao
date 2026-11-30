"""Page-context image transport for Taobao's picture upload endpoint.

The request has to leave from the logged-in page's own JavaScript context: a
bare HTTP client gets ``RGV587`` / ``FAIL_SYS_USER_VALIDATE`` because it carries
no browser fingerprint, TLS profile, or page origin.

This module owns only the wire mechanics — chunking, the JS call, timeout and
shape checks. Pacing and challenge handling live in
:mod:`app.taobao_publish.upload_service`.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Mapping
from typing import Any

PAGE_UPLOAD_CHUNK_CHARS = 60000

PAGE_UPLOAD_JS = """
async ({chunks, name, mime, url, fields, bytesFieldName}) => {
  const parts = [];
  for (const c of chunks) {
    const raw = atob(c);
    const part = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) part[i] = raw.charCodeAt(i);
    parts.push(part);
  }
  const fd = new FormData();
  for (const [key, value] of Object.entries(fields || {name})) fd.append(key, value);
  fd.append(bytesFieldName || 'file', new Blob(parts, {type: mime}), name);
  try {
    const r = await fetch(url, {method: 'POST', body: fd, credentials: 'include', redirect: 'error'});
    return {status: r.status, body: await r.text()};
  } catch (e) {
    return {status: 0, body: '', error: String(e)};
  }
}
"""


class UploadTransportError(RuntimeError):
    """The transport could not produce a readable result."""

    def __init__(self, detail: str, kind: str) -> None:
        self.kind = kind
        super().__init__(detail)


def page_upload_chunks(content: bytes) -> list[str]:
    """Split ``content`` into independently decodable base64 chunks.

    Every chunk is a whole number of 3-byte groups, so ``atob`` on any one of
    them yields exactly ``len(chunk) * 3 // 4`` bytes and concatenating the
    decoded parts reproduces ``content`` byte for byte.
    """
    chunk_bytes = PAGE_UPLOAD_CHUNK_CHARS // 4 * 3
    return [
        base64.b64encode(content[i : i + chunk_bytes]).decode('ascii')
        for i in range(0, len(content), chunk_bytes)
    ]


class PageUploadTransport:
    """POST one image through a Playwright page and return the raw result."""

    def __init__(
        self,
        page: Any,
        content: bytes,
        name: str,
        mime: str,
        url: str,
        *,
        timeout_s: float = 90,
        fields: Mapping[str, str] | None = None,
        bytes_field_name: str | None = None,
    ) -> None:
        self._page = page
        self._payload = {
            'chunks': page_upload_chunks(content),
            'name': name,
            'mime': mime,
            'url': url,
        }
        if fields is not None:
            self._payload['fields'] = dict(fields)
        if bytes_field_name is not None:
            self._payload['bytesFieldName'] = bytes_field_name
        self._timeout_s = timeout_s

    async def post(self) -> Mapping[str, Any]:
        try:
            raw = await asyncio.wait_for(
                self._page.evaluate(PAGE_UPLOAD_JS, self._payload),
                timeout=self._timeout_s,
            )
        except TimeoutError as exc:
            raise UploadTransportError(
                'Upload did not answer inside the page context',
                'network_error',
            ) from exc
        except Exception as exc:
            raise UploadTransportError(
                f'Upload failed inside the page context ({type(exc).__name__})',
                'network_error',
            ) from exc
        if not isinstance(raw, Mapping):
            raise UploadTransportError(
                'Upload returned no readable result', 'parse_error'
            )
        return raw
