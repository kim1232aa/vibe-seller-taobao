import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { main34Api } from '../api'
import type { Main34Item, WorkbenchListResponse } from '../types'

function createI18n(lng: 'zh' | 'en') {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({
    resources: {
      zh: { translation: zhTranslation },
      en: { translation: enTranslation },
    },
    lng,
    fallbackLng: 'zh',
    interpolation: { escapeValue: false },
  })
  return inst
}

function wrap(ui: ReactElement, lng: 'zh' | 'en' = 'zh') {
  return <I18nextProvider i18n={createI18n(lng)}>{ui}</I18nextProvider>
}

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'row-1',
    store_id: 'tb-polish',
    item_id: '100000000901',
    title: 'acme 纯棉女童平角内裤 3条装',
    source_images: ['https://example.com/1x1.jpg'],
    current_3_4_images: [],
    status: 'missing_3_4',
    auto_retry_count: 0,
    max_auto_retries: 2,
    last_error: null,
    last_scanned_at: now,
    created_at: now,
    updated_at: now,
    latest_candidate: null,
    latest_writeback: null,
    ...overrides,
  }
}

describe('Main 3:4 Workbench UI Polish & Consistency (M29)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders 3-state slot badge consistently: never renders green 已填 when current_3_4_images is non-empty but status is missing_3_4', async () => {
    const store = makeStore({ id: 'tb-polish', name: 'acme 演示店', platforms: ['taobao'] })

    const itemEmpty = makeItem({
      id: 'row-empty',
      item_id: '100000000901',
      title: 'acme 纯棉女童平角内裤 3条装',
      current_3_4_images: [],
      status: 'missing_3_4',
    })

    const itemUnverified = makeItem({
      id: 'row-unverified',
      item_id: '100000000902',
      title: 'acme 儿童舞蹈袜 连裤袜',
      current_3_4_images: [
        { url: 'https://example.com/slot-1.jpg' },
        { url: 'https://example.com/slot-2.jpg' },
      ],
      status: 'missing_3_4',
    })

    const itemConfirmed = makeItem({
      id: 'row-done',
      item_id: '100000000903',
      title: 'acme 纯棉短袖',
      current_3_4_images: [{ url: 'https://example.com/3x4.jpg', width: 750, height: 1000 }],
      status: 'done',
    })

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-polish',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { missing_3_4: 2, done: 1 },
      items: [itemEmpty, itemUnverified, itemConfirmed],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('acme 儿童舞蹈袜 连裤袜')).toBeInTheDocument()
    })

    const rows = screen.getAllByRole('row').slice(1)
    expect(rows).toHaveLength(3)

    // Row 1: empty -> gray dashed empty slots, NOT green
    const row1Slot1 = within(rows[0]).getByTestId('slot-34-1')
    expect(row1Slot1).toHaveAttribute('data-slot-state', 'empty')
    expect(row1Slot1.className).toContain('border-dashed')
    expect(row1Slot1.className).not.toContain('green')

    // Row 2: non-empty current_3_4_images + status=missing_3_4 -> amber unverified slots, NEVER pure green "千牛已有" / "已填"
    const row2Slot1 = within(rows[1]).getByTestId('slot-34-1')
    const row2Slot2 = within(rows[1]).getByTestId('slot-34-2')
    expect(row2Slot1).toHaveAttribute('data-slot-state', 'unverified')
    expect(row2Slot2).toHaveAttribute('data-slot-state', 'unverified')
    expect(row2Slot1).toHaveTextContent('规格待确认')
    expect(row2Slot1.className).toContain('amber')
    expect(row2Slot1.className).not.toContain('green')

    // Hovering unverified badge shows tooltip explaining count & unconfirmed 3:4 ratio
    fireEvent.mouseEnter(row2Slot1)
    const tooltip = await screen.findByRole('tooltip')
    expect(tooltip).toHaveTextContent('已上传 2 张，但未确认是 3:4 比例')

    // Row 3: status=done + non-empty -> green filled slot
    const row3Slot1 = within(rows[2]).getByTestId('slot-34-1')
    expect(row3Slot1).toHaveAttribute('data-slot-state', 'filled_on_qianniu')
    expect(row3Slot1.className).toContain('green')

    // Row 2 row-level check: still shows missing_3_4 status and Generate button, no green 已填 in that row
    expect(within(rows[1]).getByTestId('item-status-badge')).toHaveTextContent('缺 3:4')
    expect(within(rows[1]).getByTestId('action-generate-btn')).toHaveTextContent('生成')
  })

  it('prevents vertical wrapping on headers/empty slots, enforces fixed columns for 5 horizontal slots, and aligns all 6 stat cards equally', async () => {
    const store = makeStore({ id: 'tb-layout', name: 'acme 演示店', platforms: ['taobao'] })
    const item = makeItem({ id: 'r1', current_3_4_images: [], status: 'missing_3_4' })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-layout',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { missing_3_4: 1 },
      items: [item],
    })

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('acme 纯棉女童平角内裤 3条装')).toBeInTheDocument()
    })

    // 1. All column headers match Qianniu labels and carry whitespace-nowrap
    const headers = screen.getAllByRole('columnheader')
    expect(headers).toHaveLength(6)
    expect(headers[1]).toHaveTextContent('商品名称')
    expect(headers[2]).toHaveTextContent('1:1主图')
    expect(headers[3]).toHaveTextContent('3:4主图')
    expect(headers[4]).toHaveTextContent('状态')
    expect(headers[5]).toHaveTextContent('操作')
    for (const th of headers) {
      expect(th.className).toContain('whitespace-nowrap')
    }

    // 2. Table uses table-fixed + w-full and 6 colgroup tracks. The fixed
    // pixel min-width is gone on purpose: it pushed the 3:4 column outside a
    // ~646px side panel and forced sideways scrolling. The percents must
    // sum to 100 so no track is left to the table's default distribution
    // (that is what squeezed 状态/操作 until their nowrap content overlapped
    // the neighbouring columns).
    const table = screen.getByRole('table')
    expect(table.className).toContain('w-full')
    expect(table.className).toContain('table-fixed')
    expect(table.className).not.toContain('min-w-[')
    const cols = table.querySelectorAll('colgroup col')
    expect(cols).toHaveLength(6)
    let percentSum = 0
    for (const col of cols) {
      const match = col.className.match(/w-\[(\d+)%\]/)
      expect(match).not.toBeNull()
      percentSum += Number(match![1])
    }
    expect(percentSum).toBe(100)
    // 状态 (index 4) and 操作 (index 5) keep enough room for their nowrap
    // badges/buttons; the two image strips are the ones that shrink.
    expect(cols[4].className).toContain('w-[18%]')
    expect(cols[5].className).toContain('w-[22%]')

    // 3. Both 1:1 and 3:4 strips render all 5 slots and wrap instead of
    // clipping: five 44px cards never fit one track at panel widths, and a
    // clipped card is unreachable. No ancestor may clip either — the 改图
    // menu is absolute top-full and must escape the cell.
    const strip11 = screen.getByTestId('slot-strip-1-1-r1')
    const strip34 = screen.getByTestId('slot-strip-3-4-r1')
    expect(strip11.className).toContain('flex-wrap')
    expect(strip34.className).toContain('flex-wrap')
    expect(strip11.className).not.toContain('flex-nowrap')
    expect(strip34.className).not.toContain('flex-nowrap')
    expect(within(strip34).getAllByTestId(/^slot-34-\d+$/)).toHaveLength(5)
    expect(within(strip11).getAllByTestId(/^slot-11-\d+$/)).toHaveLength(5)
    expect(within(strip34).getByText('上传图片')).toBeInTheDocument()
    expect(within(strip34).getAllByText('无原图')).toHaveLength(4)
    for (const strip of [strip11, strip34]) {
      // Up to (but not including) the table's scroll region, which owns
      // overflow-auto by design: nothing in between may clip the 改图 menu.
      for (let el: HTMLElement | null = strip; el && el.getAttribute('role') !== 'region'; el = el.parentElement) {
        expect(el.className).not.toMatch(/overflow-(hidden|clip)|overflow-x-(hidden|clip)|overflow-y-(hidden|clip)/)
      }
    }

    // 4. All 6 stat cards share equal-height stretch grid & flex-col justify-between
    const statsGrid = screen.getByTestId('workbench-stats-grid')
    expect(statsGrid.className).toContain('auto-rows-fr')
    expect(statsGrid.className).toContain('items-stretch')
    const statButtons = within(statsGrid).getAllByRole('button')
    expect(statButtons).toHaveLength(6)
    for (const btn of statButtons) {
      expect(btn.className).toContain('h-full')
      expect(btn.className).toContain('flex-col')
      expect(btn.className).toContain('justify-between')
    }
  })

  it('shows store-owner plain-language status explanations and tooltips in both zh and en', async () => {
    const store = makeStore({ id: 'tb-i18n', name: 'acme Demo', platforms: ['taobao'] })
    const itemMissing = makeItem({ id: 'i1', item_id: '101', status: 'missing_3_4' })
    const itemRejected = makeItem({
      id: 'i2',
      item_id: '102',
      status: 'ai_rejected',
      last_error: 'text distorted',
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-i18n',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { missing_3_4: 1, ai_rejected: 1 },
      items: [itemMissing, itemRejected],
    })

    // ZH check
    const { unmount } = render(wrap(<MainImageWorkbench store={store} />, 'zh'))
    await waitFor(() => {
      expect(screen.getByText('这件商品还没有符合 3:4 比例的主图')).toBeInTheDocument()
    })

    // Tooltip trigger on ai_rejected opens plain-language explanation and closes on Escape
    const tooltipBtns = screen.getAllByRole('button', { name: '查看状态说明' })
    fireEvent.click(tooltipBtns[1])
    expect(await screen.findByRole('tooltip')).toHaveTextContent('自动质检发现画面问题')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()

    unmount()

    // EN check
    render(wrap(<MainImageWorkbench store={store} />, 'en'))
    await waitFor(() => {
      expect(screen.getByText('No valid 3:4 main image yet')).toBeInTheDocument()
    })
    const enTooltipBtns = screen.getAllByRole('button', { name: 'View status explanation' })
    fireEvent.click(enTooltipBtns[1])
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Auto-check failed')
  })

  it('locks single-row Generate button while submitting and surfaces live batch progress (已提交 N / 共 M)', async () => {
    const store = makeStore({ id: 'tb-busy', name: 'acme Busy', platforms: ['taobao'] })
    const item1 = makeItem({ id: 'b1', item_id: '201', title: '商品A', status: 'missing_3_4' })
    const item2 = makeItem({ id: 'b2', item_id: '202', title: '商品B', status: 'missing_3_4' })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-busy',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { missing_3_4: 2 },
      items: [item1, item2],
    })

    const resolvers: Array<(val: Main34Item) => void> = []
    const generateSpy = vi.spyOn(main34Api, 'generate').mockImplementation(
      () =>
        new Promise<Main34Item>(resolve => {
          resolvers.push(resolve)
        }),
    )

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByText('商品A')).toBeInTheDocument()
    })

    // 1. Single-row click locks button and prevents duplicate invocation
    const genButtons = screen.getAllByTestId('action-generate-btn')
    fireEvent.click(genButtons[0])
    expect(genButtons[0]).toBeDisabled()
    expect(genButtons[0]).toHaveTextContent('正在提交…')
    fireEvent.click(genButtons[0])
    expect(generateSpy).toHaveBeenCalledTimes(1)

    // Finish first request
    resolvers.shift()!({ ...item1, status: 'generating' })
    await waitFor(() => {
      expect(genButtons[0]).not.toBeDisabled()
    })

    // 2. Batch generation shows live "已提交 N / 共 M" progress
    generateSpy.mockClear()
    const selectAllCheckbox = screen.getAllByRole('checkbox')[0]
    fireEvent.click(selectAllCheckbox)

    const batchBtn = screen.getByRole('button', { name: '批量生成' })
    fireEvent.click(batchBtn)

    await waitFor(() => {
      expect(screen.getByTestId('batch-progress-banner')).toHaveTextContent('已提交 0 / 共 2 格')
      expect(batchBtn).toBeDisabled()
      expect(batchBtn).toHaveTextContent('已提交 0 / 共 2 格')
    })

    // Resolve first of two batch calls -> updates to 1 / 2 格
    resolvers.shift()!({ ...item1, status: 'generating' })
    await waitFor(() => {
      expect(screen.getByTestId('batch-progress-banner')).toHaveTextContent('已提交 1 / 共 2 格')
    })

    // Resolve second -> clears progress and shows success notice
    resolvers.shift()!({ ...item2, status: 'generating' })
    await waitFor(() => {
      expect(screen.queryByTestId('batch-progress-banner')).toBeNull()
      expect(screen.getByText(/已成功提交 2 件商品处理/)).toBeInTheDocument()
    })
  })
})
