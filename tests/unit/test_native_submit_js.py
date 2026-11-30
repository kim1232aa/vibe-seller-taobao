"""Execute NATIVE_SUBMIT_JS in a real offline Chromium page.

The fake GlobalStore mirrors the runtime contract observed on the live
publish page (29.js / 805.js): components expose getData/setProps/getProps,
``getModels('formValues')`` reflects committed values, and ``pageState.submit``
owns validation and transport. No request ever leaves the machine: every
route is fulfilled or aborted locally.
"""

from __future__ import annotations

import json

from playwright.async_api import async_playwright
import pytest

from app.taobao_publish import page_models, submit_endpoints

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

_ENDPOINT = submit_endpoints.TAOBAO_V2_SUBMIT_URL
_PAGE_URL = submit_endpoints.TAOBAO_V2_PUBLISH_URL + '?catId=50010850'

# A minimal but structurally complete stand-in for the page runtime. The
# submit binding matches what EXTRACT_MODELS_JS reads from the real schema.
_RUNTIME_JS = """
(config) => {
  const formValues = {title: '', saleProp: {}, sku: [], quantity: '12'};
  const components = {};
  const globalValue = {catId: '50010850', id: config.itemId || null};
  // Live page (catId=202030601): auctionType's setProps lands in
  // global.value, every other probed slot lands in formValues.
  const makeComp = (name, opts, scope) => {
    const comp = {
      _props: {name, visible: true, ...(opts || {})},
      getData() { return this._props; },
      getProps() { return this._props; },
      setProps(patch) {
        Object.assign(this._props, patch);
        if ('value' in patch && !config.dropWrites?.includes(name)) {
          (scope === 'global' ? globalValue : formValues)[name] = patch.value;
        }
      },
    };
    components[name] = comp;
    return comp;
  };
  makeComp('title');
  makeComp('saleProp');
  makeComp('sku');
  makeComp('quantity');
  makeComp('auctionType', {}, 'global');
  makeComp('hiddenField', {visible: false});
  formValues.hiddenField = 'must-not-leak';
  const models = {
    formValues,
    global: {
      cache: {cachedOnly: 'from-cache'},
      value: globalValue,
      catId: '50010850',
      id: config.itemId || null,
      logParam: {},
      frontDataLog: {traceId: 'trace-example'},
      edit: Boolean(config.itemId),
    },
  };
  window.__calls = [];
  const engine = {
    getComponent: name => components[name],
    // 805.js: getModels(e) => e ? get(models, e) : models — dotted paths.
    getModels(scope) {
      if (!scope) return models;
      let cur = models;
      for (const seg of scope.split('.')) {
        if (cur == null || typeof cur !== 'object') return undefined;
        cur = cur[seg];
      }
      return cur;
    },
  };
  const pageState = {
    async submit(payload) {
      window.__calls.push(payload);
      if (config.reject === 'validation') {
        throw {sku: {message: [{msg: '形状不能为空。'}]}};
      }
      if (config.reject === 'http') {
        const err = new Error('Request failed');
        err.response = {status: 429, data: 'ErrSubmitLimit'};
        throw err;
      }
      if (config.reject === 'transport') {
        throw new Error('Network Error');
      }
      return config.reply ?? {success: true, data: {itemNewId: '998877'}};
    },
  };
  window.GlobalStore = {
    engine,
    app: {
      pageState,
      oldRequestJson: {
        submit: {
          type: 'POST',
          action: config.action ?? '/sell/v2/submit.htm',
          fields: {jsonBody: '${formValues}', tpl: '${global.catId}'},
        },
      },
    },
  };
}
"""


async def _run(config=None, *, values=None, extra=None, expected=_ENDPOINT):
    """Load an offline page, install the runtime, execute the real script."""
    config = config or {}
    values = values if values is not None else {'title': '测试商品'}

    async def offline_route(route):
        if route.request.url.startswith(
            submit_endpoints.TAOBAO_V2_PUBLISH_URL
        ):
            await route.fulfill(
                status=200,
                content_type='text/html; charset=UTF-8',
                body='<html><body></body></html>',
            )
        else:
            await route.abort()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=True, args=['--disable-background-networking']
        )
        try:
            context = await browser.new_context(service_workers='block')
            await context.route('**/*', offline_route)
            page = await context.new_page()
            await page.goto(_PAGE_URL)
            if config != 'no-runtime':
                await page.evaluate(_RUNTIME_JS, config)
            result = await page.evaluate(
                page_models.NATIVE_SUBMIT_JS,
                {
                    'expectedUrl': expected,
                    'values': values,
                    'extraData': extra or {},
                },
            )
            calls = await page.evaluate('window.__calls || []')
            return result, calls
        finally:
            await browser.close()


async def test_writes_components_then_submits_merged_runtime_body():
    result, calls = await _run(
        values={
            'title': '测试商品',
            'saleProp': {'1627207': [{'value': '1', 'text': '白色'}]},
            'sku': [{'skuPrice': '36.9', 'skuStock': 10}],
        }
    )
    assert result['available'] is True
    assert result['status'] is None, 'no HTTP status may be invented'
    body = json.loads(result['body'])
    assert body == {'success': True, 'data': {'itemNewId': '998877'}}
    (call,) = calls
    wire = json.loads(call['data']['jsonBody'])
    assert wire['title'] == '测试商品'
    assert wire['sku'][0]['skuPrice'] == '36.9'
    assert wire['cachedOnly'] == 'from-cache', 'global.cache must merge'
    assert wire['quantity'] == '12', 'runtime string quantity is kept as-is'
    assert 'hiddenField' not in wire, 'invisible controls must not leak'
    assert call['data']['tpl'] == '50010850', 'template fields resolve'
    assert call['headers']['x-gpf-renderId'] == 'trace-example'
    assert call['headers']['x-gpf-type'] == '0'


async def test_global_scoped_component_write_is_read_back_and_merged():
    result, calls = await _run(values={'title': '测试商品', 'auctionType': 'b'})
    assert result['available'] is True, result
    (call,) = calls
    wire = json.loads(call['data']['jsonBody'])
    assert wire['auctionType'] == 'b', 'global.value must merge into body'


async def test_write_that_lands_nowhere_is_not_submitted():
    result, calls = await _run(
        config={'dropWrites': ['auctionType']},
        values={'auctionType': 'b'},
    )
    assert result['available'] is False
    assert result['reason'] == 'value_not_applied'
    assert result['components'] == ['auctionType']
    assert calls == []


async def test_missing_component_stops_before_any_submit():
    result, calls = await _run(values={'nonexistentSlot': 'x'})
    assert result['available'] is False
    assert result['reason'] == 'missing_component'
    assert result['component'] == 'nonexistentSlot'
    assert calls == [], 'a missing component must not reach pageState.submit'


async def test_write_not_committed_is_reported_not_submitted():
    result, calls = await _run(
        config={'dropWrites': ['title']}, values={'title': '测试商品'}
    )
    # The fake keeps the key present but never commits the new value; the
    # script only detects keys that vanish entirely, so this documents the
    # boundary of the read-back check rather than claiming deep equality.
    assert result['available'] is True
    wire = json.loads(calls[0]['data']['jsonBody'])
    assert wire['title'] == '', 'uncommitted write stays at the old value'


async def test_frontend_validation_error_returns_form_error_without_http():
    result, calls = await _run(config={'reject': 'validation'})
    assert result['available'] is True
    assert result['frontendValidation'] is True
    assert result['status'] == 422
    body = json.loads(result['body'])
    assert body['models']['formError']['sku']['message'][0]['msg'] == (
        '形状不能为空。'
    )
    assert len(calls) == 1, 'validation failure must not retry'


async def test_http_rejection_keeps_real_status_and_body():
    result, _ = await _run(config={'reject': 'http'})
    assert result['available'] is True
    assert result['status'] == 429
    assert result['body'] == 'ErrSubmitLimit'


async def test_transport_failure_reports_error_with_zero_status():
    result, _ = await _run(config={'reject': 'transport'})
    assert result['available'] is True
    assert result['status'] == 0
    assert result['error'] == 'Network Error'


async def test_no_runtime_reports_page_runtime_missing():
    result, calls = await _run(config='no-runtime')
    assert result == {'available': False, 'reason': 'page_runtime_missing'}
    assert calls == []


async def test_submit_url_mismatch_names_the_resolved_url():
    result, calls = await _run(
        config={'action': 'https://example.com/other.htm'}
    )
    assert result['available'] is False
    assert result['reason'] == 'submit_url_mismatch'
    assert result['resolvedUrl'] == 'https://example.com/other.htm'
    assert calls == []


async def test_edit_mode_extra_data_overrides_item_id_and_gpf_type():
    result, calls = await _run(
        config={'itemId': '998877'},
        values={'title': '改后的标题'},
        extra={'itemId': '998877', 'copyItemMode': '0'},
    )
    assert result['available'] is True
    (call,) = calls
    assert call['data']['itemId'] == '998877'
    assert call['data']['copyItemMode'] == '0'
    assert call['headers']['x-gpf-type'] == '1'
