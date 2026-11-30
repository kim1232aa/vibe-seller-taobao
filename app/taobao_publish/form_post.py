"""Shared page-side POST helper and challenge classifier."""

from __future__ import annotations

POST_FORM_JS = """
async ({url, documentUrl, headers, body, timeoutMs}) => {
  if (location.href !== documentUrl) {
    return {status: 0, body: '', request_not_sent: true, error: 'Publish page changed before submit'};
  }
  try {
    const response = await fetch(url, {
      method: 'POST', mode: 'same-origin', credentials: 'include',
      redirect: 'manual', headers, body,
      signal: AbortSignal.timeout(timeoutMs),
    });
    return {status: response.status, body: await response.text()};
  } catch (error) {
    return {status: 0, body: '', error: error.name};
  }
}
"""

PUNISH_MARKERS = (
    '_____tmd_____/punish',
    '/_____tmd_____/slide',
    'bixi.alicdn.com/punish/punish',
    'nc_1_n1z',
    'x5secdata',
    'anti_creep',
    'captcha',
    'fail_sys_user_validate',
    'rgv587',
)

SUBMIT_LIMIT_MARKER = 'ErrSubmitLimit'


def classify_gate(text: str, status: int = 0) -> str | None:
    """Map a response to a gate code or ``None``.

    Returns ``'rate_limited'`` / ``'slider_required'`` /
    ``'header_unavailable'`` using the same markers the browser adapter uses.
    """
    lower = (text or '').lower().replace('\\/', '/')
    if SUBMIT_LIMIT_MARKER in text or status == 429:
        return 'rate_limited'
    if any(marker in lower for marker in PUNISH_MARKERS):
        return 'slider_required'
    if status in (401, 403, 419, 420):
        return 'header_unavailable'
    return None


def read_global_js(names: tuple[str, ...]) -> str:
    """Read scalar page globals; return ``{name: value}`` for hits."""
    quoted = ', '.join(repr(name) for name in names)
    return (
        '() => {'
        f'const names = [{quoted}];'
        'const out = {};'
        'for (const name of names) {'
        '  const value = window[name];'
        '  if (typeof value === "string" && value) out[name] = value;'
        '}'
        'return out;'
        '}'
    )
