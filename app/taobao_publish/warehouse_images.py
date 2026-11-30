"""Fill the copy form's main images through the official material picker.

``fill_main_images`` is given a page that already sits on the verified
source item's same-store ``copyItem=true`` form. That form inherits the
source main images, so the first job is to check the visible slots
against the requested sequence; only empty slots are filled, and only
through the page's own picker (existing material first, then an upload
of the untouched original). Nothing here publishes, generates, crops or
re-encodes a picture, and nothing talks to the store except the page.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.main_3_4.image_decode import CorruptImageError, decode_image_bytes

FORM_ORIGIN = 'https://item.upload.taobao.com'
SELECTOR_IFRAME_HOST = 'market.m.taobao.com'
SELECTOR_IFRAME_PATH = '/app/crs-qn/sucai-selector-ng/index'
SELECTOR_IFRAME_ORIGIN = f'https://{SELECTOR_IFRAME_HOST}'
ALLOWED_DOWNLOAD_HOSTS = frozenset({'img.alicdn.com'})
ALLOWED_MIME = frozenset({'image/jpeg', 'image/png'})
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
MAX_DOWNLOAD_PIXELS = 40_000_000
MAX_DOWNLOAD_SIDE = 12_000
DOWNLOAD_TIMEOUT_S = 30
STEP_TIMEOUT_MS = 15_000
UPLOAD_TIMEOUT_MS = 90_000
POLL_S = 0.25
SEARCH_TIMEOUT_S = 5.0
SEARCH_SETTLE_S = 1.2

MAIN_GROUP = '#sell-field-mainImagesGroup'
POPUP = '.sell-component-image-v2-media-popup'
FRAME_SELECTOR = f'iframe[src*="{SELECTOR_IFRAME_PATH}"]'
EMPTY_SLOT_TEXT = '上传图片'
GRID = '#sucai_tu_selector_scrollMain'
CARDS = '#sucai_tu_selector_scrollMain [class*=pic_imgBox]'
SEARCH = 'input[placeholder="搜索图片名称"]'
UPLOAD_BUTTON = 'button:has-text("本地上传")'
FILE_INPUT = 'input[type="file"]'
CONFIRM = 'button:has-text("确定")'
UPLOAD_OK = '上传成功'
_RISK = re.compile(r'安全验证|滑动验证|验证码|captcha|访问过于频繁|请稍后再试')
_FAILED = re.compile(r'上传失败|上传出错|失败|违规|不支持|过大')
_CONFIRM_COUNT = re.compile(r'^确定\s*[（(]\s*(\d+)\s*[)）]\s*$')
_THUMB_SUFFIX = re.compile(
    r'\.(?:jpe?g|png|webp)_(?:\d+x\d+|[Qq]\d+)[^/]*$', re.IGNORECASE
)


class WarehouseImageError(Exception):
    """A readable stop; ``step`` names where the picker went wrong."""

    def __init__(self, message: str, *, step: str, page_said: str = '') -> None:
        super().__init__(message)
        self.step = step
        self.page_said = page_said

    def __str__(self) -> str:
        said = f' 页面提示：{self.page_said}' if self.page_said else ''
        return f'{self.args[0]}（步骤 {self.step}{said}）'


class WarehouseImageRiskError(WarehouseImageError):
    """The page answered with a risk-control challenge."""


class WarehouseImageUploadError(WarehouseImageError):
    """The picker refused or never finished the upload."""


class WarehouseImageDownloadError(WarehouseImageError):
    """The public original could not be fetched safely."""


def asset_key(url: str) -> tuple[str, str]:
    """Identity of an original: host + path without thumbnail directives."""
    text = (url or '').strip()
    if text.startswith('//'):
        text = f'https:{text}'
    parts = urlsplit(text)
    path = _THUMB_SUFFIX.sub(lambda m: m.group(0).split('_', 1)[0], parts.path)
    return parts.hostname or '', path


def mime_for_bytes(data: bytes) -> str:
    """True image MIME type for the untouched bytes."""
    return 'image/png' if data[:8] == b'\x89PNG\r\n\x1a\n' else 'image/jpeg'


def build_name(data: bytes) -> str:
    """Deterministic file name from the untouched bytes (content hash)."""
    ext = '.png' if mime_for_bytes(data) == 'image/png' else '.jpg'
    return f'vs-{hashlib.sha256(data).hexdigest()[:16]}{ext}'


def check_download_url(url: str) -> str:
    """Return the absolute https URL, or refuse anything but a bare original."""
    text = (url or '').strip()
    if text.startswith('//'):
        text = f'https:{text}'
    parts = urlsplit(text)
    if (
        parts.scheme != 'https'
        or parts.hostname not in ALLOWED_DOWNLOAD_HOSTS
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
    ):
        raise WarehouseImageDownloadError(
            f'原图地址不在允许直接下载的范围：{url!r}', step='download'
        )
    return urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))


def _mime(response: httpx.Response) -> str:
    return (
        (response.headers.get('content-type') or '')
        .split(';')[0]
        .strip()
        .lower()
    )


async def _fetch(client, target: str) -> httpx.Response:
    return await client.get(target)


def _pixel_variant(target: str, width: str = '', height: str = '') -> str:
    """The CDN's JPEG rendition of *target* at its own pixel size.

    The bare 图片空间 URL answers ``image/webp`` regardless of Accept
    (verified live), so the auto-format conversion is asked off by
    naming the size the source already has — no resampling happens
    when the requested size equals the stored one.
    """
    parts = urlsplit(target)
    if not width.isdigit() or not height.isdigit():
        return target
    return urlunsplit(
        (parts.scheme, parts.netloc, f'{parts.path}_{width}x{height}', '', '')
    )


async def download_original(
    url: str, *, width: str = '', height: str = ''
) -> bytes:
    """Fetch the original from the fixed CDN host, with every guard on.

    ``width``/``height`` are the pixel size the seller form records for
    this picture; when given, a non-JPEG/PNG answer is retried as that
    size's JPEG rendition before anything is refused.
    """
    target = check_download_url(url)
    try:
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=DOWNLOAD_TIMEOUT_S
        ) as client:
            response = await client.get(target)
            mime = _mime(response)
            if response.status_code == 200 and mime not in ALLOWED_MIME:
                variant = _pixel_variant(target, width, height)
                if variant != target:
                    retry = await client.get(variant)
                    if retry.status_code == 200 and _mime(retry) in ALLOWED_MIME:
                        response = retry
    except (httpx.HTTPError, OSError) as exc:
        raise WarehouseImageDownloadError(
            f'原图下载失败：{type(exc).__name__}', step='download'
        ) from exc
    if response.status_code != 200:
        raise WarehouseImageDownloadError(
            f'原图下载返回 HTTP {response.status_code}，不跟随重定向',
            step='download',
        )
    mime = _mime(response)
    data = response.content
    if mime not in ALLOWED_MIME:
        raise WarehouseImageDownloadError(
            f'原图与下载地址都只返回 {mime!r}，不是 JPG/PNG', step='download'
        )
    if not data or len(data) > MAX_DOWNLOAD_BYTES:
        raise WarehouseImageDownloadError(
            f'原图大小 {len(data)} 字节，超过 {MAX_DOWNLOAD_BYTES} 上限或为空',
            step='download',
        )
    try:
        image = await asyncio.to_thread(decode_image_bytes, data)
    except CorruptImageError as exc:
        raise WarehouseImageDownloadError(
            f'原图无法解码：{exc}', step='download'
        ) from exc
    if (
        image.width * image.height > MAX_DOWNLOAD_PIXELS
        or max(image.width, image.height) > MAX_DOWNLOAD_SIDE
    ):
        raise WarehouseImageDownloadError(
            f'原图尺寸 {image.width}x{image.height} 超过上限', step='download'
        )
    return data


async def _click(locator, *, timeout: int = STEP_TIMEOUT_MS) -> None:
    """Click the page's own control, falling back to its JS click.

    千牛 injects a ``J_MIDDLEWARE_FRAME_WIDGET`` overlay that swallows
    pointer events on parts of the picker (verified live), so a refused
    pointer click falls back to the element's own ``click()`` — the same
    handler a person's click reaches.
    """
    try:
        await locator.click(timeout=timeout)
        return
    except Exception:
        await locator.evaluate('e => e.click()')


async def _slots(page) -> list[str | None]:
    """Visible slots in DOM order: the picture each holds, or None.

    A filled slot is an ``img.image-item`` (what the page's own snapshot
    reads); an empty one is an element whose text is 上传图片.
    """
    return await page.locator(MAIN_GROUP).evaluate(
        """(root, emptyText) => {
          const order = [];
          const walk = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
          for (let e = walk.currentNode; e; e = walk.nextNode()) {
            if (e.matches('img.image-item')) {
              order.push(e.currentSrc || e.src);
            } else if (e.children.length === 0 &&
                       (e.textContent || '').trim() === emptyText) {
              order.push(null);
            }
          }
          return order;
        }""",
        EMPTY_SLOT_TEXT,
    )


def _filled(slots: list[str | None]) -> list[str]:
    return [got for got in slots if got]


def _same_sequence(slots: list[str | None], expected: list[str]) -> bool:
    got = _filled(slots)
    return len(got) == len(expected) and all(
        asset_key(a) == asset_key(b)
        for a, b in zip(got, expected, strict=False)
    )


def _plan_fill(
    slots: list[str | None], urls: list[str]
) -> list[tuple[int, list[str]]]:
    """Group the missing originals into runs of consecutive empty slots.

    Whatever already sits in a slot must be the requested picture for
    that position, and no picture may sit past the requested length; a
    mismatch is never overwritten.
    """
    for index, got in enumerate(slots):
        want = urls[index] if index < len(urls) else None
        if got is not None and (
            want is None or asset_key(got) != asset_key(want)
        ):
            raise WarehouseImageError(
                f'第 {index + 1} 个主图位已有的图与要求不一致，未改动，请人工核对',
                step='verify_slots',
            )
    runs: list[tuple[int, list[str]]] = []
    index = len(slots) - 1
    while index >= 0:
        if index < len(urls) and slots[index] is None:
            end = index
            while index >= 0 and index < len(urls) and slots[index] is None:
                index -= 1
            runs.append((index + 1, urls[index + 1 : end + 1]))
        else:
            index -= 1
    return runs


async def _frame(page, slot_index: int):
    empties = page.locator(MAIN_GROUP).get_by_text(EMPTY_SLOT_TEXT, exact=True)
    before = sum(1 for got in (await _slots(page))[:slot_index] if got is None)
    if await empties.count() <= before:
        raise WarehouseImageError(
            f'第 {slot_index + 1} 个主图位不是空的「{EMPTY_SLOT_TEXT}」位',
            step='open_picker',
        )
    await _click(empties.nth(before), timeout=STEP_TIMEOUT_MS)
    popup = page.locator(POPUP)
    await popup.wait_for(state='visible', timeout=STEP_TIMEOUT_MS)
    await page.wait_for_selector(
        f'{POPUP} {FRAME_SELECTOR}', state='attached', timeout=STEP_TIMEOUT_MS
    )
    frame = None
    deadline = asyncio.get_running_loop().time() + STEP_TIMEOUT_MS / 1000
    while asyncio.get_running_loop().time() < deadline:
        frame = page.frame(url=lambda u: SELECTOR_IFRAME_PATH in (u or ''))
        if frame is not None:
            break
        await asyncio.sleep(POLL_S)
    if frame is None:
        raise WarehouseImageError(
            '素材选择器 iframe 未出现', step='open_picker'
        )
    await frame.wait_for_load_state('domcontentloaded', timeout=STEP_TIMEOUT_MS)
    await frame.locator(GRID).first.wait_for(
        state='attached', timeout=STEP_TIMEOUT_MS
    )
    # Give the live picker a short window to paint initial cards after
    # domcontentloaded; an empty 图片空间 simply finishes after the window.
    settle_end = asyncio.get_running_loop().time() + SEARCH_SETTLE_S
    while asyncio.get_running_loop().time() < settle_end:
        if await frame.locator(CARDS).count():
            break
        await asyncio.sleep(POLL_S)
    return popup, frame


async def _cards(frame) -> list[dict[str, str]]:
    # An empty 图片空间 is a legal state: wait for the grid, not a card.
    await frame.locator(GRID).first.wait_for(
        state='attached', timeout=STEP_TIMEOUT_MS
    )
    return await frame.locator(CARDS).evaluate_all(
        """
        cards => cards.map(card => {
             const wrap = card.closest('[class*=pic_background]')
               || card.parentElement || card;
             const text = (wrap.innerText || '').trim()
               .split(String.fromCharCode(10))[0].trim();
             return {
               url: card.querySelector('img')?.currentSrc
                 || card.querySelector('img')?.src || '',
               name: text};
           })"""
    )


def _card_sig(cards: list[dict[str, str]]) -> list[tuple[str, str]]:
    return [(c['url'], c['name']) for c in cards[:20]]


def _match_index(
    cards: list[dict[str, str]], key: tuple[str, str], name: str | None
) -> int | None:
    for index, card in enumerate(cards):
        if asset_key(card['url']) == key or (
            name is not None and card['name'] == name
        ):
            return index
    return None


async def _search(
    frame,
    text: str,
    *,
    match_key: tuple[str, str] | None = None,
    match_name: str | None = None,
) -> int | None:
    """Filter the grid by display name (or clear with '') and wait for results."""
    search = frame.locator(SEARCH).first
    if not await search.count():
        if match_key is not None:
            return _match_index(await _cards(frame), match_key, match_name)
        return None
    current_val = (await search.input_value()).strip()
    if text == '' and current_val == '':
        return None
    before = _card_sig(await _cards(frame))
    await search.fill(text)
    await search.press('Enter')
    loop = asyncio.get_running_loop()
    start = loop.time()
    deadline = start + SEARCH_TIMEOUT_S
    changed = False
    last_sig = before
    last_change = start
    while loop.time() < deadline:
        cards = await _cards(frame)
        if match_key is not None:
            hit = _match_index(cards, match_key, match_name)
            if hit is not None:
                return hit
        sig = _card_sig(cards)
        now = loop.time()
        if sig != before:
            changed = True
        if sig != last_sig:
            last_sig = sig
            last_change = now
        if changed and (now - last_change) >= POLL_S * 2:
            break
        if not changed and (now - start) >= SEARCH_SETTLE_S:
            break
        await asyncio.sleep(POLL_S)
    if match_key is not None:
        return _match_index(await _cards(frame), match_key, match_name)
    return None


async def _grid_top(frame) -> float:
    return await frame.locator(GRID).first.evaluate('e => e.scrollTop')


async def _scroll_grid(frame) -> bool:
    """Scroll the virtualised material grid; False when it cannot move."""
    before = await _grid_top(frame)
    await frame.locator(GRID).first.evaluate(
        'e => { e.scrollTop = e.scrollTop + 900; }'
    )
    await asyncio.sleep(POLL_S)
    return await _grid_top(frame) != before


async def _find(frame, key: tuple[str, str], name: str | None) -> int | None:
    """Index of the card holding ``key``, else the card named ``name``.

    When ``name`` is given (content-hash name), query the picker's search
    box directly and wait for the async response to settle instead of
    scrolling the unfiltered grid first. Otherwise scan the unfiltered
    virtualised grid from top to bottom by original URL key.
    """
    if name is not None:
        hit = _match_index(await _cards(frame), key, name)
        if hit is not None:
            return hit
        return await _search(frame, name, match_key=key, match_name=name)
    await _search(frame, '')
    await frame.locator(GRID).first.evaluate('e => { e.scrollTop = 0; }')
    for _ in range(40):
        cards = await _cards(frame)
        hit = _match_index(cards, key, None)
        if hit is not None:
            return hit
        if not await _scroll_grid(frame):
            break
    return None


DROP_JS = """(files) => {
  // files: [{name, mime, b64}] — the picker's real drop path reads
  // dataTransfer.items[i].webkitGetAsEntry() and needs a chosen folder.
  const panel = document.getElementById('sucai-tu-upload-pannel');
  if (!panel) return 'no-panel';
  const key = Object.keys(panel).find(k => k.startsWith('__reactProps'));
  const handler = key && panel[key].onDrop;
  if (!handler) return 'no-handler';
  const items = files.map(f => {
    const bin = atob(f.b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const file = new File([arr], f.name, {type: f.mime, lastModified: Date.now()});
    const entry = {isFile: true, isDirectory: false, name: f.name,
                   fullPath: '/' + f.name, file: ok => ok(file)};
    return {kind: 'file', type: f.mime,
            webkitGetAsEntry: () => entry, getAsFile: () => file};
  });
  handler({preventDefault() {}, stopPropagation() {},
           dataTransfer: {items, files: items.map(i => i.getAsFile()),
                          types: ['Files']}});
  return 'ok';
}"""


async def _upload(frame, files: list[dict[str, Any]]) -> str:
    """Upload through the picker's real drop handler (verified live).

    The live 千牛 picker has NO file input in the DOM: the upload dialog
    consumes ``dataTransfer.items[].webkitGetAsEntry()`` from its React
    ``onDrop`` and requires a concrete destination folder (``re.value``).
    A synthetic input never reaches it, so we drive that exact handler
    with real File objects built from the downloaded original bytes.
    """
    import base64  # noqa: PLC0415

    button = frame.locator(UPLOAD_BUTTON).first
    await button.wait_for(state='visible', timeout=STEP_TIMEOUT_MS)
    await _click(button)
    dialog = frame.locator('.next-dialog:visible')
    await dialog.first.wait_for(state='visible', timeout=STEP_TIMEOUT_MS)
    # A concrete folder is required: the handler drops files silently when
    # the destination select still reads 全部图片 (value '').
    folder = dialog.locator('#dir')
    label = (await folder.get_attribute('aria-valuetext') or '').strip()
    bad = {'全部图片', '批量导入', '智能创作'}
    if not label or label in bad:
        await _click(folder)
        menu = frame.locator('.next-overlay-wrapper.opened [role=option]')
        await menu.first.wait_for(state='visible', timeout=STEP_TIMEOUT_MS)
        options = [o.strip() for o in await menu.all_inner_texts() if o.strip()]
        # 批量导入 / 智能创作 are official virtual folders (verified live:
        # official=true in React dataSource; drops never land in the grid).
        non_official: list[str] = []
        try:
            non_official = await dialog.first.evaluate(
                """d => {
                  let cur = d.querySelector('#dir');
                  for (let i = 0; i < 6 && cur; i++, cur = cur.parentElement) {
                    const fk = Object.keys(cur).find(k => k.startsWith('__reactFiber'));
                    if (!fk) continue;
                    let f = cur[fk];
                    for (let j = 0; j < 10 && f; j++, f = f.return) {
                      const ds = f.memoizedProps && f.memoizedProps.dataSource;
                      if (Array.isArray(ds) && ds.length) {
                        return ds
                          .filter(x => x && !x.official && String(x.value || '') !== '0' && x.label)
                          .map(x => String(x.label).trim());
                      }
                    }
                  }
                  return [];
                }"""
            )
        except Exception:
            non_official = []
        preferred = [o for o in options if o in non_official and o not in bad]
        fallback = [o for o in options if o not in bad]
        target = (preferred or fallback or [None])[0]
        if target is None:
            raise WarehouseImageUploadError(
                '素材上传对话框没有可选的目标文件夹', step='upload'
            )
        exact = menu.filter(
            has_text=re.compile(rf'^\s*{re.escape(target)}\s*$')
        ).first
        await _click(exact if await exact.count() else menu.filter(has_text=target).first)
        label = target
    payload = [
        {
            'name': f['name'],
            'mime': f.get('mimeType') or 'image/jpeg',
            'b64': base64.b64encode(f['buffer']).decode(),
        }
        for f in files
    ]
    outcome = await frame.evaluate(DROP_JS, payload)
    if outcome != 'ok':
        raise WarehouseImageUploadError(
            f'素材上传入口不可用（{outcome}）', step='upload'
        )
    said = ''
    deadline = asyncio.get_running_loop().time() + UPLOAD_TIMEOUT_MS / 1000
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(POLL_S)
        said = (await frame.locator('body').inner_text()).strip()
        lines = [
            line
            for line in said.splitlines()
            if line.strip() and UPLOAD_OK not in line
        ]
        for line in lines:
            if _RISK.search(line):
                raise WarehouseImageRiskError(
                    '素材上传触发风控验证，已停止，请人工处理',
                    step='upload',
                    page_said=line[:200],
                )
        for line in lines:
            if _FAILED.search(line):
                raise WarehouseImageUploadError(
                    '素材上传被拒绝', step='upload', page_said=line[:200]
                )
        if UPLOAD_OK in said and '上传中' not in said:
            done = dialog.locator('button', has_text='完成')
            if await done.count():
                await _click(done.first)
            # The new material lands in the chosen folder; the picker's grid
            # (and its search) is folder-scoped, so follow it there.
            if label:
                node = frame.locator(f'span[title="{label}"]').first
                if await node.count():
                    await _click(node)
                    await asyncio.sleep(POLL_S * 2)
            return said[:200]
    dialog_text = ''
    if await dialog.count():
        try:
            dialog_text = (await dialog.first.inner_text()).strip()
        except Exception:
            dialog_text = ''
    raise WarehouseImageUploadError(
        '素材上传在限定时间内没有完成',
        step='upload',
        page_said=(dialog_text or said)[:200],
    )


async def _pick(
    page, frame, popup, urls: list[str], sizes: list[tuple[str, str]] | None = None
) -> list[tuple[str, str]]:
    """Select the materials for ``urls`` and confirm; return what was picked.

    Returns one ``(requested url, material url)`` pair per position: a
    material reused by content hash carries the shop's own URL, so the
    final slot check accepts that URL for this position only.
    """
    # Everything 图片空间 already holds is reused; the rest is fetched
    # and uploaded in one batch so nothing is uploaded twice.
    pending: list[tuple[str, str, bytes]] = []
    for index, url in enumerate(urls):
        if await _find(frame, asset_key(url), None) is None:
            width, height = sizes[index] if sizes and index < len(sizes) else ('', '')
            data = await download_original(url, width=width, height=height)
            pending.append((url, build_name(data), data))
    if pending:
        still_missing = [
            (url, name, data)
            for url, name, data in pending
            if await _find(frame, asset_key(url), name) is None
        ]
        if still_missing:
            await _upload(
                frame,
                [
                    {
                        'name': name,
                        'mimeType': mime_for_bytes(data),
                        'buffer': data,
                    }
                    for _, name, data in still_missing
                ],
            )
    picked: list[tuple[str, str]] = []
    for url in urls:
        name = next((n for u, n, _ in pending if u == url), None)
        index = await _find(frame, asset_key(url), name)
        if index is None:
            raise WarehouseImageError(
                f'素材列表里找不到 {name or url}', step='match'
            )
        card = frame.locator(CARDS).nth(index)
        picked.append((url, (await _cards(frame))[index]['url']))
        await card.scroll_into_view_if_needed(timeout=STEP_TIMEOUT_MS)
        await _click(card, timeout=STEP_TIMEOUT_MS)
    try:
        label = (await frame.locator(CONFIRM).last.inner_text()).strip()
    except Exception:
        # The live picker closes itself once the last slot of a run is
        # chosen; the visible-slot check after the run is the real gate.
        label = ''
    if label:
        count = _CONFIRM_COUNT.match(label)
        if not count or int(count.group(1)) != len(urls):
            raise WarehouseImageError(
                f'选择器的确定按钮显示 {label!r}，不是 确定（{len(urls)}）',
                step='select',
                page_said=label,
            )
        await _click(frame.locator(CONFIRM).last, timeout=STEP_TIMEOUT_MS)
        await popup.wait_for(state='hidden', timeout=STEP_TIMEOUT_MS)
    return picked


async def fill_main_images(
    page, urls: list[str], sizes: list[tuple[str, str]] | None = None
) -> None:
    """Make the copy form's visible main-image slots hold ``urls`` in order.

    Existing slots are only accepted when they already match; empty
    slots are filled through the official picker. Raises
    :class:`WarehouseImageError` (never publishes) on any mismatch.
    """
    if not urls or len(urls) > 5:
        raise WarehouseImageError(
            f'主图数量 {len(urls)} 不在 1~5 之间', step='input'
        )
    slots = await _slots(page)
    if _same_sequence(slots, urls):
        return
    runs = _plan_fill(slots, urls)
    accepted: dict[int, set[tuple[str, str]]] = {}
    for slot_index, missing in reversed(runs):
        popup, frame = await _frame(page, slot_index)
        try:
            picked = await _pick(
                page,
                frame,
                popup,
                missing,
                (sizes or [])[
                    slot_index : slot_index + len(missing)
                ] or None,
            )
        finally:
            if await popup.count():
                await page.keyboard.press('Escape')
        for offset, (want, material) in enumerate(picked):
            accepted[slot_index + offset] = {
                asset_key(want),
                asset_key(material),
            }
    final = await _slots(page)
    if any(got is not None for got in final[len(urls) :]) or any(
        got is None
        or asset_key(got) not in accepted.get(i, {asset_key(urls[i])})
        for i, got in enumerate(final[: len(urls)])
    ):
        got = _filled(final)
        raise WarehouseImageError(
            f'主图区最终可见 {len(got)} 张，与要求的 {len(urls)} 张不一致或顺序不同，'
            '未提交，请人工核对',
            step='verify_slots',
        )
