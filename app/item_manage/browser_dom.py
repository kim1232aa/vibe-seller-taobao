"""Bounded DOM probes; selectors are provisional until checked in a live shop."""

ROW_SELECTOR = 'table tbody tr, [role="table"] [role="row"]'
TAB_LABELS = {
    'on_sale': ('出售中', '出售中的宝贝'),
    'inventory': ('仓库中', '仓库中的宝贝'),
    'recycle': ('回收站', '商品回收站'),
}
ACTION_LABELS = {
    'up': ('上架', '批量上架'),
    'down': ('下架', '批量下架'),
    'delete': ('删除', '批量删除'),
    'restore': ('恢复到仓库', '恢复', '批量恢复'),
}

# 未验证：真实千牛页面的 DOM 结构会变化；不识别时暂停，不猜接口或扩大选择。
PROBE_JS = r"""
() => {
  const visible = el => !!el && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden';
  const challenge = [...document.querySelectorAll(
    '#baxia-dialog-content, #nc_1_wrapper, iframe[src*="punish"], '
    + 'iframe[src*="captcha"], [id*="baxia"]')].some(visible);
  if (challenge || /punish|captcha|__x5sec/i.test(location.href))
    return {error:'human_required'};
  if (/login(?:myseller)?\.taobao\.com/.test(location.hostname) ||
      [...document.querySelectorAll('#login, #login-box, .login-box')].some(visible))
    return {error:'session_unavailable'};
  const clean = x => (x || '').replace(/\s+/g, '').trim();
  const scopeOf = value => {
    const text = clean(value).replace(/[（(]\d+[）)]$/, '');
    if (['出售中','出售中的宝贝'].includes(text)) return 'on_sale';
    if (['仓库中','仓库中的宝贝'].includes(text)) return 'inventory';
    if (['回收站','商品回收站'].includes(text)) return 'recycle';
    return null;
  };
  const active = [...document.querySelectorAll(
    '[role="tab"][aria-selected="true"], .next-tabs-tab.active, '
    + '.next-tabs-tab-active, .ant-tabs-tab-active')].filter(visible);
  const scopes = [...new Set(active.map(el=>scopeOf(el.innerText)).filter(Boolean))];
  const scope = scopes.length === 1 ? scopes[0] : null;
  const rows = [];
  for (const row of document.querySelectorAll('table tbody tr, [role="table"] [role="row"]')) {
    if (!visible(row)) continue;
    const ids = new Set();
    for (const attr of ['data-item-id','data-row-key']) {
      const val = row.getAttribute(attr);
      if (/^[1-9]\d{0,39}$/.test(val || '')) ids.add(val);
    }
    for (const link of row.querySelectorAll('a[href]')) {
      try {
        const url = new URL(link.href);
        if (!/(^|\.)(taobao|tmall)\.com$/.test(url.hostname)) continue;
        for (const key of ['id','itemId','item_id']) {
          const val=url.searchParams.get(key);
          if (/^[1-9]\d{0,39}$/.test(val || '')) ids.add(val);
        }
      } catch {}
    }
    const match=(row.innerText || '').match(/(?:商品|宝贝)?ID\s*[:：]\s*([1-9]\d{0,39})/i);
    if (match) ids.add(match[1]);
    if (!ids.size) continue;
    if (ids.size !== 1) return {error:'ambiguous_items'};
    const item_id=[...ids][0];
    row.setAttribute('data-vs-item-id', item_id);
    const table=row.closest('table, [role="table"]');
    const headers=[...table.querySelectorAll('thead th, [role="columnheader"]')]
      .map(el=>(el.innerText || '').trim());
    const cells=[...row.querySelectorAll('td, [role="cell"]')];
    const cell = names => {
      const index=headers.findIndex(h=>names.includes(h));
      return index >= 0 ? (cells[index]?.innerText || '').trim() : '';
    };
    const titleCell=cell(['商品标题','宝贝标题','标题']);
    const titleLink=[...row.querySelectorAll('a[href]')].find(el=>
      el.href.includes(item_id) && (el.title || el.innerText || '').trim());
    const title=(titleLink?.title || titleLink?.innerText || titleCell).trim();
    if (!title) return {error:'list_unavailable'};
    const rawPrice=cell(['价格','一口价','商品价格']).replace(/[¥￥,\s]/g,'');
    const price=/^\d+(?:\.\d{1,2})?$/.test(rawPrice) ? Number(rawPrice).toFixed(2) : null;
    const rawStock=cell(['库存','库存数量','商品库存']).replace(/[,\s]/g,'');
    const stock=/^\d+$/.test(rawStock) && Number.isSafeInteger(Number(rawStock)) ? Number(rawStock) : null;
    rows.push({item_id,title,scope,price,stock});
  }
  if (new Set(rows.map(r=>r.item_id)).size !== rows.length)
    return {error:'ambiguous_items'};
  const empty=[...document.querySelectorAll('tbody, [role="table"], #empty, .next-empty')]
    .filter(visible).some(el=>/暂无商品|没有找到|无数据|暂无数据/.test(el.innerText || ''));
  const loading=[...document.querySelectorAll('[aria-busy="true"], .next-loading-tip')].some(visible);
  return {scope, rows, empty, loading};
}
"""

CHECKED_IDS_JS = r"""
() => [...document.querySelectorAll('input[type="checkbox"]:checked')].map(el=>{
  const row=el.closest('[data-vs-item-id]');
  return row ? row.getAttribute('data-vs-item-id') : null;
}).filter(Boolean)
"""
