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

    const slotBadges = screen.getAllByTestId('slot-status-badge')
    expect(slotBadges).toHaveLength(3)

    // Row 1: empty -> gray "空"
    expect(slotBadges[0]).toHaveAttribute('data-slot-state', 'empty')
    expect(slotBadges[0]).toHaveTextContent(/^空$/)
    expect(slotBadges[0].className).toContain('bg-gray-100')
    expect(slotBadges[0].className).not.toContain('green')

    // Row 2: non-empty array + status=missing_3_4 -> amber "已填 · 规格待确认", NEVER pure green "已填"
    expect(slotBadges[1]).toHaveAttribute('data-slot-state', 'unverified')
    expect(slotBadges[1]).toHaveTextContent('已填 · 规格待确认')
    expect(slotBadges[1]).not.toHaveTextContent(/^已填$/)
    expect(slotBadges[1].className).toContain('amber')
    expect(slotBadges[1].className).not.toContain('green')

    // Hovering unverified badge shows tooltip explaining count & unconfirmed 3:4 ratio
    fireEvent.mouseEnter(slotBadges[1])
    const tooltip = await screen.findByRole('tooltip')
    expect(tooltip).toHaveTextContent('已上传 2 张，但未确认是 3:4 比例')

    // Row 3: status=done + non-empty -> green "已填"
    expect(slotBadges[2]).toHaveAttribute('data-slot-state', 'filled')
    expect(slotBadges[2]).toHaveTextContent(/^已填$/)
    expect(slotBadges[2].className).toContain('green')

    // Row 2 row-level check: still shows missing_3_4 status and Generate button, no green 已填 in that row
    const unverifiedRow = slotBadges[1].closest('tr')!
    expect(within(unverifiedRow).getByTestId('item-status-badge')).toHaveTextContent('缺 3:4')
    expect(within(unverifiedRow).getByTestId('action-generate-btn')).toHaveTextContent('生成')
  })

  it('prevents vertical wrapping on headers/empty slots, enforces fixed+flex columns, and aligns all 6 stat cards equally', async () => {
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

    // 1. All column headers carry whitespace-nowrap
    const headers = screen.getAllByRole('columnheader')
    expect(headers).toHaveLength(6)
    for (const th of headers) {
      expect(th.className).toContain('whitespace-nowrap')
    }

    // 2. Table uses table-fixed + w-full and colgroup tracks
    const table = screen.getByRole('table')
    expect(table.className).toContain('w-full')
    expect(table.className).toContain('table-fixed')
    const cols = table.querySelectorAll('colgroup col')
    expect(cols).toHaveLength(6)
    expect(cols[1].className).toContain('w-auto')
    expect(cols[2].className).toContain('w-[96px]')
    expect(cols[3].className).toContain('w-[172px]')
    expect(cols[4].className).toContain('w-[132px]')
    expect(cols[5].className).toContain('w-[128px]')

    // 3. Empty slot uses concise 2-line phrase without vertical squeeze
    expect(screen.getByText('3:4 空位')).toBeInTheDocument()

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
      expect(screen.getByTestId('batch-progress-banner')).toHaveTextContent('已提交 0 / 共 2')
      expect(batchBtn).toBeDisabled()
      expect(batchBtn).toHaveTextContent('已提交 0 / 共 2')
    })

    // Resolve first of two batch calls -> updates to 1 / 2
    resolvers.shift()!({ ...item1, status: 'generating' })
    await waitFor(() => {
      expect(screen.getByTestId('batch-progress-banner')).toHaveTextContent('已提交 1 / 共 2')
    })

    // Resolve second -> clears progress and shows success notice
    resolvers.shift()!({ ...item2, status: 'generating' })
    await waitFor(() => {
      expect(screen.queryByTestId('batch-progress-banner')).toBeNull()
      expect(screen.getByText(/已成功提交 2 件商品处理/)).toBeInTheDocument()
    })
  })
})
