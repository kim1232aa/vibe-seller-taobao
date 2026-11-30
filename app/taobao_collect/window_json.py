"""Fill a collected detail from ``window.Json`` and level-4 DOM fallback.

This is the channel-2 collector's four-level detail-image fallback, ported:

1. ``formValues.desc`` — PC detail HTML (authoritative order);
2. ``descRepublicOfSell.descPageCommitParam.templateContent`` — each image
   component carries its own ``picMeta`` width/height;
3. ``formValues.wirelessDesc`` — only when the first two yielded nothing;
4. DOM fallback (recursive ``shadowRoot`` + same-origin ``iframe`` scan,
   four image sources, three-level size reading with 3-concurrent 6 s decode
   timeout, and ``< 40px`` icon filter) when levels 1-3 yielded nothing.

Nothing is overwritten: images already present from ICE / apiStack win.
"""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from app.taobao_collect import detail, regexes

_MIN_ICON_PX = 40
_IMAGE_EXT_RE = re.compile(r'\.(?:jpe?g|png|webp)(?:_|\.|\?|$)', re.IGNORECASE)
_BG_URL_RE = re.compile(r"""^url\(\s*['"]?(.*?)['"]?\s*\)$""", re.IGNORECASE)

WINDOW_JSON_JS = r"""
() => {
  const out = {found: false, html: '', picMeta: [], wireless: []};
  const root = window.Json || window.__INITIAL_STATE__ || window.__DATA__;
  const models = root && root.models ? root.models : null;
  const fv = models && models.formValues ? models.formValues : null;
  if (!fv) return out;
  out.found = true;
  if (typeof fv.desc === 'string') out.html = fv.desc;
  const unwrapBg = (raw) => {
    const s = String(raw || '').trim();
    const m = s.match(/^url\(\s*['"]?(.*?)['"]?\s*\)$/i);
    return m ? m[1] : s;
  };
  const ed = fv.descRepublicOfSell;
  const tc =
    ed && ed.descPageCommitParam && ed.descPageCommitParam.templateContent;
  if (tc) {
    try {
      const model = JSON.parse(tc);
      const groups = (model && model.groups) || [];
      for (let g = 0; g < groups.length; g++) {
        const comps = groups[g].components || [];
        for (let c = 0; c < comps.length; c++) {
          const meta = comps[c].picMeta || {};
          const style = comps[c].boxStyle || {};
          const url = unwrapBg(style['background-image']) || meta.url || '';
          if (url) {
            out.picMeta.push({
              url: url,
              width: Number(meta.width) || 0,
              height: Number(meta.height) || 0,
            });
          }
        }
      }
    } catch (error) {
      out.picMeta = [];
    }
  }
  let wl = fv.wirelessDesc;
  if (typeof wl === 'string') {
    try { wl = JSON.parse(wl); } catch (error) { wl = null; }
  }
  if (Array.isArray(wl)) {
    for (let i = 0; i < wl.length; i++) {
      if (wl[i] && wl[i].value) out.wireless.push(wl[i].value);
    }
  }
  return out;
}
"""

DOM_FALLBACK_JS = r"""
async () => {
  const looksLikeImage = (src) => {
    const s = String(src || '').trim();
    if (!s || s.indexOf('data:') === 0) return false;
    const lower = s.toLowerCase();
    if (lower.indexOf('alicdn.com') >= 0) return true;
    if (lower.indexOf('tbcdn.cn') >= 0) return true;
    if (lower.indexOf('taobaocdn') >= 0) return true;
    return /\.(jpe?g|png|webp)(_|\.|\?|$)/i.test(s);
  };
  const srcsetUrls = (raw) => {
    if (!raw || typeof raw !== 'string') return [];
    return raw.split(',').map((part) => part.trim().split(/\s+/)[0]).filter(Boolean);
  };
  const bgUrls = (cssText) => {
    const out = [];
    if (!cssText || cssText === 'none') return out;
    const re = /url\(\s*['"]?([^'")]+)['"]?\s*\)/gi;
    let m;
    while ((m = re.exec(String(cssText))) !== null) {
      if (m[1]) out.push(m[1]);
    }
    return out;
  };
  const roots = () => {
    const list = [];
    const seen = new Set();
    const walk = (rootNode) => {
      if (!rootNode || seen.has(rootNode)) return;
      seen.add(rootNode);
      list.push(rootNode);
      const els = rootNode.querySelectorAll ? rootNode.querySelectorAll('*') : [];
      for (let i = 0; i < els.length; i++) {
        const el = els[i];
        if (el.shadowRoot) walk(el.shadowRoot);
        if (el.tagName === 'IFRAME') {
          try {
            const doc = el.contentDocument || (el.contentWindow && el.contentWindow.document);
            if (doc) walk(doc);
          } catch (e) {}
        }
      }
    };
    walk(document);
    return list;
  };
  const extractUrls = (el) => {
    let cand = [];
    if (el.tagName === 'IMG') {
      cand.push(el.currentSrc, el.src, el.getAttribute('src'));
    }
    cand.push(
      el.getAttribute && el.getAttribute('data-src'),
      el.getAttribute && el.getAttribute('data-original'),
      el.getAttribute && el.getAttribute('data-ks-lazyload'),
      el.getAttribute && el.getAttribute('data-lazy-src'),
    );
    cand = cand.concat(
      srcsetUrls(
        (el.getAttribute && (el.getAttribute('srcset') || el.getAttribute('data-srcset'))) || ''
      )
    );
    if (el.style && el.style.backgroundImage) {
      cand = cand.concat(bgUrls(el.style.backgroundImage));
    }
    try {
      const cs = window.getComputedStyle ? getComputedStyle(el) : null;
      if (cs && cs.backgroundImage) cand = cand.concat(bgUrls(cs.backgroundImage));
    } catch (e) {}
    if (el.attributes) {
      for (let a = 0; a < el.attributes.length; a++) {
        const attr = el.attributes[a];
        if (attr && attr.name && attr.name.indexOf('data-') === 0 && attr.value) {
          cand.push(attr.value);
        }
      }
    }
    return cand.filter((u) => looksLikeImage(u));
  };
  const scan = (scopeNode) => {
    const found = [];
    if (!scopeNode || !scopeNode.querySelectorAll) return found;
    const els = scopeNode.querySelectorAll('*');
    for (let i = 0; i < els.length; i++) {
      const el = els[i];
      const urls = extractUrls(el);
      if (!urls.length) continue;
      let rect = { width: 0, height: 0 };
      try {
        if (el.getBoundingClientRect) rect = el.getBoundingClientRect();
      } catch (e) {}
      const nw = Number(el.naturalWidth || 0);
      const nh = Number(el.naturalHeight || 0);
      const boxW = Math.round(Number(rect.width || 0));
      const boxH = Math.round(Number(rect.height || 0));
      const iw = nw > 2 ? nw : boxW;
      const ih = nh > 2 ? nh : boxH;
      for (let u = 0; u < urls.length; u++) {
        found.push({ src: String(urls[u]).trim(), w: iw, h: ih });
      }
    }
    return found;
  };
  const rs = roots();
  let raw = [];
  const detailSelectors = [
    '#description',
    '[class*="descV8"]',
    '[class*="imageTextInfo"]',
    '[class*="desc-root"]',
    '#J_DivItemDesc',
    '[class*="detail-desc"]',
  ];
  for (let r = 0; r < rs.length && !raw.length; r++) {
    for (let s = 0; s < detailSelectors.length && !raw.length; s++) {
      try {
        const box = rs[r].querySelector(detailSelectors[s]);
        if (box) {
          const hits = scan(box);
          if (hits.length) raw = hits;
        }
      } catch (e) {}
    }
  }
  if (!raw.length) {
    for (let r = 0; r < rs.length && !raw.length; r++) {
      const btns = rs[r].querySelectorAll ? rs[r].querySelectorAll('button, a, span') : [];
      for (let b = 0; b < btns.length && !raw.length; b++) {
        const txt = String(btns[b].textContent || '').trim();
        if (txt === '清空') {
          let node = btns[b];
          for (let up = 0; up < 8 && node; up++) {
            node = node.parentElement;
            if (node) {
              const hits = scan(node);
              if (hits.length) { raw = hits; break; }
            }
          }
        }
      }
    }
  }
  if (!raw.length) {
    for (let r2 = 0; r2 < rs.length; r2++) {
      raw = raw.concat(scan(rs[r2]));
    }
  }
  const dedup = [];
  const seenUrls = new Set();
  for (let i = 0; i < raw.length; i++) {
    const it = raw[i];
    if (!it.src || seenUrls.has(it.src)) continue;
    seenUrls.add(it.src);
    dedup.push(it);
  }
  const probeSize = (url) => new Promise((resolve) => {
    if (typeof Image === 'undefined') { resolve({ w: 0, h: 0 }); return; }
    const im = new Image();
    let settled = false;
    const done = (bw, bh) => {
      if (settled) return;
      settled = true;
      resolve({ w: bw, h: bh });
    };
    im.onload = () => done(im.naturalWidth || 0, im.naturalHeight || 0);
    im.onerror = () => done(0, 0);
    setTimeout(() => done(0, 0), 6000);
    im.src = url;
  });
  const runLimited = async (items, limit, worker) => {
    let idx = 0;
    const runners = [];
    for (let c = 0; c < Math.min(limit, items.length); c++) {
      runners.push((async () => {
        while (idx < items.length) {
          const cur = items[idx++];
          await worker(cur);
        }
      })());
    }
    await Promise.all(runners);
  };
  const need = dedup.filter((it) => !(it.w > 0 && it.h > 0));
  if (need.length) {
    await runLimited(need, 3, async (it) => {
      const dim = await probeSize(it.src);
      if (dim.w > 0 && dim.h > 0) {
        it.w = dim.w;
        it.h = dim.h;
      }
    });
  }
  const kept = [];
  let dropped = 0;
  for (let i = 0; i < dedup.length; i++) {
    const item = dedup[i];
    const known = item.w > 0 && item.h > 0;
    if (known && item.w < 40 && item.h < 40) {
      dropped += 1;
      continue;
    }
    kept.push(item);
  }
  return {
    found: kept.length > 0,
    source: 'dom_fallback',
    images: kept,
    dropped: dropped,
    diag: { source: 'dom_fallback', roots: rs.length, raw: raw.length, dropped: dropped },
  };
}
"""


def looks_like_image_url(src: Any) -> bool:
    """Port of channel-2 ``looksLikeImage`` URL predicate (§4.3)."""
    if not isinstance(src, str):
        return False
    text = src.strip()
    if not text or text.lower().startswith('data:'):
        return False
    if regexes.looks_like_image(text) or 'tbcdn.cn' in text.lower():
        return True
    return bool(_IMAGE_EXT_RE.search(text))


def _unwrap_bg_url(raw: str) -> str:
    match = _BG_URL_RE.match(raw.strip())
    return match.group(1).strip() if match else raw.strip()


def _clean(urls: Any) -> list[str]:
    out: list[str] = []
    for raw in urls if isinstance(urls, list) else ():
        if not isinstance(raw, str) or not raw:
            continue
        unwrapped = _unwrap_bg_url(raw)
        cleaned = detail.strip_cdn_suffix(unwrapped)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def filter_image_candidates(
    entries: Any, *, min_size: int = _MIN_ICON_PX
) -> tuple[list[str], list[dict[str, Any]], int]:
    """Filter image candidates by URL shape and ``< 40px`` icon threshold."""
    if not isinstance(entries, (list, tuple)):
        return [], [], 0
    urls: list[str] = []
    kept_meta: list[dict[str, Any]] = []
    dropped = 0
    for item in entries:
        if isinstance(item, Mapping):
            raw_url = str(item.get('src') or item.get('url') or '').strip()
            w = int(item.get('w') or item.get('width') or 0)
            h = int(item.get('h') or item.get('height') or 0)
        elif isinstance(item, str):
            raw_url, w, h = item.strip(), 0, 0
        else:
            continue
        if not raw_url:
            continue
        raw_url = _unwrap_bg_url(raw_url)
        if not looks_like_image_url(raw_url):
            dropped += 1
            continue
        if w > 0 and h > 0 and w < min_size and h < min_size:
            dropped += 1
            continue
        cleaned = detail.strip_cdn_suffix(raw_url)
        if cleaned and cleaned not in urls:
            urls.append(cleaned)
            kept_meta.append({'url': cleaned, 'width': w, 'height': h})
    return urls, kept_meta, dropped


def _desc_images_from_html(html: str) -> list[str]:
    if not html:
        return []
    found = [match.group(1) for match in regexes.HTML_IMG_SRC_RE.finditer(html)]
    return _clean(found)


def merge_window_json(data: Mapping[str, Any], window: Any) -> dict[str, Any]:
    """Return a copy of ``data`` with missing detail images filled in."""
    merged = dict(data)
    if not isinstance(window, Mapping) or not window.get('found'):
        return merged
    desc = merged.get('desc')
    desc = dict(desc) if isinstance(desc, Mapping) else {}
    if desc.get('images'):
        return merged

    images = _desc_images_from_html(str(window.get('html') or ''))
    pic_meta = window.get('picMeta') or []
    filtered_meta: list[dict[str, Any]] = []
    if pic_meta:
        meta_urls, filtered_meta, _ = filter_image_candidates(pic_meta)
        if not images:
            images = meta_urls
    if not images:
        images = _clean(window.get('wireless'))
    if not images:
        return merged

    desc['images'] = images
    if filtered_meta:
        desc['pic_meta'] = filtered_meta
    desc.setdefault('source', 'window_json')
    merged['desc'] = desc
    return merged


def merge_dom_fallback(data: Mapping[str, Any], dom: Any) -> dict[str, Any]:
    """Apply level-4 DOM fallback images only when ``desc.images`` is empty."""
    merged = dict(data)
    if not isinstance(dom, Mapping):
        return merged
    if (
        dom.get('source') != 'dom_fallback'
        and 'dropped' not in dom
        and not dom.get('found')
    ):
        return merged
    raw_imgs = dom.get('images')
    if not isinstance(raw_imgs, list) or not raw_imgs:
        return merged
    desc = merged.get('desc')
    desc = dict(desc) if isinstance(desc, Mapping) else {}
    if desc.get('images'):
        return merged

    urls, kept_meta, dropped = filter_image_candidates(raw_imgs)
    if not urls:
        return merged
    desc['images'] = urls
    desc['dom_meta'] = kept_meta
    desc['dropped_icons'] = int(dom.get('dropped') or 0) + dropped
    desc.setdefault('source', 'dom_fallback')
    merged['desc'] = desc
    return merged


async def _eval_js(page: Any, expr: str) -> Any:
    evaluate = getattr(page, 'evaluate', None)
    if not callable(evaluate):
        return None
    try:
        raw = evaluate(expr)
    except Exception:
        return None
    if hasattr(raw, '__await__'):
        try:
            return await raw
        except Exception:
            return None
    return raw


async def enrich(page: Any, data: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate levels 1-3 ``window.Json`` then level-4 DOM fallback."""
    merged = dict(data)
    desc = merged.get('desc')
    if isinstance(desc, Mapping) and desc.get('images'):
        return merged

    raw = await _eval_js(page, WINDOW_JSON_JS)
    merged = merge_window_json(merged, raw)
    desc_after = merged.get('desc')
    if isinstance(desc_after, Mapping) and desc_after.get('images'):
        return merged

    dom_raw = await _eval_js(page, DOM_FALLBACK_JS)
    return merge_dom_fallback(merged, dom_raw)
