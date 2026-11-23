"""Qianniu v2 editor helpers for the store's browser-use heredoc.

This module does not connect to a browser. Pass the wrapper's CDP, JS and
input helpers and keep the whole edit on one task-owned session. It does
not handle authentication, approvals, or finding the approved listing.
"""

from collections.abc import Callable, Mapping, Sequence
import json
import math
import re
import sys
from time import monotonic, sleep
from typing import Literal, NamedTuple
from urllib.parse import SplitResult, parse_qs, urlsplit

Point = tuple[float, float]
Phase = Literal['PRE', 'FILL', 'POST']
_JS = Callable[[str], object]
_Click = Callable[[float, float], object]

_SUCCESS_HOST = 'item.upload.taobao.com'
_MEDIA_HOST = 'sucai.wangpu.taobao.com'
_ITEM_ID = re.compile(r'[0-9]+')


class EditorState(NamedTuple):
    """Fresh DOM/URL observations; unknown values are None, not guesses."""

    item_id: str | None
    title: str | None
    errors: int | None = None
    title_count: int | None = None
    fields: Mapping[str, str] | None = None
    document_token: float | None = None


class GateResult(NamedTuple):
    """Last phase reached; POST/SKIP means a write may have happened."""

    phase: Phase
    decision: Literal['SKIP', 'VERIFIED']
    reason: str | None = None


class Box(NamedTuple):
    """A rectangle in viewport CSS pixels (not document or screen pixels)."""

    x: float
    y: float
    width: float
    height: float


def _https_url(url: str, host: str) -> SplitResult | None:
    if not isinstance(url, str) or re.search(r'[\x00-\x20\x7f\\]', url):
        return None
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme == 'https'
            and parsed.hostname == host
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        ):
            return parsed
    except ValueError:
        return None
    return None


def success_primary_id(url: str) -> str | None:
    """Read the one numeric primaryId from the known v2 success route."""
    parsed = _https_url(url, _SUCCESS_HOST)
    if parsed is None or parsed.path != '/sell/v2/success.htm':
        return None
    ids = parse_qs(parsed.query, keep_blank_values=True).get('primaryId', [])
    if len(ids) != 1 or not _ITEM_ID.fullmatch(ids[0]):
        return None
    return ids[0]


def select_all_chord(platform: str | None = None) -> str:
    """Return the shortcut for the browser OS; default to sys.platform."""
    return 'Meta+A' if (platform or sys.platform) == 'darwin' else 'Control+A'


def _finite(value: object) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _point(value: object) -> Point | None:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        x, y = value
        if _finite(x) and _finite(y) and x >= 0 and y >= 0:
            return x, y
    return None


_DOM_HELPERS = """
const visible = el => el.getClientRects().length > 0 &&
  getComputedStyle(el).visibility === 'visible';
const enabled = el => !el.matches(':disabled') &&
  !el.closest('[aria-disabled="true"], [inert]');
const centerHit = el => {
  if (!el.isConnected || !visible(el) || !enabled(el)) return null;
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return null;
  const x = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  const hit = document.elementFromPoint(x, y);
  return hit && el.contains(hit) ? [x, y] : null;
};
"""


def _js(body: str) -> str:
    return f'(() => {{\n{_DOM_HELPERS}\n{body}\n}})()'


def _field_js(label: str, selector: str, action: str) -> str:
    return _js(f"""
const wrappers = document.querySelectorAll('.sell-component-info-wrapper-wrap');
const inputs = new Set();
for (const wrap of wrappers) {{
  const caption = wrap.querySelector('.sell-component-info-wrapper-label');
  const name = caption?.innerText?.trim().replace(/^\\*\\s*|\\s*\\*$/g, '');
  if (name !== {json.dumps(label)}) continue;
  for (const el of wrap.querySelectorAll({json.dumps(selector)})) {{
    if (visible(el) && enabled(el) && !el.readOnly) inputs.add(el);
  }}
}}
const input = inputs.size === 1 ? [...inputs][0] : null;
{action}
""")


_TITLE_INPUT = 'input:not([type="hidden"]), textarea'
TITLE_STATE_JS = _field_js(
    '宝贝标题',
    _TITLE_INPUT,
    """
return input ? {
  title: input.value,
  url: location.href,
  document_token: performance.timeOrigin,
} : null;
""",
)
_TITLE_POINT_JS = _field_js(
    '宝贝标题',
    _TITLE_INPUT,
    """
if (!input) return null;
input.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
return centerHit(input);
""",
)
_TITLE_SELECTED_JS = _field_js(
    '宝贝标题',
    _TITLE_INPUT,
    """
return input !== null && input === document.activeElement &&
  input.selectionStart === 0 && input.selectionEnd === input.value.length;
""",
)


def stage_title(
    title: str,
    *,
    js: _JS,
    click_at_xy: _Click,
    cdp: Callable[..., object],
    platform: str | None = None,
) -> bool:
    """Focus the title, confirm select-all, and insert text through CDP."""
    if not title.strip() or '\n' in title or '\r' in title:
        return False
    point = _point(js(_TITLE_POINT_JS))
    if point is None:
        return False
    click_at_xy(*point)
    key = {
        'key': 'a',
        'code': 'KeyA',
        'windowsVirtualKeyCode': 65,
        'modifiers': 4 if select_all_chord(platform) == 'Meta+A' else 2,
    }
    cdp(
        'Input.dispatchKeyEvent',
        type='rawKeyDown',
        commands=['SelectAll'],
        **key,
    )
    cdp('Input.dispatchKeyEvent', type='keyUp', **key)
    if js(_TITLE_SELECTED_JS) is not True:
        return False
    cdp('Input.insertText', text=title)
    return True


_MARK_BRAND_JS = _field_js(
    '品牌',
    '.next-select input:not([type="hidden"])',
    """
const marker = 'data-qianniu-brand';
document.querySelectorAll(`[${marker}]`).forEach(el => el.removeAttribute(marker));
if (!input) return false;
input.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
if (!centerHit(input)) return false;
input.setAttribute(marker, '');
return true;
""",
)


def _brand_option_js(brand: str) -> str:
    return _js(f"""
const input = document.querySelector('input[data-qianniu-brand]');
if (!input || input !== document.activeElement) return null;
const owner = input.closest('[aria-expanded]');
if (owner?.getAttribute('aria-expanded') === 'false') return null;
const ids = [input, owner].filter(Boolean).flatMap(el =>
  ['aria-controls', 'aria-owns'].flatMap(attr =>
    (el.getAttribute(attr) || '').trim().split(/\\s+/).filter(Boolean)));
const menus = ids.length
  ? [...new Set(ids.map(id => document.getElementById(id)))].filter(Boolean)
  : [...document.querySelectorAll('.options-content')];
const open = menus.filter(visible);
if (open.length !== 1) return null;
const options = [...open[0].querySelectorAll('li, [role="option"]')].filter(el =>
  visible(el) && enabled(el) && el.innerText.trim() === {json.dumps(brand)});
return options.length === 1 ? centerHit(options[0]) : null;
""")


def stage_brand(
    brand: str,
    *,
    js: _JS,
    fill_input: Callable[[str, str], object],
    click_at_xy: _Click,
    timeout: float = 3.0,
) -> bool:
    """Fill once and click an exact, unoccluded suggestion; never Enter."""
    if not brand.strip() or not brand.isprintable():
        return False
    if not _finite(timeout) or timeout < 0:
        return False
    if js(_MARK_BRAND_JS) is not True:
        return False
    fill_input('input[data-qianniu-brand]', brand)
    script = _brand_option_js(brand)
    deadline = monotonic() + timeout
    while True:
        point = _point(js(script))
        if point is not None:
            click_at_xy(*point)
            return True
        remaining = deadline - monotonic()
        if remaining <= 0:
            return False
        sleep(min(0.1, remaining))


_SUBMIT_BUTTON_JS = """
const buttons = [...document.querySelectorAll('button')].filter(el =>
  visible(el) && el.innerText.trim() === '提交宝贝信息');
if (buttons.length !== 1) return null;
const button = buttons[0];
"""
SUBMIT_HIT_JS = _js(
    _SUBMIT_BUTTON_JS
    + """
const point = centerHit(button);
return point && [...point, performance.timeOrigin];
"""
)
SUBMIT_GUARD_JS = _js(
    _SUBMIT_BUTTON_JS
    + """
button.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
document.querySelectorAll(
  'browser-skill-overlay, #browser-skill-overlay, .browser-skill-overlay'
).forEach(el => el.remove());
document.activeElement?.blur();
for (const el of document.querySelectorAll('.options-content')) {
  if (el.closest('[aria-expanded]')?.getAttribute('aria-expanded') === 'false') {
    el.style.display = 'none';
  }
}
return centerHit(button);
"""
)


def _matches(
    state: EditorState | None,
    item_id: str,
    title: str,
    fields: Mapping[str, str],
) -> bool:
    if state is None or state.item_id != item_id or state.title != title:
        return False
    observed = state.fields or {}
    return all(observed.get(name) == value for name, value in fields.items())


def guarded_edit(
    *,
    item_id: str,
    old_title: str,
    new_title: str,
    open_editor: Callable[[], None],
    read_editor: Callable[[], EditorState | None],
    stage: Callable[[], bool],
    js: _JS,
    click_at_xy: _Click,
    wait_for_result: Callable[[], str],
    expected_fields: Mapping[str, str] | None = None,
) -> GateResult:
    """Run one approved item through PRE, FILL and POST, without retries.

    open_editor must navigate afresh through the listing and wait for the
    editor both times. read_editor only reads the live page (including the
    actual item ID and performance.timeOrigin as document_token); missing
    signals stay unknown. stage only changes unsaved form state.
    wait_for_result waits for the
    submission outcome before returning the observed URL. Keep all callbacks
    in the same heredoc, and do not report success unless POST is VERIFIED.
    """
    fields = dict(expected_fields or {})
    if (
        not _ITEM_ID.fullmatch(item_id)
        or not old_title.strip()
        or not new_title.strip()
        or (old_title == new_title and not fields)
    ):
        return GateResult('PRE', 'SKIP', 'invalid-intent')

    phase: Phase = 'PRE'
    try:
        open_editor()
        original = read_editor()
        if (
            original is None
            or not _finite(original.document_token)
            or not _matches(original, item_id, old_title, {})
        ):
            return GateResult(phase, 'SKIP', 'original-mismatch')

        phase = 'FILL'
        if stage() is not True:
            return GateResult(phase, 'SKIP', 'staging-failed')
        point = _point(js(SUBMIT_GUARD_JS))
        if point is None:
            return GateResult(phase, 'SKIP', 'submit-not-hittable')
        current = read_editor()
        if (
            current is None
            or current.document_token != original.document_token
            or not _matches(current, item_id, new_title, fields)
            or type(current.errors) is not int
            or current.errors != 0
            or type(current.title_count) is not int
            or not 0 < current.title_count <= 60
        ):
            return GateResult(phase, 'SKIP', 'staged-value-or-validation')

        if js(SUBMIT_HIT_JS) != [*point, original.document_token]:
            return GateResult(phase, 'SKIP', 'submit-target-changed')

        phase = 'POST'
        click_at_xy(*point)
        if success_primary_id(wait_for_result()) != item_id:
            return GateResult(phase, 'SKIP', 'result-mismatch')
        open_editor()
        reopened = read_editor()
        if (
            reopened is None
            or not _finite(reopened.document_token)
            or reopened.document_token == original.document_token
            or not _matches(reopened, item_id, new_title, fields)
        ):
            return GateResult(phase, 'SKIP', 'readback-mismatch')
    except (OSError, RuntimeError):
        return GateResult(phase, 'SKIP', 'browser-failure')
    return GateResult('POST', 'VERIFIED')


def _valid_box(box: Box) -> bool:
    return all(map(_finite, box)) and box.width > 0 and box.height > 0


def iframe_click_point(
    frame_url: str,
    frame: Box,
    target: Box,
    *,
    viewport: tuple[float, float],
) -> Point | None:
    """Translate a target centre from the media frame into the main viewport.

    Use the actual frame URL and the untransformed iframe's *content* box
    (outer rect plus border/padding offset, with content width/height).
    Read the target rect in its own frame using getBoundingClientRect().
    Use fresh CSS pixels, then hit-test in both documents before clicking.
    """
    if (
        _https_url(frame_url, _MEDIA_HOST) is None
        or not _valid_box(frame)
        or not _valid_box(target)
        or _point(viewport) is None
    ):
        return None
    local_x = target.x + target.width / 2
    local_y = target.y + target.height / 2
    if not (0 <= local_x < frame.width and 0 <= local_y < frame.height):
        return None
    x, y = frame.x + local_x, frame.y + local_y
    if 0 <= x < viewport[0] and 0 <= y < viewport[1]:
        return x, y
    return None


def stage_media(
    *,
    locate_asset: Callable[[], Point | None],
    locate_confirm: Callable[[], Point | None],
    click_at_xy: _Click,
) -> bool:
    """Stage an asset inside guarded_edit; never reload a staged binding.

    Locators check identity and hit-testing, translate each point using
    iframe_click_point, and return None if the frame detached or moved.
    locate_confirm also verifies the expected asset is selected. After the
    popup confirms, FILL must read the resulting binding before submit.
    """
    asset = _point(locate_asset())
    if asset is None:
        return False
    click_at_xy(*asset)
    confirm = _point(locate_confirm())
    if confirm is None:
        return False
    click_at_xy(*confirm)
    return True


def sku_column_index(header: Box, inputs: Sequence[Box]) -> int | None:
    """Return the unique input within 50 CSS px of the header's centre X.

    Pass only visible, row-confirmed candidates from the current viewport.
    A virtual table can render cells outside the row's DOM subtree. Use X
    for the column only; it cannot identify the SKU/row or justify a write.
    """
    if not _valid_box(header):
        return None
    center = header.x + header.width / 2
    matches = [
        i
        for i, box in enumerate(inputs)
        if _valid_box(box) and abs(box.x + box.width / 2 - center) <= 50
    ]
    return matches[0] if len(matches) == 1 else None
