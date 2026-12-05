"""Page-side PDD spider-font glyph decode.

Ported from upstream ``lib/rpa.mjs`` ``FONT_DECODE_EXPR_FN``. Some shop
pages render digits as private-use characters (U+E000–U+F8FF) whose
glyphs come from a dynamically injected web font; code points are
re-shuffled every session, so they can only be restored by matching
shapes. The expression draws each code point onto a canvas with the
page font, normalizes it to a 32x48 bitmap, and compares it against
0-9 (and common symbols) drawn with a normal font using IoU.

The injected script is read-only: it never reads page data, cookies,
or storage, and never persists anything.
"""

from __future__ import annotations

from collections.abc import Sequence
import json

# Verbatim port of upstream FONT_DECODE_EXPR_FN (rpa.mjs:98-245). Keep the
# algorithm unchanged: family fallback list, 32x48 normalization, IoU
# thresholds, symbol-vs-digit split, and one-digit-one-codepoint conflict
# invalidation. Do not invent a different matcher here.
FONT_DECODE_EXPR_FN = r"""(function (codes, opts) {
  const o = opts || {};
  const FAMILY_FALLBACK = ['spider-font', 'PDD-spider-font', 'pdd-spider-font'];
  const W = 32, H = 48, SIZE = 64;
  const norm = (v) => String(v == null ? '' : v);
  function family() {
    const declared = o.family ? [o.family] : [];
    const stack = (getComputedStyle(document.body || document.documentElement).fontFamily || '')
      .split(',').map((s) => s.trim().replace(/['"]/g, '')).filter(Boolean);
    const known = [];
    try {
      document.fonts.forEach((f) => { if (f && f.family) known.push(String(f.family)); });
    } catch (e) { /* ignore */ }
    return declared.concat(FAMILY_FALLBACK, known, stack);
  }
  function draw(ch, fam) {
    const cv = document.createElement('canvas');
    cv.width = SIZE * 2; cv.height = Math.round(SIZE * 1.8);
    const ctx = cv.getContext('2d');
    if (!ctx) return null;
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, cv.width, cv.height);
    ctx.fillStyle = '#000';
    ctx.font = SIZE + 'px ' + JSON.stringify(fam) + ', sans-serif';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText(ch, 4, SIZE);
    const data = ctx.getImageData(0, 0, cv.width, cv.height).data;
    let minX = cv.width, minY = cv.height, maxX = -1, maxY = -1;
    const on = new Uint8Array(cv.width * cv.height);
    for (let y = 0; y < cv.height; y += 1) {
      for (let x = 0; x < cv.width; x += 1) {
        const idx = y * cv.width + x;
        const v = data[idx * 4];
        if (v < 128) {
          on[idx] = 1;
          if (x < minX) minX = x;
          if (y < minY) minY = y;
          if (x > maxX) maxX = x;
          if (y > maxY) maxY = y;
        }
      }
    }
    if (maxX < 0) return null;
    const bw = maxX - minX + 1, bh = maxY - minY + 1;
    let bits = '';
    for (let gy = 0; gy < H; gy += 1) {
      for (let gx = 0; gx < W; gx += 1) {
        const sx = minX + Math.min(bw - 1, Math.floor((gx * bw) / W));
        const sy = minY + Math.min(bh - 1, Math.floor((gy * bh) / H));
        bits += on[sy * cv.width + sx] ? '1' : '0';
      }
    }
    return { bits, w: bw, h: bh };
  }
  function iou(a, b) {
    if (!a || !b || a.length !== b.length) return 0;
    let inter = 0, union = 0;
    for (let i = 0; i < a.length; i += 1) {
      const ia = a[i] === '1', ib = b[i] === '1';
      if (ia && ib) inter += 1;
      if (ia || ib) union += 1;
    }
    return union ? inter / union : 0;
  }
  const SYMBOLS = ['-', '.', '%', '¥', ',', '+', '/', '万', '亿'];
  function referenceBits(fam) {
    const out = {};
    for (let d = 0; d <= 9; d += 1) {
      const r = draw(String(d), fam);
      if (r) out[String(d)] = r.bits;
    }
    for (const ch of SYMBOLS) {
      const r = draw(ch, fam);
      if (r) out[ch] = r.bits;
    }
    return out;
  }
  const fams = family();
  let ref = null, refFamily = '';
  for (const fam of fams) {
    const bits = referenceBits(fam);
    if (Object.keys(bits).length >= 10) { ref = bits; refFamily = fam; break; }
  }
  if (!ref) return { ok: false, reason: 'no-reference-digits', tried: fams.slice(0, 6) };
  const found = [], candidates = [];
  for (const code of (codes || [])) {
    const cp = parseInt(String(code).replace(/^U\+/i, ''), 16);
    if (!Number.isFinite(cp)) continue;
    const ch = String.fromCodePoint(cp);
    const best = [];
    for (const fam of fams) {
      const r = draw(ch, fam);
      if (!r) continue;
      const digits = [], syms = [];
      for (const d of Object.keys(ref)) {
        const s = iou(r.bits, ref[d]);
        if (SYMBOLS.indexOf(d) >= 0) syms.push({ digit: d, score: s });
        else digits.push({ digit: d, score: s });
      }
      digits.sort((a, b) => b.score - a.score);
      syms.sort((a, b) => b.score - a.score);
      best.push({
        family: fam, shape: r,
        top: digits[0] || { digit: '', score: 0 },
        runner: digits[1] || { digit: '', score: 0 },
        symTop: syms[0] || { digit: '', score: 0 },
      });
    }
    if (!best.length) { candidates.push({ code, reason: 'render-failed' }); continue; }
    best.sort((a, b) => b.top.score - a.top.score);
    const winner = best[0];
    const margin = winner.top.score - winner.runner.score;
    const record = {
      code, digit: winner.top.digit, family: winner.family,
      iou: Math.round(winner.top.score * 1000) / 1000,
      margin: Math.round(margin * 1000) / 1000,
      runnerUp: winner.runner.digit, shape: winner.shape,
    };
    const symScore = winner.symTop ? winner.symTop.score : 0;
    if (record.iou >= 0.55 && record.margin >= 0.06) {
      if (symScore >= 0.78 && symScore > record.iou + 0.05) {
        found.push({ ...record, digit: winner.symTop.digit, iou: Math.round(symScore * 1000) / 1000 });
      } else {
        found.push(record);
      }
      continue;
    }
    if (symScore >= 0.78) {
      found.push({ ...record, digit: winner.symTop.digit, iou: Math.round(symScore * 1000) / 1000, margin: 0 });
      continue;
    }
    candidates.push({ ...record, reason: 'ambiguous' });
  }
  const byDigit = {};
  for (const item of found) (byDigit[item.digit] = byDigit[item.digit] || []).push(item);
  const mapping = {}, conflicts = [];
  for (const [digit, items] of Object.entries(byDigit)) {
    if (items.length > 1) { conflicts.push({ digit, codes: items.map((i) => i.code) }); continue; }
    mapping[String(items[0].code).replace(/^U\+/i, '')] = digit;
  }
  return { ok: true, mapping, referenceFamily: refFamily, decoded: Object.keys(mapping).length, conflicts, unresolved: candidates };
})"""


def font_decode_expression(codes: Sequence[str]) -> str:
    """Wrap the page script as a single ``Runtime.evaluate`` expression."""
    return f'({FONT_DECODE_EXPR_FN})({json.dumps(list(codes))}, null)'


def is_font_decode_expression(expression: object) -> bool:
    """Whether *expression* is the glyph-decode IIFE built by this module."""
    return FONT_DECODE_EXPR_FN[:64] in str(expression or '')
