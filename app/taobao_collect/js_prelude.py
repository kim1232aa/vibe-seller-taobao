"""Browser JS expression builders ported from upstream ``lib/rpa.mjs``.

These helpers build self-contained, read/interact DOM expressions evaluated
inside the target page via CDP ``Runtime.evaluate``. They never perform
credential autofill, captcha dragging, or anti-bot bypassing.
"""

from __future__ import annotations

import json
from typing import Any

PAGE_PRELUDE = r"""(() => {
  const norm = (v) => String(v == null ? '' : v);
  const list = (t) => (Array.isArray(t) ? t : (t ? [t] : []));
  const nthOf = (t) => (Number.isInteger(t && t.nth) ? t.nth : 0);
  const cleanWant = (v) => {
    let t = String(v == null ? '' : v).trim();
    if (t.charAt(0) === '$') t = t.slice(1).trim();
    return t;
  };
  function stripBarePseudo(css) {
    let out = css;
    for (const bare of [':is', ':has', ':not']) {
      let idx = out.indexOf(bare);
      while (idx !== -1) {
        if (out.charAt(idx + bare.length) === '(') {
          idx = out.indexOf(bare, idx + bare.length);
          continue;
        }
        out = out.slice(0, idx) + out.slice(idx + bare.length);
        idx = out.indexOf(bare, idx);
      }
    }
    return out;
  }
  function cleanXPath(value) {
    let out = String(value == null ? '' : value);
    out = out.replace(/'\$([^']*)'/g, "'$1'");
    out = out.replace(/"\$([^"]*)"/g, '"$1"');
    return out;
  }
  function splitPseudo(value) {
    let css = String(value || '');
    const texts = [];
    css = css.replace(
      /:(text-is|has-text|contains)\(\s*(?:"([^"]*)"|'([^']*)')\s*\)/g,
      function (m, kind, dq, sq) {
        texts.push(cleanWant(dq != null ? dq : sq));
        return '';
      }
    );
    const needVisible = /:visible/.test(css);
    css = css.replace(/:visible/g, '');
    css = css.replace(/:(?:is|has|not)\(\s*\)/g, '');
    css = stripBarePseudo(css);
    css = css.replace(/\(\s*,?\s*\)/g, '');
    css = stripBarePseudo(css);
    return { css: css.trim(), texts: texts.filter(Boolean), needVisible };
  }
  function visible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) return false;
    return true;
  }
  function selectNodes(root, t) {
    const value = norm(t && t.value);
    const p = splitPseudo(value);
    const doc0 = root || document;
    let nodes = [];
    let cssInvalid = !p.css;
    try { nodes = Array.from(doc0.querySelectorAll(p.css)); } catch (e) { nodes = []; cssInvalid = true; }
    if (nodes.length && p.texts.length) {
      nodes = nodes.filter(function (el) {
        const ss = String((el && el.textContent) || '').trim();
        return p.texts.some(function (w) { return ss === w || ss.indexOf(w) !== -1; });
      });
    }
    if (p.needVisible) nodes = nodes.filter(visible);
    if (nodes.length === 0 && p.texts.length && cssInvalid) {
      const all = Array.from(doc0.querySelectorAll('*'));
      nodes = all.filter(function (el) {
        const ss = String((el && el.textContent) || '').trim();
        return visible(el) && p.texts.some(function (w) { return ss === w || ss.indexOf(w) !== -1; });
      });
    }
    if (nodes.length && p.texts.length) {
      const exact = nodes.filter(function (el) {
        const ss = String((el && el.textContent) || '').trim();
        return p.texts.some(function (w) { return ss === w; });
      });
      if (exact.length) nodes = exact;
    }
    return nodes;
  }
  function queryIn(doc, t) {
    const by = norm(t && t.by).toLowerCase() || 'css';
    const value = norm(t && t.value);
    if (!value) return null;
    try {
      if (by === 'xpath') {
        const r = doc.evaluate(cleanXPath(value), doc, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        return r.snapshotItem(nthOf(t));
      }
      if (by === 'id') return doc.getElementById(value);
      if (by === 'text') {
        const want = value.trim();
        const rootEl = doc.body || doc.documentElement;
        const all = rootEl ? rootEl.querySelectorAll('*') : [];
        let seen = 0;
        for (const el of all) {
          if (el.children.length === 0 && (el.textContent || '').trim() === want) {
            if (seen === nthOf(t)) return el;
            seen += 1;
          }
        }
        return null;
      }
      return selectNodes(doc, t)[nthOf(t)] || null;
    } catch (e) { return null; }
  }
  function queryOne(t) {
    return queryIn(document, t);
  }
  function scopedDoc(frameSpec) {
    if (!frameSpec) return { doc: document };
    try {
      let fe = null;
      for (const cand of list(frameSpec)) {
        fe = queryOne(cand);
        if (fe) break;
      }
      if (!fe) return { absent: true };
      const doc = fe.contentDocument || (fe.contentWindow && fe.contentWindow.document);
      return doc ? { doc } : { blocked: true };
    } catch (e) { return { blocked: true }; }
  }
  function find(target, frameSpec) {
    const scope = scopedDoc(frameSpec);
    if (scope.blocked) return { blocked: true };
    if (scope.absent) return { el: null };
    for (const t of list(target)) {
      const el = queryIn(scope.doc, t);
      if (el) return { el };
    }
    return { el: null };
  }
  window.__rpa = {
    find,
    visible,
    queryOne,
    selectNodes,
    splitPseudo,
    scopedDoc,
    cleanXPath,
  };
  return true;
})()"""

AUTO_DOWNLOAD_MENU_EXPR = r"""(() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) return false;
    const st = getComputedStyle(el);
    return st.visibility !== 'hidden' && st.display !== 'none' && Number(st.opacity || 1) > 0.1;
  };
  const norm = (s) => String(s || '').split(' ').join('').trim();
  const isDownloadText = (s) => (
    s.indexOf('下载当前') >= 0 || s.indexOf('下载明细') >= 0
    || s.indexOf('下载全部') >= 0 || s.indexOf('确定导出') >= 0
  );
  const items = [];
  for (const c of Array.from(document.querySelectorAll('[class*=dropdown], [role=menu], [class*=menu]'))) {
    if (!vis(c)) continue;
    for (const it of Array.from(c.querySelectorAll('li, [role=menuitem], button, a, div[class*=item]'))) {
      if (vis(it)) items.push(it);
    }
  }
  const hit = items.find((it) => isDownloadText(norm(it.innerText || it.textContent)));
  if (hit) {
    hit.scrollIntoView({ block: 'center' });
    hit.click();
    return { ok: true, clicked: true, phase: 'item', text: norm(hit.innerText || hit.textContent).slice(0, 24), count: items.length };
  }
  const trig = Array.from(document.querySelectorAll('button, div[class*=dropdown-trigger], [role=button], span[class*=btn]'))
    .find((el) => {
      const s = norm(el.innerText || el.textContent);
      return vis(el) && s.length <= 16 && (s.indexOf('下载明细') >= 0 || s.indexOf('下载数据') >= 0 || s.indexOf('导出数据') >= 0);
    });
  if (trig) {
    trig.scrollIntoView({ block: 'center' });
    trig.click();
    return { ok: true, clicked: false, phase: 'trigger', text: norm(trig.innerText || trig.textContent).slice(0, 24) };
  }
  return { ok: true, clicked: false, phase: 'none' };
})()"""


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def expr_exists(target: Any, frame: Any = None) -> str:
    """Build expression checking *target* existence, visibility, disabled."""
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  const el = hit.el;\n'
        '  const disabled = Boolean(el && (el.disabled '
        "|| (el.hasAttribute && el.hasAttribute('disabled')) "
        "|| (el.getAttribute && el.getAttribute('aria-disabled') === 'true') "
        "|| (typeof el.className === 'string' "
        '&& /(?:^|[\\s_-])disabled(?:$|[\\s_-])/i.test(el.className))));\n'
        '  return { found: Boolean(el), '
        'visible: window.__rpa.visible(el), disabled };\n'
        '})()'
    )


def expr_rect(target: Any, frame: Any = None) -> str:
    """Build expression returning center coordinates of *target*."""
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  if (!hit.el) return { found: false };\n'
        '  try { hit.el.scrollIntoView('
        "{ block: 'center', inline: 'center' }); } catch (e) {}\n"
        '  const r = hit.el.getBoundingClientRect();\n'
        '  if (!(r.width > 0 && r.height > 0)) return { found: true, '
        'visible: false, x: 0, y: 0, w: Math.round(r.width), '
        'h: Math.round(r.height) };\n'
        '  return { found: true, visible: true, '
        'x: Math.round(r.left + r.width / 2), '
        'y: Math.round(r.top + r.height / 2), '
        'w: Math.round(r.width), h: Math.round(r.height) };\n'
        '})()'
    )


def expr_click(target: Any, frame: Any = None) -> str:
    """Build expression clicking *target* via DOM click."""
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  if (!hit.el) return { found: false };\n'
        '  try { hit.el.scrollIntoView('
        "{ block: 'center', inline: 'center' }); } catch (e) {}\n"
        '  try { hit.el.click(); } catch (e) { '
        'return { found: true, clicked: false, '
        'error: String((e && e.message) || e) }; }\n'
        '  return { found: true, clicked: true };\n'
        '})()'
    )


def expr_text(
    target: Any,
    *,
    mode: str = 'textContent',
    trim: bool = True,
    frame: Any = None,
) -> str:
    """Build expression reading text/value/html from *target*."""
    mode_json = _j(str(mode or 'textContent'))
    trim_js = 'false' if trim is False else 'true'
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  if (!hit.el) return { found: false };\n'
        f'  const m = {mode_json};\n'
        "  let text = m === 'value' ? String(hit.el.value == null ? '' : hit.el.value)\n"
        "    : m === 'innerHTML' ? String(hit.el.innerHTML == null ? '' : hit.el.innerHTML)\n"
        "    : m === 'innerText' ? String(hit.el.innerText == null ? (hit.el.textContent == null ? '' : hit.el.textContent) : hit.el.innerText)\n"
        "    : String(hit.el.textContent == null ? '' : hit.el.textContent);\n"
        f'  if ({trim_js}) text = text.trim();\n'
        '  return { found: true, text };\n'
        '})()'
    )


def expr_user(expression: str) -> str:
    """Wrap an arbitrary recipe ``evaluate`` expression in try/catch."""
    body = str(expression or 'return null;')
    return (
        '(() => { try { '
        f'const v = (function(){{ {body} }})(); '
        'return { ok: true, value: v === undefined ? null : v }; '
        '} catch (e) { '
        'return { ok: false, error: String((e && e.message) || e) }; '
        '} })()'
    )


def fetch_file_expression(url: str) -> str:
    """Build same-origin XHR expression returning hex bytes for ``fetchFile``."""
    target_json = _j(str(url or ''))
    return (
        '(() => {\n  try {\n'
        '    const xhr = new XMLHttpRequest();\n'
        f"    xhr.open('GET', {target_json}, false);\n"
        '    xhr.withCredentials = true;\n'
        "    xhr.overrideMimeType('text/plain; charset=x-user-defined');\n"
        '    xhr.send(null);\n'
        '    const status = Number(xhr.status || 0);\n'
        "    const ct = String(xhr.getResponseHeader('content-type') || '');\n"
        "    const cd = String(xhr.getResponseHeader('content-disposition') || '');\n"
        '    if (status < 200 || status >= 300) '
        "return { ok: false, status, contentType: ct, error: '取文件失败：HTTP ' + status };\n"
        "    const raw = String(xhr.responseText || '');\n"
        '    if (!raw) '
        "return { ok: false, status, contentType: ct, error: '取文件失败：响应为空' };\n"
        "    let hex = '';\n"
        '    for (let i = 0; i < raw.length; i += 1) {\n'
        '      const code = raw.charCodeAt(i) & 0xff;\n'
        "      hex += (code < 16 ? '0' : '') + code.toString(16);\n"
        '    }\n'
        '    return { ok: true, status, contentType: ct, filename: cd, '
        'bytes: raw.length, hex };\n'
        '  } catch (e) {\n'
        "    return { ok: false, status: 0, error: '取文件失败：' + "
        'String((e && e.message) || e) };\n'
        '  }\n})()'
    )


def expr_scroll(
    target: Any = None, frame: Any = None, *, to_bottom: bool = False
) -> str:
    """Build expression scrolling *target* into view or scrolling to bottom."""
    if to_bottom:
        return (
            '(() => { try { '
            'window.scrollTo(0, document.body ? document.body.scrollHeight : 0); '
            'return { ok: true }; '
            '} catch (e) { '
            'return { ok: false, error: String((e && e.message) || e) }; '
            '} })()'
        )
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  if (!hit.el) return { found: false };\n'
        '  try { hit.el.scrollIntoView('
        "{ block: 'center', inline: 'center' }); } catch (e) {}\n"
        '  return { found: true };\n'
        '})()'
    )


def expr_type(target: Any, text: Any, frame: Any = None) -> str:
    """Build expression setting input/textarea value via native setter."""
    text_json = _j('' if text is None else str(text))
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  if (!hit.el) return { found: false };\n'
        '  const el = hit.el;\n'
        f'  const value = {text_json};\n'
        '  try {\n'
        "    const proto = (typeof HTMLTextAreaElement !== 'undefined' "
        '&& el instanceof HTMLTextAreaElement) ? HTMLTextAreaElement.prototype '
        ': HTMLInputElement.prototype;\n'
        "    const setter = Object.getOwnPropertyDescriptor(proto, 'value');\n"
        '    el.focus();\n'
        '    if (setter && setter.set) setter.set.call(el, value); '
        'else el.value = value;\n'
        "    el.dispatchEvent(new Event('input', { bubbles: true }));\n"
        "    el.dispatchEvent(new Event('change', { bubbles: true }));\n"
        '    return { found: true, value: el.value };\n'
        '  } catch (e) { '
        'return { ok: false, found: true, '
        'error: String((e && e.message) || e) }; }\n'
        '})()'
    )


def expr_hover(target: Any, frame: Any = None) -> str:
    """Build expression dispatching mouseover/mouseenter on *target*."""
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  if (!hit.el) return { found: false };\n'
        "  try { hit.el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true })); "
        "hit.el.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true })); } "
        'catch (e) {}\n'
        '  return { found: true };\n'
        '})()'
    )


def expr_attribute(target: Any, name: str, frame: Any = None) -> str:
    """Build expression reading an element attribute."""
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        '  if (!hit.el) return { found: false };\n'
        f'  return {{ found: true, value: hit.el.getAttribute({_j(str(name or ""))}) }};\n'
        '})()'
    )


def expr_read_value(target: Any, frame: Any = None) -> str:
    """Build expression reading input/element value."""
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        f'  const hit = window.__rpa.find({_j(target)}, {_j(frame)});\n'
        '  if (hit.blocked) return { blocked: true };\n'
        "  if (!hit.el) return { found: false, text: '' };\n"
        '  const el = hit.el;\n'
        "  const own = el.value !== undefined && el.value !== null ? String(el.value) : '';\n"
        "  const attr = el.getAttribute && (el.getAttribute('value') || el.getAttribute('data-value') || '') || '';\n"
        '  return { found: true, text: own || attr };\n'
        '})()'
    )


def expr_query_all(
    target: Any = None,
    *,
    container_selector: str | None = None,
    fields: dict[str, Any] | None = None,
    limit: int = 2000,
    frame: Any = None,
) -> str:
    """Build expression querying all matching nodes and optional field specs."""
    cap = limit if isinstance(limit, int) and limit > 0 else 2000
    frame_json = _j(frame)
    if container_selector or fields:
        sel_json = _j(str(container_selector or ''))
        fields_json = _j(fields or {})
        return (
            f'{PAGE_PRELUDE};(() => {{\n'
            '  try {\n'
            f'    const scope = window.__rpa.scopedDoc({frame_json});\n'
            '    if (scope.blocked) return { ok: false, blocked: true };\n'
            '    if (scope.absent) return { ok: true, items: [] };\n'
            '    const doc = scope.doc;\n'
            f'    const cap = {cap};\n'
            f'    const nodes = Array.from(doc.querySelectorAll({sel_json})).slice(0, cap);\n'
            f'    const spec = {fields_json};\n'
            '    const items = nodes.map((node) => {\n'
            '      if (!spec || typeof spec !== "object" || !Object.keys(spec).length) {\n'
            '        return { text: String(node.textContent == null ? "" : node.textContent).trim() };\n'
            '      }\n'
            '      const row = {};\n'
            '      for (const [k, f] of Object.entries(spec)) {\n'
            '        const el = f && f.childSelector ? node.querySelector(String(f.childSelector)) : node;\n'
            '        if (!el) { row[k] = null; continue; }\n'
            '        if (f && f.attr) { row[k] = el.getAttribute(String(f.attr)); continue; }\n'
            '        let t = String(el.textContent == null ? "" : el.textContent);\n'
            '        if (!f || f.trim !== false) t = t.trim();\n'
            '        row[k] = t;\n'
            '      }\n'
            '      return row;\n'
            '    });\n'
            '    return { ok: true, items };\n'
            '  } catch (e) {\n'
            '    return { ok: false, error: String((e && e.message) || e) };\n'
            '  }\n'
            '})()'
        )
    first = target[0] if isinstance(target, list) and target else (target or {})
    by = str(first.get('by') or 'css').lower()
    value = str(first.get('value') or '')
    return (
        f'{PAGE_PRELUDE};(() => {{\n'
        '  try {\n'
        f'    const scope = window.__rpa.scopedDoc({frame_json});\n'
        '    if (scope.blocked) return { ok: false, blocked: true };\n'
        '    if (scope.absent) return { ok: true, items: [] };\n'
        '    const doc = scope.doc;\n'
        f'    const by = {_j(by)};\n'
        f'    const value = {_j(value)};\n'
        f'    const cap = {cap};\n'
        '    let nodes = [];\n'
        "    if (by === 'xpath') {\n"
        '      const r = doc.evaluate(window.__rpa.cleanXPath(value), doc, null, '
        'XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);\n'
        '      for (let i = 0; i < r.snapshotLength && i < cap; i += 1) {\n'
        '        const el = r.snapshotItem(i);\n'
        '        if (el) nodes.push(el);\n'
        '      }\n'
        '    } else {\n'
        '      nodes = window.__rpa.selectNodes(doc, { by, value }).slice(0, cap);\n'
        '    }\n'
        '    return { ok: true, items: nodes.map((el) => ({ '
        "text: String(el.textContent == null ? '' : el.textContent).trim() })) };\n"
        '  } catch (e) {\n'
        '    return { ok: false, error: String((e && e.message) || e) };\n'
        '  }\n'
        '})()'
    )
