import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { main34Api } from '../api'
import type { BatchJobOut, Main34Item, WorkbenchListResponse } from '../types'

const testI18n = i18n.createInstance()
testI18n.use(initReactI18next).init({
  resources: {
    zh: { translation: zhTranslation },
    en: { translation: enTranslation },
  },
  lng: 'zh',
  fallbackLng: 'zh',
  interpolation: { escapeValue: false },
})

function wrap(ui: ReactElement) {
  return <I18nextProvider i18n={testI18n}>{ui}</I18nextProvider>
}

function makeItem(id: string, itemId: string, overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id,
    store_id: 'tb-page',
    item_id: itemId,
    title: `商品 ${itemId}`,
    source_images: ['https://example.com/1x1.jpg'],
    current_3_4_images: [],
    shelf_status: 'on_sale',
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

describe('Main 3:4 workbench pagination, cross-page selection, shelf filters, and scan', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('paginates with limit/offset, jumps pages, and resets to page 1 on filter changes', async () => {
    const store = makeStore({ id: 'tb-page', name: 'TB Page Store', platforms: ['taobao'] })
    const p1 = [makeItem('id-1', '101'), makeItem('id-2', '102')]
    const p2 = [makeItem('id-3', '103')]

    const getItemsSpy = vi.spyOn(main34Api, 'getItems').mockImplementation(async (_sid, params) => {
      const offset = params?.offset ?? 0
      return {
        store_id: 'tb-page',
        supported: true,
        platforms: ['taobao'],
        batch_jobs_supported: true,
        last_scanned_at: null,
        counts: {},
        shelf_counts: { on_sale: 80, in_stock: 30, delisted: 10, total: 120 },
        total: 120,
        items: offset > 0 ? p2 : p1,
      } satisfies WorkbenchListResponse
    })
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith(
        'tb-page',
        expect.objectContaining({ limit: 50, offset: 0 }),
      )
      expect(screen.getByTestId('pagination-total')).toHaveTextContent('共 120 件')
      expect(screen.getByTestId('pagination-info')).toHaveTextContent('第 1 / 3 页')
    })

    // Next page -> offset=50
    fireEvent.click(screen.getByTestId('pagination-next'))
    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenLastCalledWith(
        'tb-page',
        expect.objectContaining({ limit: 50, offset: 50 }),
      )
      expect(screen.getByTestId('pagination-info')).toHaveTextContent('第 2 / 3 页')
      expect(screen.getByText('商品 103')).toBeInTheDocument()
    })

    // Jump to page 3 -> offset=100
    fireEvent.change(screen.getByTestId('pagination-jump-input'), { target: { value: '3' } })
    fireEvent.click(screen.getByTestId('pagination-jump-btn'))
    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenLastCalledWith(
        'tb-page',
        expect.objectContaining({ limit: 50, offset: 100 }),
      )
      expect(screen.getByTestId('pagination-info')).toHaveTextContent('第 3 / 3 页')
    })

    // Switch status filter -> back to page 1 (offset=0)
    fireEvent.click(screen.getByTestId('filter-btn-missing_3_4'))
    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenLastCalledWith(
        'tb-page',
        expect.objectContaining({ status: 'missing_3_4', limit: 50, offset: 0 }),
      )
      expect(screen.getByTestId('pagination-info')).toHaveTextContent('第 1 / 3 页')
    })

    // Go to page 2 again, then switch page size to 20 -> resets to page 1 (totalPages=6)
    fireEvent.click(screen.getByTestId('pagination-next'))
    await waitFor(() => expect(screen.getByTestId('pagination-info')).toHaveTextContent('第 2 / 3 页'))
    fireEvent.change(screen.getByTestId('pagination-page-size'), { target: { value: '20' } })
    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenLastCalledWith(
        'tb-page',
        expect.objectContaining({ limit: 20, offset: 0 }),
      )
      expect(screen.getByTestId('pagination-info')).toHaveTextContent('第 1 / 6 页')
    })
  })

  it('preserves cross-page selections, scopes select-all to current page, and submits all selectedIds', async () => {
    const store = makeStore({ id: 'tb-page', name: 'TB Page Store', platforms: ['taobao'] })
    const page1Items = [makeItem('id-p1-a', '201'), makeItem('id-p1-b', '202')]
    const page2Items = [
      makeItem('id-p2-a', '203', { status: 'missing_3_4' }),
      makeItem('id-p2-b', '204', { status: 'done' }),
    ]

    vi.spyOn(main34Api, 'getItems').mockImplementation(async (_sid, params) => ({
      store_id: 'tb-page',
      supported: true,
      platforms: ['taobao'],
      batch_jobs_supported: true,
      last_scanned_at: null,
      counts: {},
      shelf_counts: { on_sale: 4, in_stock: 0, delisted: 0, total: 4 },
      total: 100,
      items: (params?.offset ?? 0) >= 50 ? page2Items : page1Items,
    }))
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)
    const doneJob: BatchJobOut = {
      job_id: 'job-cross',
      status: 'completed',
      total: 2,
      completed: 2,
      succeeded: 2,
      failed: 0,
      skipped: 0,
      running: 0,
      queued: 0,
      slots_total: 2,
      slots_completed: 2,
      items: [],
    }
    const createSpy = vi.spyOn(main34Api, 'createBatchJob').mockResolvedValue(doneJob)
    vi.spyOn(main34Api, 'getBatchJob').mockResolvedValue(doneJob)

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('商品 201')).toBeInTheDocument())

    // Select item 1 on page 1
    fireEvent.click(screen.getAllByRole('checkbox')[1])
    expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 1 件（跨页）')

    // Flip to page 2 -> page 1 selection stays; header checkbox is NOT checked
    fireEvent.click(screen.getByTestId('pagination-next'))
    await waitFor(() => expect(screen.getByText('商品 203')).toBeInTheDocument())
    expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 1 件（跨页）')
    const headerBox = screen.getAllByRole('checkbox')[0] as HTMLInputElement
    expect(headerBox.checked).toBe(false)

    // Header select-all selects both items on page 2 while preserving page 1 item
    fireEvent.click(headerBox)
    expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 3 件（跨页）')

    // Clicking header select-all again only clears page 2 items, keeping page 1 item
    fireEvent.click(screen.getAllByRole('checkbox')[0])
    expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 1 件（跨页）')

    // Re-select page 2 items and click clear-selection-btn
    fireEvent.click(screen.getAllByRole('checkbox')[0])
    expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 3 件（跨页）')
    fireEvent.click(screen.getByTestId('clear-selection-btn'))
    expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 0 件')

    // Now test cross-page submit: select on page 2 (including done id-p2-b), go to page 1, select id-p1-a, submit!
    fireEvent.click(screen.getAllByRole('checkbox')[0])
    fireEvent.click(screen.getByTestId('pagination-prev'))
    await waitFor(() => expect(screen.getByText('商品 201')).toBeInTheDocument())
    fireEvent.click(screen.getAllByRole('checkbox')[1])
    expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 3 件（跨页）')

    // On page 1, all 3 selected IDs include off-page page2 items (sent to backend) + id-p1-a
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))
    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1))
    expect(createSpy).toHaveBeenCalledWith(
      'tb-page',
      expect.objectContaining({
        item_ids: expect.arrayContaining(['id-p2-a', 'id-p2-b', 'id-p1-a']),
      }),
    )
  })

  it('filters by shelf_status with counts, shows shelf badges, and sends mode=auto on scan with detail notice', async () => {
    const store = makeStore({ id: 'tb-shelf', name: 'TB Shelf Store', platforms: ['taobao'] })
    const items = [
      makeItem('s1', '301', { shelf_status: 'on_sale' }),
      makeItem('s2', '302', { shelf_status: 'in_stock' }),
      makeItem('s3', '303', { shelf_status: 'delisted' }),
    ]

    const getItemsSpy = vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-shelf',
      supported: true,
      platforms: ['taobao'],
      batch_jobs_supported: true,
      last_scanned_at: null,
      counts: {},
      shelf_counts: { on_sale: 5, in_stock: 3, delisted: 2, total: 10 },
      total: 10,
      items,
    })
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)
    const scanSpy = vi.spyOn(main34Api, 'scan').mockResolvedValue({
      ok: true,
      store_id: 'tb-shelf',
      scanned_count: 10,
      gate_resolution: 'resolved',
      detail: '已通过 MTOP 盘点 10 件商品',
      counts: {},
      items: [],
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('商品 301')).toBeInTheDocument())

    expect(screen.getByTestId('shelf-filter-all')).toHaveTextContent('全部 (10)')
    expect(screen.getByTestId('shelf-filter-on_sale')).toHaveTextContent('出售中 (5)')
    expect(screen.getByTestId('shelf-filter-in_stock')).toHaveTextContent('仓库中 (3)')
    expect(screen.getByTestId('shelf-filter-delisted')).toHaveTextContent('已下架 (2)')

    const badges = screen.getAllByTestId('shelf-status-badge').map(el => el.textContent)
    expect(badges).toEqual(['出售中', '仓库中', '已下架'])

    // Move to page 2 then pick shelf filter -> passes shelf_status & resets offset=0
    fireEvent.click(screen.getByTestId('shelf-filter-in_stock'))
    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenLastCalledWith(
        'tb-shelf',
        expect.objectContaining({ shelf_status: 'in_stock', offset: 0 }),
      )
    })

    // Scan sends mode: 'auto' and surfaces detail banner
    fireEvent.click(screen.getByRole('button', { name: /重新盘点/ }))
    await waitFor(() => {
      expect(scanSpy).toHaveBeenCalledWith('tb-shelf', [], { mode: 'auto' })
      expect(screen.getByText('已通过 MTOP 盘点 10 件商品')).toBeInTheDocument()
    })
  })

  it('defines all QianniuMaterialEntries i18n keys in both zh and en', () => {
    const requiredKeys = [
      'origin11',
      'origin34',
      'testStatus',
      'ratio11',
      'ratio11Image',
      'ratio34',
      'ratio34Image',
      'cover',
      'notTested',
      'materialSummary',
      'feedTags',
    ] as const
    const zhEntries = zhTranslation.mainImageWorkbench.materialEntries as Record<string, unknown>
    const enEntries = enTranslation.mainImageWorkbench.materialEntries as Record<string, unknown>
    for (const key of requiredKeys) {
      expect(zhEntries[key]).toBeTruthy()
      expect(enEntries[key]).toBeTruthy()
    }
  })
})
