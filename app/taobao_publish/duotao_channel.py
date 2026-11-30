"""Channel 2 (shop plugin): local publish that reports the page's X5 token.

From the channel-2 manual: ``TbPublishPage`` → ``TbSubmitHeaders`` → ``TbX5``
→ ``SubmitToTB``. The X5 value is read per submit (``out lastX5``), never
reused, and header acquisition is the same page/cookie set the local channel
uses.

What is and is not evidenced here:

- The reference Go binary's X5 mechanism is ``(*TaoBao).X5Sec`` /
  ``doX5SecV1`` / ``doX5SecV3``: read ``punish?x5secdata=...`` → solve the
  challenge → read back the fresh ``x5sec`` **cookie** → replay the request.
  The carrier is the cookie, which the page's own ``fetch`` already sends.
- 店淘助手's ``SubmitToTB`` / ``TbX5()`` bodies are DNGuard-stripped, so the
  form field name it uses for X5 (if any) is **not recovered**. This channel
  does not invent one. It reads the X5 value the page currently holds and
  reports where it came from, so a submit that fails for want of X5 can be
  told apart from one that failed for another reason.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from app.taobao_publish.local_channel import LocalQianniuChannel

X5_COOKIE = 'x5sec'

_X5_JS = """
() => {
  const out = {value: '', source: ''};
  const inputs = Array.from(document.querySelectorAll('input[type=hidden]'));
  for (let i = 0; i < inputs.length; i++) {
    const el = inputs[i];
    const name = (el.name || el.id || '').toLowerCase();
    if (name === 'x5secdata' && el.value) {
      out.value = el.value;
      out.source = 'input:x5secdata';
      return out;
    }
  }
  try {
    const q = new URLSearchParams(location.search);
    if (q.get('x5secdata')) {
      out.value = q.get('x5secdata');
      out.source = 'query:x5secdata';
      return out;
    }
  } catch (error) {}
  const m = document.cookie.match(/(?:^|;\\s*)x5sec=([^;]+)/);
  if (m) {
    out.value = decodeURIComponent(m[1]);
    out.source = 'cookie:x5sec';
  }
  return out;
}
"""


async def scan_x5(page: Any) -> tuple[str, str]:
    """Return ``(value, source)`` for the page's X5 token; ``('', '')`` if none."""
    try:
        found = await page.evaluate(_X5_JS)
    except Exception:
        return '', ''
    if isinstance(found, Mapping) and isinstance(found.get('value'), str):
        source = found.get('source')
        return found['value'], source if isinstance(source, str) else ''
    return '', ''


def x5_note(value: str, source: str) -> str:
    """A human-readable provenance line for the publish record."""
    if not value:
        return '页面未提供 X5（x5sec）值'
    return f'X5 来源：{source}'


class DuotaoChannel(LocalQianniuChannel):
    """Channel 2: the verified local wire, plus X5 provenance on the result.

    The X5 value is read right before the POST, the way ``TbSubmitByLocal``
    takes ``out lastX5`` per submit. It is reported, not posted: the carrier
    the reference binaries use is the ``x5sec`` cookie, which the page's own
    ``fetch`` already sends.
    """

    async def _submit(self, *args, **kwargs):
        self._x5_notes = []
        result = await super()._submit(*args, **kwargs)
        return replace(result, reasons=(*result.reasons, *self._x5_notes))

    async def _extra_fields(self, page, _merged, _state, _platform, *, item_id):
        value, source = await scan_x5(page)
        self._x5_notes.append(x5_note(value, source))
        return []


__all__ = ['DuotaoChannel', 'scan_x5', 'x5_note', 'X5_COOKIE']
