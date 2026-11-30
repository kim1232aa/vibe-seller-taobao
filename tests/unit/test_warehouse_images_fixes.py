"""Regression tests for live material-picker timing, MIME type, and official folders."""

from urllib.parse import parse_qs, quote, urlsplit

import pytest

from app.taobao_publish import warehouse_images as wi
from tests.unit.test_warehouse_images import (  # noqa: PLC2701
    CDN,
    FORM,
    FORM_HTML,
    PICKER,
    PICKER_HTML,
    THUMB,
    UPLOAD_URL,
    URLS,
    Shop,
    _digest_name,
    _png,
    browser,  # noqa: F401
    cdn,  # noqa: F401
)

pytestmark = pytest.mark.unit


async def _open_custom(browser, shop: Shop, seed: list[str | None], picker_html: str):
    context = await browser.new_context(service_workers='block')

    async def serve(route):
        url = route.request.url
        if url.startswith(FORM):
            body = (
                FORM_HTML.replace('__THUMB__', THUMB)
                .replace('__PICKER__', PICKER)
                .replace('__PICKER_ORIGIN__', wi.SELECTOR_IFRAME_ORIGIN)
            )
        elif url.startswith(UPLOAD_URL):
            q = parse_qs(urlsplit(url).query)
            names = q['names'][0].split('|')
            shop.uploads.append(names)
            shop.upload_meta = {
                'mimes': q.get('mimes', [''])[0].split('|'),
                'folder': q.get('folder', [''])[0],
            }
            await route.fulfill(json=shop.reply(names))
            return
        elif url.startswith(PICKER):
            body = (
                picker_html.replace('__THUMB__', THUMB)
                .replace('__FORM_ORIGIN__', wi.FORM_ORIGIN)
                .replace('__UPLOAD__', UPLOAD_URL)
            )
        else:
            await route.abort()
            return
        await route.fulfill(
            status=200, content_type='text/html; charset=UTF-8', body=body
        )

    await context.route('**/*', serve)
    page = await context.new_page()
    materials = [{'url': u, 'name': n} for u, n in shop.materials]
    await page.goto(
        f'{FORM}?itemId=100000000001&copyItem=true'
        f'&seed={quote(str(seed).replace("None", "null").replace(chr(39), chr(34)))}'
        f'&materials={quote(str(materials).replace(chr(39), chr(34)))}'
    )
    return context, page


async def test_delayed_search_results_are_awaited_without_spurious_reupload(
    browser, cdn
):
    """Live Taobao search takes ~0.6-1.0s; waiting only 0.5s caused duplicate uploads."""
    blob = _png(99)
    cdn['files'][URLS[0]] = blob
    other = CDN + 'already-uploaded-remote!!0-0-0.jpg'
    shop = Shop(materials=[(other, _digest_name(blob))])
    shop.reply = lambda names: {'status': '1 个文件上传成功', 'materials': []}

    # Simulate live behavior: initial grid omits folder-nested items, and
    # searching by name returns the match after 800ms (slower than 2 * POLL_S).
    delayed_picker = PICKER_HTML.replace(
        "all.filter(m => !query || m.name.includes(query)).forEach(m => main.appendChild(card(m)));",
        "if (query) { all.filter(m => m.name.includes(query)).forEach(m => main.appendChild(card(m))); }",
    ).replace(
        "  query = e.target.value.trim();\n  render();",
        "  const next = e.target.value.trim();\n  setTimeout(() => { query = next; render(); }, 800);",
    )

    context, page = await _open_custom(
        browser, shop, [None, *URLS[1:]], delayed_picker
    )
    async with context:
        await wi.fill_main_images(page, URLS)
        assert await page.evaluate('window.slots[0]') == other
    assert shop.uploads == [], 'existing material must be found after search settles, not re-uploaded'


async def test_upload_skips_official_virtual_folders_and_sends_real_image_mime(
    browser, cdn
):
    """Live picker lists 智能创作 (official) before user folders and expects real image MIME."""
    blob = _png(55)
    cdn['files'][URLS[0]] = blob
    name = _digest_name(blob)
    shop = Shop()
    shop.upload_meta = {}
    shop.reply = lambda names: {
        'status': '1 个文件上传成功',
        'materials': [{'url': URLS[0], 'name': n} for n in names],
    }

    strict_picker = PICKER_HTML.replace(
        '  <div role="option">全部图片</div>\n  <div role="option">测试文件夹</div>',
        '  <div role="option">全部图片</div>\n  <div role="option">批量导入</div>\n  <div role="option">智能创作</div>\n  <div role="option">店铺实拍目录</div>',
    ).replace(
        "    folderValue = label === '全部图片' ? '' : 'folder-1';",
        "    folderValue = (label === '全部图片' || label === '批量导入' || label === '智能创作') ? '' : label;",
    ).replace(
        "  const res = await fetch('__UPLOAD__&names=' +\n    encodeURIComponent(files.map(f => f.name).join('|')));",
        "  if (files.some(f => !f.type.startsWith('image/'))) return;\n"
        "  const res = await fetch('__UPLOAD__&names=' +\n"
        "    encodeURIComponent(files.map(f => f.name).join('|')) +\n"
        "    '&mimes=' + encodeURIComponent(files.map(f => f.type).join('|')) +\n"
        "    '&folder=' + encodeURIComponent(folderValue));",
    )

    context, page = await _open_custom(
        browser, shop, [None, *URLS[1:]], strict_picker
    )
    async with context:
        # Keep upload timeout short so a broken silent drop fails fast in tests.
        orig_timeout = wi.UPLOAD_TIMEOUT_MS
        wi.UPLOAD_TIMEOUT_MS = 3000
        try:
            await wi.fill_main_images(page, URLS)
        finally:
            wi.UPLOAD_TIMEOUT_MS = orig_timeout
        assert await page.evaluate('window.slots[0]') == URLS[0]
    assert shop.uploads == [[name]]
    assert shop.upload_meta['folder'] == '店铺实拍目录'
    assert shop.upload_meta['mimes'] == ['image/png']
