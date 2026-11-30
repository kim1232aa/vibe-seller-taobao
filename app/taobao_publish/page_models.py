"""Read publish-page defaults and bindings for the native submit body.

The Taobao v2 page binds ``request.submit.fields.jsonBody`` to its runtime
form model, not to the initial ``window.Json.models.formValues`` snapshot.
A declared component can have no initial value. The five-section editor DTO
is a separate format and is not sent by that page's submit request.
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
import json
import re
from typing import Any

from app.main_3_4.http_qianniu import UploadedImage
from app.taobao_publish.local_images import PictureUpload

EXTRACT_MODELS_JS = r"""
() => {
  const pick = (value) => {
    if (!value || typeof value !== 'object') return null;
    if (value.models?.formValues) return [value.models, value];
    if (value.data?.models?.formValues) {
      return [value.data.models, value.data];
    }
    if (value.formValues) return [value, value];
    return null;
  };
  const readSubmitSchema = schema => {
    const request = schema?.request?.submit;
    if (request?.type !== 'POST' || request.fields?.jsonBody !== '${formValues}'
        || typeof request.action !== 'string' || !request.action) return null;
    let endpoint;
    try { endpoint = new URL(request.action, document.baseURI).href; }
    catch (error) { return null; }
    const bound = name => schema.components?.[name]?.props?.name === name &&
      schema.components[name].ref?.['props.value'] === `formValues.${name}`;
    const subItems = schema.components?.mainImagesGroup?.props?.subItems;
    return {
      endpoint, title: bound('title'),
      catProp: bound('catProp'), price: bound('price'), quantity: bound('quantity'),
      mainImagesGroupImages: bound('mainImagesGroup') &&
        Array.isArray(subItems) && subItems.some(item => item?.name === 'images'),
      threeToFourImages: bound('threeToFourImages'),
      shippingArea: bound('shippingArea'),
    };
  };
  const result = (source, models, schema = null) => {
    const saleProp = models.components?.saleProp || models.saleProp;
    const catProp = models.components?.catProp || models.catProp;
    const auctionType = [
      models.global?.value?.auctionType,
      models.global?.auctionType,
      models.auctionType,
      models.formValues.auctionType,
    ].find(value => typeof value === 'string' && value.trim());
    const gv = models.global?.value || models.global || {};
    const pickGlobal = (name) => {
      const v = gv[name];
      return typeof v === 'string' || typeof v === 'number' ? v : null;
    };
    const logId = gv.logParam?.itemId;
    const submitGlobals = models.global ? {
      catId: pickGlobal('catId'), itemId: pickGlobal('id'),
      copyItem: pickGlobal('copyItem'),
      copyItemNewId: typeof logId === 'string' || typeof logId === 'number'
        ? logId : null,
      sourceItemId: pickGlobal('sourceItemId'),
      sourceType: pickGlobal('sourceType'),
      commendItem: pickGlobal('commendItem'),
    } : null;
    return {
      found: true, source, formValues: models.formValues,
      auctionType: auctionType ?? null,
      submitGlobals,
      submitSchema: readSubmitSchema(schema),
      saleProps: Array.isArray(saleProp?.dataSource) ? saleProp.dataSource : null,
      itemProps: Array.isArray(catProp?.dataSource) ? catProp.dataSource : null,
    };
  };
  const globals = [
    ['__INITIAL_STATE__', window.__INITIAL_STATE__],
    ['__DATA__', window.__DATA__],
    ['Json', window.Json],
    ['__INITIAL_MODELS__', window.__INITIAL_MODELS__],
    ['g_config', window.g_config],
    ['__PAGE_DATA__', window.__PAGE_DATA__],
  ];
  for (const [name, value] of globals) {
    const match = pick(value);
    if (match) return result(name, ...match);
  }
  const scripts = Array.from(document.querySelectorAll('script'));
  for (let i = 0; i < scripts.length; i++) {
    const text = scripts[i].textContent || '';
    if (text.indexOf('"formValues"') < 0) continue;
    const start = text.indexOf('{');
    if (start < 0) continue;
    try {
      const parsed = JSON.parse(text.slice(start));
      const match = pick(parsed);
      if (match) return result('script:' + i, ...match);
    } catch (error) {
      continue;
    }
  }
  return {found: false, source: '', formValues: null};
}
"""

READ_LIVE_FIELD_JS = r"""
(name) => {
  const missing = {found: false};
  const usable = props => Boolean(props) && props.name === name && 'value' in props;
  const serialize = props => {
    try {
      return {
        found: true,
        value: JSON.parse(JSON.stringify(props.value)),
        dataSource: props.dataSource == null
          ? null
          : JSON.parse(JSON.stringify(props.dataSource)),
      };
    } catch (error) {
      return missing;
    }
  };
  const field = document.getElementById(`sell-field-${name}`);
  if (!field) return missing;

  // A DOM node keeps the fiber it was mounted with, so that fiber and its
  // alternate swap roles on every commit. Only the root's current tree holds
  // the committed props; read those instead of guessing between the two.
  const attached = [];
  for (const node of [field, ...field.querySelectorAll('*')]) {
    for (const key of Object.keys(node)) {
      if (
        !key.startsWith('__reactFiber$') &&
        !key.startsWith('__reactInternalInstance$')
      ) continue;
      const fiber = node[key];
      if (fiber && typeof fiber === 'object') attached.push(fiber);
    }
  }
  const roots = [];
  for (const fiber of attached) {
    let top = fiber;
    while (top.return) top = top.return;
    const root = top.stateNode && top.stateNode.current;
    if (root && roots.indexOf(root) < 0) roots.push(root);
  }
  if (roots.length) {
    for (const root of roots) {
      const stack = [root];
      let budget = 100000;
      while (stack.length && budget-- > 0) {
        const fiber = stack.pop();
        if (usable(fiber.memoizedProps)) return serialize(fiber.memoizedProps);
        if (fiber.sibling) stack.push(fiber.sibling);
        if (fiber.child) stack.push(fiber.child);
      }
    }
    return missing;
  }

  // No reachable React root: each fiber branch may hold committed props, so
  // only a value that both branches agree on is treated as the live one.
  for (const fiber of attached) {
    const base = fiber.memoizedProps;
    const alternate = fiber.alternate && fiber.alternate.memoizedProps;
    if (!usable(base)) continue;
    if (!fiber.alternate) return serialize(base);
    if (!usable(alternate)) continue;
    try {
      if (JSON.stringify(base.value) === JSON.stringify(alternate.value)) {
        return serialize(base);
      }
    } catch (error) {
      continue;
    }
  }
  return missing;
}
"""


async def read_live_field(page: Any, name: str) -> Mapping[str, Any]:
    """Read React's current field; server snapshots are not a fallback."""
    result = await page.evaluate(READ_LIVE_FIELD_JS, name)
    if not isinstance(result, Mapping) or result.get('found') is not True:
        return {'found': False}
    return result if 'value' in result else {'found': False}


DESC_NATIVE_PATH = ('descForShenbiMobile', 'descContainer', 'nativeDetail')
DESC_DETAIL_PATH = ('descForShenbiMobile', 'descContainer', 'detail')

_WRITABLE_TOP = (
    'title',
    'subtitle',
    'subTitle',
    'shortTitle',
    'shopping_title',
    'outerId',
    'sellPoint',
    'sellPoints',
    'saleProp',
    'sku',
)


def _description_json(state: Mapping[str, Any]) -> str:
    value = state.get('description')
    if isinstance(value, str):
        return value
    return json.dumps(value or [], ensure_ascii=False, separators=(',', ':'))


def _image_entries(pictures: Sequence[PictureUpload]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for picture in pictures:
        if isinstance(picture, UploadedImage):
            entry = {
                'id': picture.file_id,
                'url': picture.url,
                'name': picture.file_name,
                'size': str(picture.size),
                'pix': picture.pix,
            }
            if picture.folder_id is not None:
                entry['folderId'] = picture.folder_id
            out.append(entry)
        elif isinstance(picture, str) and picture.strip():
            out.append({'url': picture})
    return out


def _set_path(
    root: MutableMapping[str, Any],
    path: Sequence[str],
    value: Any,
    applied: list[str],
) -> None:
    node: Any = root
    for key in path[:-1]:
        if not isinstance(node, MutableMapping) or key not in node:
            return
        node = node[key]
    leaf = path[-1]
    if isinstance(node, MutableMapping) and leaf in node:
        node[leaf] = value
        applied.append('.'.join(path))


def _sale_prop_form(
    existing: Mapping[str, Any],
    props: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    result = dict(existing)
    for prop in props:
        if prop.get('pid') is None:
            continue
        pid = str(prop['pid'])
        prior = existing.get(pid)
        sample = prior.get('value') if isinstance(prior, Mapping) else prior
        value_key = (
            'id'
            if isinstance(sample, list)
            and sample
            and (isinstance(sample[0], Mapping) and 'id' in sample[0])
            else 'value'
        )
        values = [
            {
                value_key: value['vid'],
                'text': value.get('text'),
                **{
                    key: value[key]
                    for key in ('image', 'remark')
                    if value.get(key)
                },
            }
            for value in prop.get('value', ())
            if isinstance(value, Mapping) and value.get('vid') is not None
        ]
        result[pid] = (
            {**prior, 'value': values} if isinstance(prior, Mapping) else values
        )
    return result


def _sku_prop_identity(row: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    props = row.get('props')
    if not isinstance(props, list):
        return ()
    parts = []
    for prop in props:
        if not isinstance(prop, Mapping):
            return ()
        field = prop.get('id') or prop.get('name')
        if not field or prop.get('value') is None:
            return ()
        parts.append((str(field), str(prop['value'])))
    return tuple(sorted(parts))


def _sku_form(
    existing: Sequence[Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    native: bool,
) -> list[dict[str, Any]]:
    if not native:
        return list(rows)
    old_rows = [row for row in existing if isinstance(row, Mapping)]
    template = next(
        (
            row
            for row in old_rows
            if not row.get('props') and not row.get('skuId')
        ),
        {},
    )
    defaults = {
        key: value
        for key, value in template.items()
        if not (key == 'skuPicture' or key.startswith('skuParam_')) or not value
    }
    matching: dict[tuple[tuple[str, str], ...], Mapping[str, Any]] = {}
    ambiguous: set[tuple[tuple[str, str], ...]] = set()
    for old in old_rows:
        if identity := _sku_prop_identity(old):
            if identity in matching:
                ambiguous.add(identity)
            matching[identity] = old
    result = []
    for row in rows:
        identity = _sku_prop_identity(row)
        prior = matching.get(identity, {}) if identity not in ambiguous else {}
        entry = {
            key: value
            for key, value in {**defaults, **prior}.items()
            if key
            not in ('skuId', 'props', 'skuPrice', 'skuStock', 'skuOuterId')
        }
        entry.update({
            key: value
            for key, value in row.items()
            if key.startswith('skuParam_')
        })
        if row.get('props') is not None:
            entry['props'] = row['props']
        for key, fallback in (
            ('skuPrice', 'price'),
            ('skuStock', 'store'),
            ('skuOuterId', 'skuType'),
        ):
            value = row.get(fallback)
            if value is None:
                value = row.get(key)
            if value is not None:
                entry[key] = value
        if row.get('skuPicture') is not None:
            entry['skuPicture'] = row['skuPicture']
        elif row.get('image'):
            entry['skuPicture'] = [{'url': row['image']}]
        result.append(entry)
    return result


def read_initial_auction_type(model: Mapping[str, Any]) -> str | None:
    value = model.get('auctionType')
    return value if isinstance(value, str) and value.strip() else None


READ_SKU_ATTRIBUTES_JS = r"""
() => {
  const box = document.getElementById('sell-field-sku');
  if (!box) return null;
  const nodes = [box, ...box.querySelectorAll('*')].slice(0, 400);
  for (const node of nodes) {
    const keys = Object.keys(node).filter(key =>
      key.startsWith('__reactFiber$') || key.startsWith('__reactInternalInstance$')
    );
    for (const key of keys) {
      let fiber = node[key];
      for (let depth = 0; fiber && depth < 22; depth++, fiber = fiber.return) {
        const props = fiber.memoizedProps || {};
        const attributes = props.attributes;
        if (
          attributes && typeof attributes === 'object'
          && !Array.isArray(attributes)
          && Object.keys(attributes).some(name => name.startsWith('skuParam_'))
        ) {
          try {
            return JSON.parse(JSON.stringify(attributes));
          } catch (error) {
            return null;
          }
        }
      }
    }
  }
  return null;
}
"""


def sku_param_defs(
    raw: Any,
) -> list[dict[str, Any]]:
    """Native per-SKU category params declared by the live page."""
    if not isinstance(raw, Mapping):
        return []
    out: list[dict[str, Any]] = []
    for key, row in raw.items():
        if not isinstance(key, str) or not key.startswith('skuParam_'):
            continue
        if not isinstance(row, Mapping):
            continue
        options = row.get('dataSource')
        out.append({
            'key': key,
            'name': key[len('skuParam_') :],
            'label': row.get('label')
            if isinstance(row.get('label'), str)
            else '',
            'required': row.get('required') is True,
            'multiple': row.get('multiple') is True,
            'ui_type': row.get('uiType'),
            'options': [
                {
                    'text': str(
                        item.get('name') or item.get('text') or ''
                    ).strip(),
                    'value': item.get('value'),
                }
                for item in options or ()
                if isinstance(item, Mapping) and item.get('value') is not None
            ]
            if isinstance(options, list)
            else [],
        })
    return out


async def read_sku_param_defs(page: Any) -> list[dict[str, Any]]:
    raw = await page.evaluate(READ_SKU_ATTRIBUTES_JS)
    return sku_param_defs(raw)


READ_SUBMIT_GLOBALS_JS = r"""
() => {
  const global = window.Json?.models?.global || {};
  const value = global.value || global || {};
  const logParam = value.logParam || {};
  const pick = (name) => {
    const v = value[name];
    return typeof v === 'string' || typeof v === 'number' ? v : null;
  };
  const logId = typeof logParam.itemId === 'string' || typeof logParam.itemId === 'number'
    ? logParam.itemId : null;
  return {
    catId: pick('catId'), itemId: pick('id'), copyItem: pick('copyItem'),
    copyItemNewId: logId, sourceItemId: pick('sourceItemId'),
    sourceType: pick('sourceType'), commendItem: pick('commendItem'),
  };
}
"""


async def read_submit_globals(page: Any) -> dict[str, Any]:
    """The page's own ``request.submit`` bindings to ``global.*``."""
    value = await page.evaluate(READ_SUBMIT_GLOBALS_JS)
    return dict(value) if isinstance(value, Mapping) else {}


NATIVE_SUBMIT_JS = r"""
async ({expectedUrl, values, extraData, preserveEditorState}) => {
  const gs = window.GlobalStore;
  const eng = gs && gs.engine;
  const ps = gs && gs.app && gs.app.pageState;
  if (
    !eng || !ps
    || typeof ps.submit !== 'function'
    || typeof eng.getComponent !== 'function'
    || typeof eng.getModels !== 'function'
  ) {
    return {available: false, reason: 'page_runtime_missing'};
  }
  const req = gs.app?.oldRequestJson?.submit
    || gs.json?.request?.submit
    || window.Json?.request?.submit;
  if (
    !req || req.type !== 'POST'
    || typeof req.action !== 'string' || !req.action
    || req.fields?.jsonBody !== '${formValues}'
  ) {
    return {available: false, reason: 'unexpected_submit_contract'};
  }
  let resolvedUrl;
  try {
    resolvedUrl = new URL(req.action, document.baseURI).href;
  } catch (error) {
    return {available: false, reason: 'invalid_submit_action'};
  }
  if (expectedUrl && resolvedUrl !== expectedUrl) {
    return {available: false, reason: 'submit_url_mismatch', resolvedUrl};
  }

  const ordered = ['saleProp', 'customSaleProp', 'sku'];
  const entries = Object.entries(values || {}).sort(([a], [b]) => {
    const ia = ordered.indexOf(a);
    const ib = ordered.indexOf(b);
    if (ia === -1 && ib === -1) return 0;
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });
  for (const [key, val] of entries) {
    const comp = eng.getComponent(key);
    if (!comp || typeof comp.getData !== 'function' || !comp.getData()) {
      return {available: false, reason: 'missing_component', component: key};
    }
    comp.setProps({value: val});
  }
  await new Promise(resolve => setTimeout(resolve, 60));
  // A component commits into formValues or, for page-level fields such as
  // auctionType, into global.value; the submit merges both.
  const notApplied = [];
  for (const [key, val] of entries) {
    const inForm = eng.getModels('formValues')?.[key];
    const inGlobal = eng.getModels('global.value')?.[key];
    if (inForm === undefined && inGlobal === undefined) notApplied.push(key);
  }
  if (notApplied.length) {
    return {available: false, reason: 'value_not_applied', components: notApplied};
  }

  // The editor redraw reads its own state and overwrites formValues.
  // Callers that already placed the description they want to save pass
  // preserveEditorState; every other submit keeps the page's own redraw.
  try {
    if (!preserveEditorState && typeof window.liteDetailEditor111Draw === 'function') {
      await window.liteDetailEditor111Draw();
    }
  } catch (error) {
    // 29.js's We() resolves unconditionally so pageState.submit owns checks.
  }

  const models = eng.getModels() || {};
  const resolveTpl = (node) => {
    if (Array.isArray(node)) return node.map(resolveTpl);
    if (node && typeof node === 'object') {
      const out = {};
      for (const [k, v] of Object.entries(node)) out[k] = resolveTpl(v);
      return out;
    }
    if (typeof node === 'string' && /^\$\{[\w|$\-._]+\}$/.test(node)) {
      let cur = models;
      for (const seg of node.slice(2, -1).split('.')) {
        if (cur == null || typeof cur !== 'object') {
          cur = undefined;
          break;
        }
        cur = cur[seg];
      }
      return cur;
    }
    return node;
  };

  const formValues = eng.getModels('formValues') || {};
  const visibleValues = {};
  for (const key of Object.keys(formValues)) {
    const props = eng.getComponent(key)?.getProps?.() || {};
    if (key === 'saleProp' || props.visible !== false) {
      visibleValues[key] = formValues[key];
    }
  }
  const g = eng.getModels('global') || {};
  const mergedBody = Object.assign(
    {},
    g.cache || Object.create(null),
    g.value || Object.create(null),
    visibleValues,
  );
  const submitFields = Object.assign({}, req.fields || {});
  delete submitFields.jsonBody;
  const resolvedFields = resolveTpl(submitFields);
  const logParam = g.logParam || {};
  const data = Object.assign(
    {},
    resolvedFields,
    {
      catId: g.catId,
      copyItem: g.copyItem,
      copyItemNewId: logParam.itemId,
      itemId: g.id,
      sourceItemId: g.sourceItemId,
      sourceType: g.sourceType,
      commendItem: g.commendItem,
      commendItemId: g.commendItemId,
      copyItemMode: g.copyItemMode,
      jsonBody: JSON.stringify(mergedBody),
    },
    extraData || {},
  );
  for (const [k, v] of Object.entries(data)) {
    if (v === undefined || v === null) delete data[k];
  }

  try {
    const res = await ps.submit({
      url: req.action,
      method: 'POST',
      data,
      autoHandleRedirect: false,
      autoHandleSessionExpire: false,
      headers: {
        'x-gpf-type': eng.getModels('global.edit') ? '1' : '0',
        'x-gpf-renderId': eng.getModels('global.frontDataLog')?.traceId || '',
      },
    });
    if (typeof res === 'string') {
      return {available: true, status: null, body: res};
    }
    return {
      available: true,
      status: null,
      body: res && typeof res === 'object' ? JSON.stringify(res) : '',
    };
  } catch (err) {
    if (err && err.response) {
      const r = err.response;
      const body = typeof r.data === 'string'
        ? r.data
        : JSON.stringify(r.data ?? '');
      return {available: true, status: Number(r.status) || 0, body};
    }
    if (err && typeof err === 'object' && !(err instanceof Error)) {
      return {
        available: true,
        status: 422,
        frontendValidation: true,
        body: JSON.stringify({
          models: {globalMessage: {type: 'error'}, formError: err},
        }),
      };
    }
    return {
      available: true,
      status: 0,
      body: '',
      error: err?.message || String(err),
    };
  }
}
"""


def declared_submit_schema(
    model: Mapping[str, Any], endpoint: str
) -> Mapping[str, Any]:
    schema = model.get('submitSchema')
    if isinstance(schema, Mapping) and schema.get('endpoint') == endpoint:
        return schema
    return {}


def parsed_quantity(value: Any) -> int | None:
    text = str(value).strip()
    if (
        type(value) in (str, int)
        and re.fullmatch(r'[0-9]{1,16}', text)
        and int(text) <= 2**53 - 1
    ):
        return int(text)
    return None


def native_price_quantity(
    price: Any,
    stock: Any,
    form_values: Mapping[str, Any],
    schema: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    values: dict[str, Any] = {}
    missing = []
    if 'price' in form_values or schema.get('price') is True:
        text = str(price).strip()
        if (
            type(price) in (str, int, float)
            and re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?', text)
            and text.strip('0.')
        ):
            values['price'] = text
        else:
            missing.append('一口价 (price)')
    if 'quantity' in form_values or schema.get('quantity') is True:
        quantity = parsed_quantity(stock)
        if quantity is None:
            missing.append('库存 (quantity)')
        else:
            values['quantity'] = quantity
    return values, missing


def merge_form_values(
    form_values: Mapping[str, Any],
    state: Mapping[str, Any],
    *,
    platform: str = 'taobao',
    sku_fields: Mapping[str, Any] | None = None,
    submit_schema: Mapping[str, Any] | None = None,
    square_pictures: Sequence[PictureUpload] = (),
    portrait_pictures: Sequence[PictureUpload] = (),
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Copy the defaults and fill existing or explicitly bound slots."""
    merged: dict[str, Any] = json.loads(
        json.dumps(dict(form_values), ensure_ascii=False)
    )
    applied: list[str] = []
    unsupported: list[str] = []
    schema = submit_schema or {}

    native_sku = isinstance(merged.get('saleProp'), Mapping) or any(
        isinstance(row, Mapping) and 'props' in row
        for row in merged.get('sku') or ()
    )
    for key in _WRITABLE_TOP:
        if key not in merged and not (
            key == 'title' and schema.get(key) is True
        ):
            continue
        if key in ('saleProp', 'sku'):
            if sku_fields is not None:
                continue
            value = state.get(key)
            if value:
                if key == 'saleProp' and isinstance(merged[key], Mapping):
                    value = _sale_prop_form(merged[key], value)
                elif key == 'sku':
                    value = _sku_form(
                        merged[key] or [], value, native=native_sku
                    )
                merged[key] = value
                applied.append(key)
            continue
        source_key = {
            'outerId': 'huoHao',
            'shopping_title': 'shortTitle',
        }.get(key, key)
        text = state.get(source_key)
        if key in ('subtitle', 'subTitle') and text is None:
            text = state.get('shortTitle')
        if key == 'title' or text is not None:
            merged[key] = text
            if text is not None:
                applied.append(key)

    if state.get('huoHao') and 'outerId' not in merged:
        unsupported.append('outerId')

    for key in ('customSaleProp', 'sku'):
        if sku_fields is not None and key in merged and key in sku_fields:
            merged[key] = sku_fields[key]
            applied.append(key)

    video_url, video_id = state.get('videoUrl'), state.get('videoId')
    if video_url or video_id is not None:
        before_video = len(applied)
        for key in ('video', 'videoInfo'):
            target = merged.get(key)
            if isinstance(target, MutableMapping):
                values = {
                    'url': video_url,
                    'videoUrl': video_url,
                    'videoId': video_id,
                }
                changes = {
                    k: v
                    for k, v in values.items()
                    if k in target and v is not None
                }
                if changes:
                    target.update(changes)
                    applied.append(key)
            elif isinstance(target, str) and video_url:
                merged[key] = video_url
                applied.append(key)
        for key, value in (('videoUrl', video_url), ('videoId', video_id)):
            if value is not None and key in merged:
                merged[key] = value
                applied.append(key)
        if len(applied) == before_video:
            unsupported.append('video')

    main_images = state.get('mainImage')
    images = _image_entries(
        square_pictures
        or (main_images if isinstance(main_images, list) else ())
    )
    if 'images' in merged and images:
        merged['images'] = images
        applied.append('images')
    group = merged.get('mainImagesGroup')
    if images and schema.get('mainImagesGroupImages') is True and group is None:
        group = {}
        merged['mainImagesGroup'] = group
    if (
        images
        and isinstance(group, MutableMapping)
        and ('images' in group or schema.get('mainImagesGroupImages') is True)
    ):
        group['images'] = images.copy()
        applied.append('mainImagesGroup.images')
    elif isinstance(group, list) and images:
        merged['mainImagesGroup'] = images.copy()
        applied.append('mainImagesGroup')

    desc_json = _description_json(state)
    if desc_json and desc_json != '[]':
        _set_path(merged, DESC_NATIVE_PATH, desc_json, applied)

    vertical = state.get('threeToFourImage')
    portraits = _image_entries(
        portrait_pictures or (vertical if isinstance(vertical, list) else ())
    )
    if portraits:
        before_portrait = len(applied)
        for key in ('verticalImage', 'threeToFourImage', 'threeToFourImages'):
            if key in merged or (
                key == 'threeToFourImages' and schema.get(key) is True
            ):
                merged[key] = portraits.copy()
                applied.append(key)
        if len(applied) == before_portrait:
            unsupported.append('threeToFourImage')

    weight = state.get('editWeight')
    if isinstance(weight, MutableMapping):
        for slot in ('deliverWeight', 'editWeight'):
            if slot in merged and isinstance(merged[slot], MutableMapping):
                for part in ('long', 'width', 'height', 'weight'):
                    if part in merged[slot] and weight.get(part) is not None:
                        merged[slot][part] = weight[part]
                        applied.append(f'{slot}.{part}')

    if platform == 'tmall' and 'tmDescription' not in merged and desc_json:
        unsupported.append('tmDescription')

    return merged, applied, unsupported


def validate_form_values(merged: Mapping[str, Any]) -> dict[str, Any]:
    """Refuse to POST a model whose required slots are still empty."""
    errors: list[dict[str, str]] = []
    title = merged.get('title')
    if not isinstance(title, str) or not title.strip():
        errors.append({'code': 'title_missing', 'path': 'title'})
    props = merged.get('saleProp')
    custom_props = merged.get('customSaleProp')
    custom = (
        isinstance(custom_props, list)
        and len(custom_props) == 1
        and isinstance(custom_props[0], Mapping)
        and custom_props[0].get('uiType') == 'skuUniqueTitle'
        and bool(custom_props[0].get('items'))
    )
    if (not isinstance(props, (list, Mapping)) or not props) and not custom:
        errors.append({'code': 'sale_prop_missing', 'path': 'saleProp'})
    skus = merged.get('sku')
    if not isinstance(skus, list) or not skus:
        errors.append({'code': 'sku_missing', 'path': 'sku'})
    elif (isinstance(props, Mapping) or custom) and any(
        not isinstance(row, Mapping)
        or not row.get('props')
        or row.get('skuPrice') is None
        or row.get('skuStock') is None
        for row in skus
    ):
        errors.append({'code': 'sku_incomplete', 'path': 'sku'})
    return {'ok': not errors, 'errors': errors}


def build_json_body(form_values: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(form_values), ensure_ascii=False, separators=(',', ':')
    )
