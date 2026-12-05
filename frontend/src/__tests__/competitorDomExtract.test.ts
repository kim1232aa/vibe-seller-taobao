/**
 * The competitor DOM extraction script lives in
 * `app/competitor/extract.py` (SHOP_ITEMS_DOM_JS). This test runs that exact
 * script against a synthetic shop list in jsdom, so the public-field
 * extraction (标题/价格/销量展示值/主图/上新时间) is pinned offline without
 * touching Taobao.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { beforeEach, describe, expect, it } from 'vitest'

const SOURCE = resolve(
  __dirname,
  '../../../app/competitor/extract.py',
)

function loadScript(): string {
  const src = readFileSync(SOURCE, 'utf8')
  const marker = 'SHOP_ITEMS_DOM_JS = r"""'
  const start = src.indexOf(marker)
  expect(start).toBeGreaterThan(-1)
  const body = src.slice(start + marker.length)
  return body.slice(0, body.indexOf('"""'))
}

interface DomRow {
  item_id: string
  title: string | null
  price: string | null
  sold_text: string | null
  image: string | null
  url: string
  listed_at: string | null
}

function run(html: string): DomRow[] {
  document.body.innerHTML = html
  const js = loadScript()
  return new Function(`return ${js}`)() as DomRow[]
}

const SHOP_HTML = `<ul>
<li class="item"><a href="https://item.taobao.com/item.htm?id=100000000001"
  title="acme widget-006"><img data-src="//img.alicdn.com/a.jpg"
  alt="acme widget-006"></a><div>¥129.00</div><div>月销 200+</div></li>
<li class="item"><a href="https://detail.tmall.com/item.htm?id=100000000002">
  <img src="//img.alicdn.com/b.jpg" alt="acme widget-007"></a>
  <span>￥59.00</span><span>1.2万人付款</span><span>2026-11-20 上架</span></li>
<li class="item"><a href="https://item.taobao.com/item.htm?id=100000000003">
  acme widget-008</a><span>99.00</span><span>3000人收货</span></li>
</ul>`

beforeEach(() => {
  document.body.innerHTML = ''
})

describe('competitor DOM extraction', () => {
  it('reads one row per item link with its own card fields', () => {
    const rows = run(SHOP_HTML)
    expect(rows.map(row => row.item_id)).toEqual([
      '100000000001', '100000000002', '100000000003',
    ])
    expect(rows[0]).toMatchObject({
      title: 'acme widget-006',
      price: '¥129.00',
      sold_text: '月销 200+',
      image: '//img.alicdn.com/a.jpg',
    })
    expect(rows[1]).toMatchObject({
      title: 'acme widget-007',
      price: '￥59.00',
      sold_text: '1.2万人付款',
      listed_at: '2026-11-20',
    })
    expect(rows[2]).toMatchObject({
      title: 'acme widget-008',
      price: '99.00',
      sold_text: '3000人收货',
      image: null,
    })
  })

  it('never invents a 上新时间 the page does not show', () => {
    const rows = run(SHOP_HTML)
    expect(rows[0].listed_at).toBeNull()
    expect(rows[2].listed_at).toBeNull()
  })

  it('ignores links without a numeric item id and deduplicates', () => {
    const rows = run(`<div>
      <a href="https://item.taobao.com/item.htm?id=100000000001">acme</a>
      <a href="https://item.taobao.com/item.htm?id=100000000001">acme again</a>
      <a href="https://shop123456.taobao.com/category.htm">店铺分类</a>
    </div>`)
    expect(rows).toHaveLength(1)
    expect(rows[0].item_id).toBe('100000000001')
  })

  it('returns an empty list on a page with no item links', () => {
    expect(run('<div>安全验证 请拖动滑块</div>')).toEqual([])
  })
})