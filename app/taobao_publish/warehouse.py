"""Read seller controls and operate the native same-store copy form."""

import asyncio
from collections.abc import Mapping
import hashlib
import json
import logging
import re
from urllib.parse import parse_qs, urlsplit

from app.taobao_publish.submit_endpoints import (
    TAOBAO_V2_PUBLISH_URL,
    TAOBAO_V2_SUBMIT_URL,
    parse_submit_response,
    submit_data_has_error,
)

logger = logging.getLogger(__name__)

LIST_URL = 'https://myseller.taobao.com/home.htm/SellManage/on_sale'
FREIGHT = '#sell-field-tbExtractWay [role=combobox]'
MENU = '.next-select-menu[role=listbox]:visible'
ID = re.compile(r'[0-9]{6,24}\Z')


class CheckError(ValueError):
    pass


class NotSubmitted(CheckError):
    """Refused before the submit button was clicked."""


def is_copy_url(url, item_id):
    u = urlsplit(url)
    q = parse_qs(u.query, keep_blank_values=True)
    return (
        u.scheme == 'https' and u.netloc == 'item.upload.taobao.com'
        and u.path == '/sell/v2/publish.htm' and ID.fullmatch(item_id) is not None
        and q.get('itemId') == [item_id] and q.get('copyItem') == ['true']
    )


def receipt_item(body, source, *, edited_id=None):
    if not isinstance(body, dict) or submit_data_has_error(body):
        return None
    ids = set()
    for obj in (body, body.get('data'), body.get('result')):
        if not isinstance(obj, dict):
            continue
        for k in ('itemId', 'itemNewId', 'itemNewID', 'ItemNewID', 'item_new_id', 'newItemId'):
            val = str(obj.get(k, ''))
            if ID.fullmatch(val) and val != source:
                ids.add(val)
    models = body.get('models')
    gm = models.get('globalMessage') if isinstance(models, dict) else None
    if isinstance(gm, dict):
        if gm.get('type') != 'success':
            return None
        succ = gm.get('successUrl')
        if isinstance(succ, str):
            u = urlsplit(succ)
            q = parse_qs(u.query, keep_blank_values=True)
            primaries = q.get('primaryId') or []
            if (
                u.path.endswith('success.htm')
                and (q.get('isEdit') == ['true']) == (edited_id is not None)
                and (edited_id is None or primaries == [edited_id])
                and len(primaries) == 1
                and ID.fullmatch(primaries[0])
                and primaries[0] != source
            ):
                ids.add(primaries[0])
    return ids.pop() if len(ids) == 1 else None


_SNAPSHOT = r"""() => {
 const f=window.Json?.models?.formValues;
 if(!f || !Array.isArray(f.sku)) return null;
 const field=k=>document.getElementById('sell-field-'+k);
 const val=k=>field(k)?.querySelector('input')?.value;
 const checked=k=>Array.from(field(k)?.querySelectorAll('input:checked')||[],
    e=>e.closest('label')?.parentElement?.innerText?.trim()).filter(Boolean);
 const str=x=>x==null?'':String(x);
 const sku=f.sku.map(s=>[(s.props||[]).map(p=>str(p.id)+':'+str(p.value)).sort(),
   str(s.skuPrice),str(s.skuStock),str(s.skuOuterId)]);
 const imgs=Array.from(field('mainImagesGroup')?.querySelectorAll('img.image-item')||[],
    e=>e.currentSrc || e.src);
 return {title:val('title')||f.title||'',category_id:str(f.category?.categorySelect?.id),
    price:str(f.price), quantity:str(f.quantity), sku_rows:sku,
    ship_from:f.shippingArea?.value?.text||'', ship_code:str(f.shippingArea?.value?.value),
    weight_kg:val('deliverWeight')??str(f.deliverWeight),
    freight_template:field('tbExtractWay')?.querySelector('[role=combobox]')?.getAttribute('aria-valuetext')||'',
    freight_id:str(f.tbExtractWay?.template), stock_rule:checked('subStock').join(' / '),
    dispatch_time:checked('tmDeliveryTime').join(' / '), image_urls:imgs, shelf:checked('startTime'),
    originals:(f.mainImagesGroup?.images||[]).map(i=>new URL(i.url,location.href).href),
    original_pix:(f.mainImagesGroup?.images||[]).map(i=>[String(i.width||''),String(i.height||'')])};
}"""
_THUMB = re.compile(r'(?i)(\.(?:jpe?g|png|webp))_[0-9]+x[0-9]+[^/]*$')


def _asset(url):
    u = urlsplit(url)
    return (u.hostname, _THUMB.sub(r'\1', u.path))


def differences(source, target, freight, *, images):
    keys = ('category_id', 'title', 'sku_rows', 'price', 'quantity', 'ship_from',
            'ship_code', 'weight_kg', 'dispatch_time', 'stock_rule')
    diff = [k for k in keys if source.get(k) != target.get(k)]
    if not freight or target.get('freight_template') != freight:
        diff.append('freight_template')
    if images:
        exp, actual = source.get('image_urls') or [], target.get('image_urls') or []
        if not exp or list(map(_asset, exp)) != list(map(_asset, actual)):
            diff.append('image_urls')
    return diff


def signature(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode()).hexdigest()


async def snapshot(page):
    await page.locator(FREIGHT).wait_for(timeout=15000)
    await page.wait_for_function(
        """() => typeof window.Json?.models?.formValues?.title === 'string'
          && !!document.querySelector('#sell-field-startTime input:checked')""",
        timeout=13000,
    )
    data = await page.evaluate(_SNAPSHOT)
    if not data or not all(data[k] for k in ('title', 'category_id', 'freight_template', 'freight_id')):
        raise CheckError('千牛未返回完整的标题、类目或店铺运费模板。')
    return data


async def ensure_logistics_checkbox(page):
    """Expand the freight block: 使用物流配送 must be checked first.

    Live evidence (catId=202030601): while the checkbox is unchecked the
    whole ``logis-block`` chain is 0x0 (overflow:hidden) and the template
    combobox cannot be clicked. Categories without the checkbox are a
    no-op. The middleware overlay may swallow pointer clicks, so the
    input's own JS click is used, then the expansion is verified.
    """
    state = await page.evaluate(
        """() => {
          const box = document.getElementById('sell-field-tbExtractWay');
          if (!box) return {found: false};
          const label = Array.from(box.querySelectorAll('label'))
            .find(l => (l.innerText || '').trim() === '使用物流配送');
          const input = label?.querySelector('input[type=checkbox]');
          if (!input) return {found: false};
          if (input.disabled) return {found: false};
          if (!input.checked) input.click();
          return {found: true, checked: input.checked};
        }"""
    )
    if not isinstance(state, dict) or not state.get('found'):
        return
    try:
        await page.wait_for_function(
            """() => {
              const box = document.getElementById('sell-field-tbExtractWay');
              const combo = box?.querySelector('[role=combobox]');
              const r = combo?.getBoundingClientRect();
              return !!r && r.width > 0 && r.height > 0;
            }""",
            timeout=6000,
        )
    except Exception as exc:
        raise CheckError(
            '勾选「使用物流配送」后运费模板仍未展开，未提交。'
        ) from exc


_AREA_RADIO = '#sell-field-shippingArea label:has-text("大陆及港澳台") input'


async def ensure_shipping_area(page):
    """Commit the seller's own default 发货地 when the page left it empty.

    Live evidence (catId=202030601): both 发货地 radios start unchecked
    and ``formValues.shippingArea`` is null; clicking 大陆及港澳台 makes
    the page commit the store's default origin, e.g.
    ``{"type": "1", "value": {"text": ..., "value": ...}}``. Nothing is
    invented: if the page commits no origin the publish stops.
    Returns the page's committed value, or None when the field is absent.
    """
    from app.taobao_publish.page_models import read_live_field  # noqa: PLC0415

    # Before a pick the live component has no ``value`` prop at all, so the
    # field's presence is decided by the DOM, not by the live reader.
    present = await page.evaluate(
        "() => !!document.getElementById('sell-field-shippingArea')"
    )
    if not present:
        return None
    live = await read_live_field(page, 'shippingArea')
    value = live.get('value') if live.get('found') else None
    if isinstance(value, dict) and isinstance(value.get('value'), dict):
        return value
    await page.locator(_AREA_RADIO).evaluate('e => e.click()')
    for _ in range(10):
        await asyncio.sleep(0.3)
        live = await read_live_field(page, 'shippingArea')
        value = live.get('value') if live.get('found') else None
        if isinstance(value, dict) and isinstance(value.get('value'), dict):
            return value
    raise CheckError('选择「大陆及港澳台」后页面未带出店铺默认发货地，未提交。')


async def freight_names(page, choose=None):
    await ensure_logistics_checkbox(page)
    combo = page.locator(FREIGHT)
    await combo.click(timeout=6000)
    menu = page.locator(MENU)
    try:
        await menu.wait_for(timeout=5000)
        opts = menu.locator('[role=option]:not([aria-disabled=true])')
        names = [s.strip() for s in await opts.all_inner_texts() if s.strip()]
        if choose is not None:
            if names.count(choose) != 1:
                raise CheckError('该运费模板不存在或同名，未更改商品。')
            await menu.get_by_role('option', name=choose, exact=True).click(timeout=5000)
            if await combo.get_attribute('aria-valuetext') != choose:
                raise CheckError('千牛未选中指定运费模板。')
        return list(dict.fromkeys(n for n in names if names.count(n) == 1))
    finally:
        if await menu.count():
            await combo.press('Escape', timeout=2500)


async def freight_names_force(page, choose):
    """Retry the template pick with the control's own JS click."""
    combo = page.locator(FREIGHT)
    await combo.evaluate('e => e.click()')
    menu = page.locator(MENU)
    await menu.wait_for(timeout=6000)
    opt = menu.get_by_role('option', name=choose, exact=True)
    if await opt.count() != 1:
        raise CheckError('该运费模板不存在或同名，未更改商品。')
    await opt.evaluate('e => e.click()')
    if await combo.get_attribute('aria-valuetext') != choose:
        raise CheckError('千牛未选中指定运费模板。')
    return [choose]


async def source_page(ctx, item_id):
    if not ID.fullmatch(item_id):
        raise CheckError('淘宝商品 ID 无效。')
    page = await ctx.new_page()
    try:
        await page.goto(f'{TAOBAO_V2_PUBLISH_URL}?itemId={item_id}', wait_until='domcontentloaded', timeout=25000)
        return page
    except BaseException:
        await page.close()
        raise


_BLOCK_REASON_JS = """() => {
  const text = (document.body?.innerText || '').replace(/\\s+/g, ' ').trim();
  const marks = ['宝贝发布异常', '当前登录账号发生变化', '没有权限', '无权限', '登录'];
  for (const mark of marks) {
    const at = text.indexOf(mark);
    if (at >= 0) return text.slice(at, at + 120);
  }
  return '';
}"""


async def publish_block_reason(page):
    """The page's own words when the edit form never renders."""
    try:
        reason = await page.evaluate(_BLOCK_REASON_JS)
    except Exception:
        return '页面未给出可读提示，请人工打开该商品编辑页核对。'
    reason = (reason or '').strip()
    return (
        f'页面提示：{reason}'
        if reason
        else '页面未给出可读提示，请人工打开该商品编辑页核对。'
    )


async def copy_page(ctx, item_id):
    if not ID.fullmatch(item_id):
        raise CheckError('淘宝商品 ID 无效。')
    page = await ctx.new_page()
    try:
        await page.goto(f'{TAOBAO_V2_PUBLISH_URL}?copyItem=true&itemId={item_id}', wait_until='domcontentloaded', timeout=25000)
        await snapshot(page)
        if not is_copy_url(page.url, item_id):
            raise CheckError('打开的不是“发布相似品”新建页；未触碰原商品。')
        return page
    except BaseException:
        await page.close()
        raise


_FORM_ERRORS_JS = """(field) => {
  const scope = field ? document.getElementById('sell-field-' + field) : document;
  if (!scope) return [];
  const sels = [
    '.sell-component-info-wrapper-msg-content.error',
    '.sell-component-assistant-error-v2-error-content',
    '.next-form-item-error',
    '[aria-invalid=true]',
  ];
  const seen = new Set();
  const out = [];
  for (const sel of sels) {
    for (const el of scope.querySelectorAll(sel)) {
      if (el.offsetParent === null) continue;
      const text = (el.innerText || el.getAttribute('aria-errormessage') || '')
        .replace(/\\s+/g, ' ').trim();
      if (text && !seen.has(text)) {
        seen.add(text);
        out.push(text.slice(0, 120));
      }
    }
  }
  return out;
}"""


async def _form_errors(page, field=None):
    try:
        items = await page.evaluate(_FORM_ERRORS_JS, field)
        return [str(x).strip() for x in (items or []) if str(x).strip()]
    except Exception:
        return []


def _is_submit_request(req):
    url = urlsplit(req.url)
    return (
        req.method == 'POST'
        and not url.fragment
        and url._replace(query='', fragment='').geturl() == TAOBAO_V2_SUBMIT_URL
    )


async def select_instock(page):
    try:
        # The middleware overlay intercepts pointer clicks on this control.
        await page.locator(
            '#sell-field-startTime label:has-text("放入仓库") input'
        ).evaluate('e => { e.click(); }')
        await page.wait_for_function(
            """() => {
              const box = document.getElementById('sell-field-startTime');
              const on = Array.from(box?.querySelectorAll('input:checked') || [])
                .map(e => e.closest('label')?.parentElement?.innerText.trim());
              return on.length === 1 && on[0] === '放入仓库';
            }""",
            timeout=5000,
        )
    except Exception as exc:
        raise CheckError('未能确认千牛选中「放入仓库」，未提交。') from exc


_SET_COPY_CATEGORY_DEFAULTS_JS = """({url, values}) => {
  if (location.href !== url) return false;
  const engine = window.GlobalStore?.engine;
  const current = engine?.getModels?.('formValues')?.catProp;
  const component = engine?.getComponent?.('catProp');
  if (!current || typeof current !== 'object' || Array.isArray(current)
      || typeof component?.setProps !== 'function') return false;
  const blank = value => value == null || value === ''
    || (typeof value === 'object' && Object.keys(value).length === 0);
  if (Object.keys(values).some(key => !blank(current[key]))) return false;
  component.setProps({value: {...current, ...values}});
  return true;
}"""


async def _apply_copy_category_defaults(page, copy_url, source, defaults):
    from app.taobao_publish import page_models  # noqa: PLC0415
    from app.taobao_publish.cat_prop_matching import (  # noqa: PLC0415
        match_copy_category_defaults,
    )

    field = await page_models.read_live_field(page, 'catProp')
    rows, current = field.get('dataSource'), field.get('value')
    if not isinstance(rows, list) or not isinstance(current, Mapping):
        return
    values = match_copy_category_defaults(rows, current, source, defaults)
    if not values:
        return
    change = {'url': copy_url, 'values': values}
    if not await page.evaluate(_SET_COPY_CATEGORY_DEFAULTS_JS, change):
        raise CheckError('千牛类目属性在预检后发生变化，未提交。')
    try:
        await page.wait_for_function(
            """({url, values}) => {
                const current = window.GlobalStore?.engine
                  ?.getModels?.('formValues')?.catProp;
                return location.href === url && current &&
                  Object.entries(values).every(([key, value]) =>
                    JSON.stringify(current[key]) === JSON.stringify(value));
            }""",
            arg=change,
            timeout=4000,
        )
    except Exception as exc:
        raise CheckError('千牛未确认已保存的类目默认值，未提交。') from exc


async def prepare_form(
    page, item_id, source, freight, *, source_category=None,
    category_defaults=None,
):
    from app.taobao_publish.warehouse_images import fill_main_images  # noqa: PLC0415

    copy_url = page.url
    if not is_copy_url(copy_url, item_id):
        raise CheckError('只允许在本店的“发布相似品”新建页操作。')
    initial = await snapshot(page)
    diff = differences(source, initial, source['freight_template'], images=False)
    if diff:
        raise CheckError('复制页没有继承原品字段：' + '、'.join(diff))
    if freight != initial['freight_template']:
        try:
            await freight_names(page, choose=freight)
        except Exception:
            # The freight combobox sits under the same middleware overlay;
            # the mirrored framework still accepts the picker's own click.
            await freight_names_force(page, choose=freight)
    await select_instock(page)
    if category_defaults:
        await _apply_copy_category_defaults(
            page, copy_url, source_category or {}, category_defaults
        )
    if errors := await _form_errors(page, 'catProp'):
        raise CheckError(
            '千牛表单校验未通过，未上传图片：' + '；'.join(errors[:5])
        )
    await fill_main_images(
        page, source['originals'], source.get('original_pix')
    )
    final = await snapshot(page)
    diff = differences(source, final, freight, images=False)
    if diff or final['shelf'] != ['放入仓库'] or len(final['image_urls']) != len(source['originals']):
        raise CheckError('提交前核对未通过：' + ('、'.join(diff) or '仓库状态或主图数不一致'))
    errors = await _form_errors(page)
    if errors:
        raise CheckError('千牛表单校验未通过，未提交：' + '；'.join(errors[:5]))
    return final


async def send_once(page, item_id, expected):
    current = await snapshot(page)
    if (not is_copy_url(page.url, item_id) or current['shelf'] != ['放入仓库']
            or differences(expected, current, expected['freight_template'], images=True)):
        raise NotSubmitted('提交前页面发生变化，未点击。')
    submit = page.get_by_role('button', name='提交宝贝信息', exact=True)
    try:
        # A trial click only checks actionability; it dispatches nothing.
        await submit.click(timeout=4000, trial=True)
        pointer = True
    except Exception:
        # The middleware overlay swallows the pointer; the button's own
        # handler is the one a person's click reaches.
        pointer = False

    def is_submit(r):
        return _is_submit_request(r.request)

    submit_sent = False

    def on_request(req):
        nonlocal submit_sent
        if _is_submit_request(req):
            submit_sent = True

    has_listener = hasattr(page, 'on') and hasattr(page, 'remove_listener')
    if has_listener:
        page.on('request', on_request)
    # The click must fire while the response is awaited, and exactly once:
    # a click with an unknown outcome is never repeated.
    try:
        async with page.expect_response(is_submit, timeout=22000) as response:
            if pointer:
                await submit.click(timeout=4000)
            else:
                await submit.evaluate('e => e.click()')
    except Exception:
        if has_listener and not submit_sent:
            errs = await _form_errors(page)
            detail = '；'.join(errs[:5]) if errs else '可能被千牛前端校验或弹窗拦截'
            raise NotSubmitted(f'点击提交后未发出 submit 请求：{detail}') from None
        raise
    finally:
        if has_listener:
            page.remove_listener('request', on_request)
    r = await response.value
    if not r.ok:
        return None, f'千牛提交 HTTP {r.status}；未再次提交。'
    raw = await r.text()
    data = parse_submit_response(raw)
    new_id = receipt_item(data, item_id)
    if not new_id:
        logger.info('warehouse submit unparsed status=%s body=%s', r.status, raw[:600])
        return None, '已点击一次，千牛没有返回可验证的新商品 ID；请在仓库核对，不要重复提交。'
    return new_id, ''


async def in_warehouse(ctx, item_id):
    tab = await ctx.new_page()
    try:
        await tab.goto(LIST_URL, wait_until='domcontentloaded', timeout=22000)
        section = tab.locator('[role=tab][data-ui-test=in_stock]')
        # Some sessions show an optional product-attribute notice on first use.
        for close in await tab.locator('.next-dialog-close:visible').all():
            await close.click(timeout=2000)
        await section.click(timeout=10000)
        if await section.get_attribute('aria-selected') != 'true':
            await tab.wait_for_selector(
                '[data-ui-test=in_stock][aria-selected=true]', timeout=4500,
            )
        box = tab.get_by_placeholder('多个ID以逗号或空格分隔', exact=True)
        await box.fill(item_id, timeout=6000)
        await tab.get_by_role('button', name='搜索', exact=True).click(timeout=5000)
        row = tab.locator('tr').filter(
            has=tab.get_by_text('ID:' + item_id, exact=True),
        )
        await row.wait_for(state='visible', timeout=12000)
        return (await section.get_attribute('aria-selected') == 'true'
                and await row.count() == 1)
    finally:
        await tab.close()
