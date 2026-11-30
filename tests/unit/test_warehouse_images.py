"""Offline copy page + material picker for the warehouse image module.

Nothing here reaches a store: a headless Chromium loads a stand-in copy
form and a stand-in selector iframe through ``context.route``, and the
CDN download is answered by an ``httpx.MockTransport``. Every image
path is a synthetic sample; no real resource ID appears in this file.
"""

import hashlib
import io
import json
from urllib.parse import parse_qs, quote, urlsplit

import httpx
from PIL import Image
from playwright.async_api import async_playwright
import pytest

from app.taobao_publish import warehouse_images as wi

pytestmark = pytest.mark.unit

FORM = 'https://item.upload.taobao.com/sell/v2/publish.htm'
PICKER = wi.SELECTOR_IFRAME_ORIGIN + wi.SELECTOR_IFRAME_PATH
CDN = 'https://img.alicdn.com/imgextra/i0/0/'
THUMB = '_320x320.jpg?get=1'
URLS = [f'{CDN}sample-{n}!!0-0-0.jpg' for n in range(1, 6)]
NAMES = ['甲', '乙', '丙', '丁', '戊']


def _png(red: int = 10) -> bytes:
    out = io.BytesIO()
    Image.new('RGB', (800, 800), (red, 20, 30)).save(out, format='PNG')
    return out.getvalue()


def _digest_name(data: bytes) -> str:
    return 'vs-' + hashlib.sha256(data).hexdigest()[:16] + '.png'


def _asset(url: str) -> str:
    """Original asset identity: host + path without the thumbnail suffix."""
    u = urlsplit(url)
    return u.path[: -len('.jpg')] if u.path.endswith('!!0-0-0.jpg') else u.path


# --- stand-in pages -----------------------------------------------------

FORM_HTML = """<!doctype html><meta charset=utf-8><body>
<div id="sell-field-mainImagesGroup"></div>
<div id="popup-root"></div>
<button id="submit">提交宝贝信息</button>
<script>
document.getElementById('submit').onclick = () => { window.__submits = (window.__submits || 0) + 1; };
const group = document.getElementById('sell-field-mainImagesGroup');
const root = document.getElementById('popup-root');
window.slots = [];       // absolute original url, or null for an empty slot
window.pickLog = [];     // every confirm the picker sent up, in order
window.emptyClicks = 0;
window.dropNext = false; // test switch: swallow the next confirm
window.shuffleNext = false; // test switch: land the next confirm reversed
window.picking = undefined;

function render() {
  group.innerHTML = '';
  window.slots.forEach((url, i) => {
    if (url) {
      const box = document.createElement('div');
      box.className = 'image-item-box';
      const img = document.createElement('img');
      img.className = 'image-item';
      img.src = url + '__THUMB__';
      box.appendChild(img);
      group.appendChild(box);
    } else {
      const empty = document.createElement('div');
      empty.className = 'image-empty';
      empty.textContent = '上传图片';
      empty.onclick = () => { window.emptyClicks++; openPicker(i); };
      group.appendChild(empty);
    }
  });
  window.Json = {models: {formValues: {mainImagesGroup: {images:
    window.slots.filter(Boolean).map(u => ({url: u}))}}}};
}

function openPicker(index) {
  if (root.firstChild) return;
  const popup = document.createElement('div');
  popup.className = 'sell-component-image-v2-media-popup';
  const frame = document.createElement('iframe');
  frame.src = '__PICKER__?type=pic';
  popup.appendChild(frame);
  root.appendChild(popup);
  window.picking = index;
}

window.addEventListener('message', e => {
  if (e.origin !== '__PICKER_ORIGIN__') return;
  const msg = e.data;
  if (!msg) return;
  if (msg.kind === 'sucai-need-seed') {
    e.source.postMessage({kind: 'seed', materials: JSON.parse(
      new URL(location.href).searchParams.get('materials'))}, '__PICKER_ORIGIN__');
    return;
  }
  if (msg.kind !== 'sucai-confirm') return;
  window.pickLog.push(msg.urls);
  if (window.dropNext) { window.dropNext = false; root.innerHTML = ''; return; }
  const i = window.picking;
  if (typeof i !== 'number') return;
  const urls = window.shuffleNext ? msg.urls.slice().reverse() : msg.urls;
  window.shuffleNext = false;
  urls.forEach((u, k) => { window.slots[i + k] = u; });
  root.innerHTML = '';
  window.picking = undefined;
  render();
});

// The copy form inherits the source images; null = an empty 上传图片 slot.
window.slots = JSON.parse(new URL(location.href).searchParams.get('seed'));
render();
</script></body>"""

PICKER_HTML = """<!doctype html><meta charset=utf-8><body>
<input id="search" placeholder="搜索图片名称">
<div id="folder">全部图片</div>
<div id="sucai_tu_selector_scrollMain"></div>
<button id="upload">本地上传</button>
<button id="confirm">确定</button>
<div id="upload-dialog" class="next-dialog" hidden>
  <span class="next-select"><em title="全部图片">全部图片</em>
    <input id="dir" role="combobox" aria-valuetext="全部图片" readonly></span>
  <div id="sucai-tu-upload-pannel">
    <button id="sucai-tu-upload" type="button">点击/拖拽，批量导入文件</button>
    <div id="upload-status"></div>
    <button id="finish" type="button">完成</button>
  </div>
</div>
<div id="folder-menu" class="next-overlay-wrapper opened" hidden>
  <div role="option">全部图片</div>
  <div role="option">测试文件夹</div>
</div>
<script>
let all = [];          // {url, name} the shop already owns
let query = '';
const chosen = new Set();
let folderValue = '';  // '' = 全部图片; the live handler drops files silently

function card(m) {
  const box = document.createElement('div');
  box.className = 'sucai_pic_imgBox';
  box.dataset.url = m.url;
  const img = document.createElement('img');
  img.src = m.url + '__THUMB__';
  const bg = document.createElement('div');
  bg.className = 'sucai_pic_background';
  bg.textContent = m.name;
  const cb = document.createElement('input');
  cb.type = 'checkbox';
  cb.checked = chosen.has(m.url);
  cb.onclick = e => e.stopPropagation();
  cb.onchange = () => { cb.checked ? chosen.add(m.url) : chosen.delete(m.url);
                        document.getElementById('confirm').textContent =
                          '确定（' + chosen.size + '）'; };
  box.appendChild(img); box.appendChild(bg); box.appendChild(cb);
  box.onclick = () => { cb.checked = !cb.checked; cb.onchange(); };
  return box;
}

function render() {
  const main = document.getElementById('sucai_tu_selector_scrollMain');
  main.innerHTML = '';
  all.filter(m => !query || m.name.includes(query)).forEach(m => main.appendChild(card(m)));
}

document.getElementById('search').addEventListener('keydown', e => {
  if (e.key !== 'Enter') return;
  query = e.target.value.trim();
  render();
});
document.getElementById('upload').onclick = () => {
  document.getElementById('upload-dialog').hidden = false;
};
document.getElementById('dir').onclick = () => {
  document.getElementById('folder-menu').hidden = false;
};
document.querySelectorAll('#folder-menu [role=option]').forEach(opt => {
  opt.onclick = () => {
    const label = opt.textContent.trim();
    folderValue = label === '全部图片' ? '' : 'folder-1';
    const dir = document.getElementById('dir');
    dir.setAttribute('aria-valuetext', label);
    document.querySelector('#upload-dialog em').title = label;
    document.querySelector('#upload-dialog em').textContent = label;
    document.getElementById('folder-menu').hidden = true;
  };
});
// The live picker has NO file input: its React onDrop reads
// dataTransfer.items[].webkitGetAsEntry() and needs a concrete folder.
const panel = document.getElementById('sucai-tu-upload-pannel');
panel.__reactProps$standin = {onDrop: async e => {
  e.preventDefault();
  if (!folderValue) return;  // silent drop, exactly like the live bug
  const entries = [];
  for (const item of e.dataTransfer.items) {
    const entry = item.webkitGetAsEntry();
    if (entry && entry.isFile) entries.push(entry);
  }
  const files = await Promise.all(entries.map(en =>
    new Promise(ok => en.file(ok))));
  window.uploads = (window.uploads || []).concat(files.map(f => f.name));
  const res = await fetch('__UPLOAD__&names=' +
    encodeURIComponent(files.map(f => f.name).join('|')));
  const reply = await res.json();
  if (reply.materials) reply.materials.forEach(m => {
    if (!all.some(a => a.url === m.url)) all.push(m); });
  render();
  document.getElementById('upload-status').textContent = reply.status;
}};
document.getElementById('finish').onclick = () => {
  document.getElementById('upload-dialog').hidden = true;
};
document.getElementById('confirm').onclick = () => {
  parent.postMessage({kind: 'sucai-confirm',
    urls: all.filter(m => chosen.has(m.url)).map(m => m.url)}, '__FORM_ORIGIN__');
};
window.__seed = materials => { all = materials.slice(); render(); };
window.addEventListener('message', e => {
  if (e.origin !== '__FORM_ORIGIN__' || !e.data || e.data.kind !== 'seed') return;
  window.__seed(e.data.materials);
});
parent.postMessage({kind: 'sucai-need-seed'}, '__FORM_ORIGIN__');
</script></body>"""


class Shop:
    """What the stand-in shop owns before the run, and how uploads end.

    ``materials`` are ``(original url, display name)`` pairs already in
    图片空间. ``upload_reply`` is a function the test sets to answer an
    upload by file name list; by default every file becomes a material
    named after the file.
    """

    def __init__(self, materials=()):
        self.materials = list(materials)
        self.uploads: list[list[str]] = []

    def reply(self, names: list[str]) -> dict:
        raise AssertionError('the test must script the upload reply')


UPLOAD_URL = PICKER + '?upload=1'


async def _open(browser, shop: Shop, seed: list[str | None]):
    context = await browser.new_context(service_workers='block')

    async def serve(route):
        url = route.request.url
        if url.startswith(FORM):
            body = (
                FORM_HTML
                .replace('__THUMB__', THUMB)
                .replace('__PICKER__', PICKER)
                .replace('__PICKER_ORIGIN__', wi.SELECTOR_IFRAME_ORIGIN)
            )
        elif url.startswith(UPLOAD_URL):
            names = parse_qs(urlsplit(url).query)['names'][0].split('|')
            shop.uploads.append(names)
            await route.fulfill(json=shop.reply(names))
            return
        elif url.startswith(PICKER):
            body = (
                PICKER_HTML
                .replace('__THUMB__', THUMB)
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
        f'&seed={quote(json.dumps(seed))}'
        f'&materials={quote(json.dumps(materials))}'
    )
    return context, page


@pytest.fixture
def cdn(monkeypatch):
    """An in-process stand-in for ``img.alicdn.com``; records every hit."""
    state = {'files': {}, 'hits': [], 'request_headers': None}

    def handler(request: httpx.Request) -> httpx.Response:
        state['hits'].append(str(request.url))
        state['request_headers'] = request.headers
        data = state['files'].get(str(request.url))
        if data is None:
            return httpx.Response(404)
        return httpx.Response(
            200, content=data, headers={'content-type': 'image/png'}
        )

    real = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, 'AsyncClient', client)
    return state


@pytest.fixture
async def browser():
    pw = await async_playwright().start()
    try:
        b = await pw.chromium.launch(headless=True)
    except BaseException:
        await pw.stop()
        raise
    try:
        yield b
    finally:
        await b.close()
        await pw.stop()


# --- pure helpers ------------------------------------------------------


def test_digest_name_is_content_addressed_and_extension_aware():
    a, b = _png(10), _png(20)
    assert wi.build_name(a) == wi.build_name(a)
    assert wi.build_name(a) != wi.build_name(b)
    assert wi.build_name(a) == _digest_name(a)
    jpg = io.BytesIO()
    Image.new('RGB', (4, 4)).save(jpg, format='JPEG')
    assert wi.build_name(jpg.getvalue()).endswith('.jpg')
    assert wi.build_name(a).endswith('.png')


def test_asset_key_ignores_thumbnail_suffix_and_protocol_only():
    key = wi.asset_key
    assert key(URLS[0]) == key(URLS[0] + THUMB)
    assert key(URLS[0]) == key(URLS[0].replace('https://', '//'))
    assert key(URLS[0]) == key(URLS[0] + '_400x400q90.jpg?x-oss-process=image')
    assert key(URLS[0]) != key(URLS[1])
    assert key('https://img.alicdn.com/a/b.jpg') != key(
        'https://other.example/a/b.jpg'
    )


@pytest.mark.parametrize(
    'bad',
    [
        'http://img.alicdn.com/a.jpg',
        'https://img.alicdn.com.evil.example/a.jpg',
        'https://user:pw@img.alicdn.com/a.jpg',
        'ftp://img.alicdn.com/a.jpg',
        'imgextra/i0/0/a.jpg',
        '',
    ],
)
def test_download_refuses_anything_but_a_bare_https_alicdn_original(bad):
    with pytest.raises(wi.WarehouseImageError):
        wi.check_download_url(bad)
    assert (
        wi.check_download_url('//img.alicdn.com/a.jpg')
        == 'https://img.alicdn.com/a.jpg'
    )


# --- fill_main_images ---------------------------------------------------


async def test_inherited_images_in_order_are_left_alone(browser, cdn):
    shop = Shop()
    context, page = await _open(browser, shop, URLS)
    async with context:
        await wi.fill_main_images(page, URLS)
        assert await page.evaluate('window.emptyClicks') == 0
        assert await page.evaluate('window.pickLog') == []
    assert shop.uploads == [] and cdn['hits'] == []


async def test_same_images_in_another_order_is_refused(browser, cdn):
    shop = Shop()
    context, page = await _open(browser, shop, [URLS[1], URLS[0], *URLS[2:]])
    async with context:
        with pytest.raises(wi.WarehouseImageError) as info:
            await wi.fill_main_images(page, URLS)
        assert info.value.step == 'verify_slots'
        assert await page.evaluate('window.emptyClicks') == 0
    assert shop.uploads == [] and cdn['hits'] == []


async def test_existing_materials_are_picked_by_original_url(browser, cdn):
    shop = Shop(materials=[(URLS[i], NAMES[i]) for i in range(5)])
    context, page = await _open(browser, shop, [None] * 5)
    async with context:
        await wi.fill_main_images(page, URLS)
        assert await page.evaluate('window.slots') == URLS
        assert (
            await page.evaluate(
                'window.Json.models.formValues.mainImagesGroup.images.map(i => i.url)'
            )
            == URLS
        )
    assert shop.uploads == [] and cdn['hits'] == []


async def test_missing_images_are_downloaded_uploaded_under_their_digest(
    browser, cdn
):
    blobs = [_png(10 * (i + 1)) for i in range(5)]
    for url, blob in zip(URLS, blobs):
        cdn['files'][url] = blob
    by_name = {_digest_name(b): u for b, u in zip(blobs, URLS)}
    shop = Shop()
    shop.reply = lambda names: {
        'status': f'{len(names)} 个文件上传成功',
        'materials': [{'url': by_name[n], 'name': n} for n in names],
    }
    context, page = await _open(browser, shop, [None] * 5)
    async with context:
        await wi.fill_main_images(page, URLS)
        assert await page.evaluate('window.slots') == URLS
    assert shop.uploads == [[_digest_name(b) for b in blobs]]
    assert cdn['hits'] == URLS
    assert 'cookie' not in cdn['request_headers']


async def test_a_material_already_named_by_digest_is_reused_not_reuploaded(
    browser, cdn
):
    blob = _png(77)
    cdn['files'][URLS[0]] = blob
    other = CDN + 'already-here!!0-0-0.jpg'
    shop = Shop(materials=[(other, _digest_name(blob))])
    shop.reply = lambda names: {'status': '1 个文件上传成功', 'materials': []}
    context, page = await _open(browser, shop, [None, *URLS[1:]])
    async with context:
        await wi.fill_main_images(page, URLS)
        assert await page.evaluate('window.slots[0]') == other
    assert shop.uploads == []


async def test_upload_success_without_a_visible_slot_is_not_accepted(
    browser, cdn
):
    blob = _png(5)
    cdn['files'][URLS[0]] = blob
    shop = Shop()
    shop.reply = lambda names: {
        'status': '1 个文件上传成功',
        'materials': [{'url': URLS[0], 'name': n} for n in names],
    }
    context, page = await _open(browser, shop, [None, *URLS[1:]])
    async with context:
        await page.evaluate('window.dropNext = true')
        with pytest.raises(wi.WarehouseImageError) as info:
            await wi.fill_main_images(page, URLS)
    assert info.value.step == 'verify_slots'
    assert shop.uploads == [[_digest_name(blob)]]


async def test_slots_that_end_up_in_the_wrong_order_are_refused(browser, cdn):
    shop = Shop(materials=[(URLS[i], NAMES[i]) for i in range(5)])
    context, page = await _open(browser, shop, [None] * 5)
    async with context:
        # The form lands the confirmed set reversed: a confirm that
        # "succeeded" must not be mistaken for the requested order.
        await page.evaluate('window.shuffleNext = true')
        with pytest.raises(wi.WarehouseImageError) as info:
            await wi.fill_main_images(page, URLS)
        assert info.value.step == 'verify_slots'
        assert len(await page.evaluate('window.pickLog')) == 1
    assert shop.uploads == []


async def test_a_rejected_upload_stops_before_any_confirm(browser, cdn):
    cdn['files'][URLS[0]] = _png(3)
    shop = Shop()
    shop.reply = lambda names: {
        'status': '上传失败：图片含违规内容',
        'materials': [],
    }
    context, page = await _open(browser, shop, [None, *URLS[1:]])
    async with context:
        with pytest.raises(wi.WarehouseImageError) as info:
            await wi.fill_main_images(page, URLS)
        assert info.value.step == 'upload'
        assert '违规' in info.value.page_said
        assert await page.evaluate('window.pickLog') == []
        assert await page.evaluate('window.slots[0]') is None


async def test_a_risk_control_reply_is_reported_as_such(browser, cdn):
    cdn['files'][URLS[0]] = _png(3)
    shop = Shop()
    shop.reply = lambda names: {
        'status': '请完成安全验证后再试',
        'materials': [],
    }
    context, page = await _open(browser, shop, [None, *URLS[1:]])
    async with context:
        with pytest.raises(wi.WarehouseImageRiskError):
            await wi.fill_main_images(page, URLS)


async def test_a_redirected_or_non_image_download_is_refused(
    browser, monkeypatch
):
    answers = {
        URLS[0]: (302, b'', {'location': 'https://evil.example/a.jpg'}),
        URLS[1]: (200, b'<html>x</html>', {'content-type': 'text/html'}),
        URLS[2]: (
            200,
            b'\x89PNG\r\n\x1a\n' + b'\0' * (wi.MAX_DOWNLOAD_BYTES + 1),
            {'content-type': 'image/png'},
        ),
    }
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if str(request.url) not in answers:
            # Where a redirect would lead: a redirect must never be followed.
            return httpx.Response(
                200, content=_png(1), headers={'content-type': 'image/png'}
            )
        status, body, headers = answers[str(request.url)]
        return httpx.Response(status, content=body, headers=headers)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        'AsyncClient',
        lambda *a, **k: real(*a, transport=httpx.MockTransport(handler), **k),
    )
    for url in URLS[:3]:
        shop = Shop()
        context, page = await _open(browser, shop, [None] * 5)
        async with context:
            with pytest.raises(wi.WarehouseImageError) as info:
                await wi.fill_main_images(page, [url])
        assert info.value.step == 'download', (url, info.value)
        assert shop.uploads == []
    assert seen == URLS[:3]


async def test_nothing_is_published(browser, cdn):
    shop = Shop(materials=[(URLS[i], NAMES[i]) for i in range(5)])
    context, page = await _open(browser, shop, [None] * 5)
    async with context:
        await wi.fill_main_images(page, URLS)
        submits = await page.evaluate('window.__submits || 0')
    assert submits == 0


async def test_only_the_empty_slot_in_the_middle_is_filled(browser, cdn):
    shop = Shop(materials=[(URLS[1], NAMES[1])])
    seed = [URLS[0], None, *URLS[2:]]
    context, page = await _open(browser, shop, seed)
    async with context:
        await wi.fill_main_images(page, URLS)
        assert await page.evaluate('window.slots') == URLS
        assert await page.evaluate('window.pickLog') == [[URLS[1]]]
    assert shop.uploads == [] and cdn['hits'] == []


async def test_too_few_empty_slots_for_the_request_is_refused(browser, cdn):
    shop = Shop()
    seed = [None, None, URLS[3], URLS[4], None]
    context, page = await _open(browser, shop, seed)
    async with context:
        with pytest.raises(wi.WarehouseImageError) as info:
            await wi.fill_main_images(page, URLS)
        assert info.value.step == 'verify_slots'
        assert await page.evaluate('window.emptyClicks') == 0
    assert shop.uploads == [] and cdn['hits'] == []


async def test_more_inherited_images_than_requested_is_refused(browser, cdn):
    shop = Shop()
    context, page = await _open(browser, shop, URLS)
    async with context:
        with pytest.raises(wi.WarehouseImageError) as info:
            await wi.fill_main_images(page, URLS[:3])
        assert info.value.step == 'verify_slots'
        assert await page.evaluate('window.slots') == URLS
        assert await page.evaluate('window.emptyClicks') == 0


@pytest.mark.parametrize('count', [0, 6])
async def test_a_request_outside_the_five_main_image_slots_is_refused(
    browser, count
):
    context, page = await _open(browser, Shop(), [None] * 5)
    async with context:
        with pytest.raises(wi.WarehouseImageError) as info:
            await wi.fill_main_images(page, [URLS[0]] * count)
    assert info.value.step == 'input'
