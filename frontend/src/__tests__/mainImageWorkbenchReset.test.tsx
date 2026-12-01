import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18next from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { REVIEW_MODEL_OPTIONS } from '../components/mainImageWorkbench/workbenchOptions'
import { STUCK_RESET_AFTER_MS } from '../components/mainImageWorkbench/WorkbenchRow'
import { BATCH_CONCURRENCY } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { main34Api } from '../api'
import type { AIReviewResponse, Main34Item, WorkbenchListResponse } from '../types'

const testI18n = i18next.createInstance()
testI18n.use(initReactI18next).init({
  resources: { zh: { translation: zhTranslation } },
  lng: 'zh',
  fallbackLng: 'zh',
  interpolation: { escapeValue: false },
})

function wrap(ui: ReactElement) {
  return <I18nextProvider i18n={testI18n}>{ui}</I18nextProvider>
}

const MINUTE = 60_000

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'row-reset-1',
    store_id: 'tb-reset',
    item_id: 'item-1001',
    title: '测试商品',
    source_images: ['https://example.com/1.jpg'],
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

function makeListResponse(items: Main34Item[]): WorkbenchListResponse {
  return {
    store_id: 'tb-reset',
    supported: true,
    platforms: ['taobao'],
    last_scanned_at: new Date().toISOString(),
    counts: { missing_3_4: 0, ai_rejected: 0, pending_human_review: 0 },
    items,
  }
}

function mockList(items: Main34Item[]) {
  return vi.spyOn(main34Api, 'getItems').mockResolvedValue(makeListResponse(items))
}

describe('Main 3:4 Workbench — reviewer model picker and stuck-item reset', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('offers exactly the probe-verified reviewer models, with the default preselected, and shows it for extend too', async () => {
    const store = makeStore({ id: 'tb-reset', name: 'TB Reset Store', platforms: ['taobao'] })
    mockList([makeItem()])

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('测试商品')).toBeInTheDocument())

    const select = screen.getByTestId('review-model-select') as HTMLSelectElement
    const optionValues = Array.from(select.options).map(o => o.value)
    expect(optionValues).toEqual(REVIEW_MODEL_OPTIONS.map(o => o.value))
    // The first entry is the default; it does not depend on the image model.
    expect(select.value).toBe(REVIEW_MODEL_OPTIONS[0].value)
    // AI 生成 is first and default; 智能扩边 remains selectable second.
    const methodSelect = screen.getByTestId('generation-method-select') as HTMLSelectElement
    expect(Array.from(methodSelect.options).map(o => o.value)).toEqual(['ai', 'extend'])
    expect(methodSelect).toHaveValue('ai')
  })

  it('sends the chosen review_model on aiReview', async () => {
    const store = makeStore({ id: 'tb-reset', name: 'TB Reset Store', platforms: ['taobao'] })
    mockList([makeItem()])
    const chosen = 'auto/gpt-6-astra'

    const reviewing = makeItem({ status: 'ai_reviewing' })
    vi.spyOn(main34Api, 'generate').mockResolvedValue(reviewing)
    const reviewSpy = vi.spyOn(main34Api, 'aiReview').mockResolvedValue({
      item: { ...reviewing, status: 'pending_human_review' },
      reviews: [],
      review: { verdict: 'needs_human' },
      auto_retry_eligible: false,
      auto_retried: false,
      parked: false,
    } as unknown as AIReviewResponse)

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('测试商品')).toBeInTheDocument())
    fireEvent.change(screen.getByTestId('review-model-select'), { target: { value: chosen } })
    fireEvent.click(screen.getByTestId('action-generate-btn'))

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenCalledWith('tb-reset', 'item-1001', {
        auto_retry: true,
        review_model: chosen,
      })
    })
  })

  it('hides the reset button while an item is still within its processing budget, and shows it once stuck', async () => {
    const store = makeStore({ id: 'tb-reset', name: 'TB Reset Store', platforms: ['taobao'] })
    const justStarted = makeItem({
      id: 'row-fresh',
      item_id: 'item-fresh',
      title: '刚开始生成的商品',
      status: 'generating',
    })
    const stuck = makeItem({
      id: 'row-stuck',
      item_id: 'item-stuck',
      title: '卡住的商品',
      status: 'ai_reviewing',
      updated_at: new Date(Date.now() - STUCK_RESET_AFTER_MS - 5 * MINUTE).toISOString(),
    })
    mockList([justStarted, stuck])

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('卡住的商品')).toBeInTheDocument())

    // Freshly started: a live job may still own it, so nothing to click.
    const freshRow = screen.getByText('刚开始生成的商品').closest('tr')!
    expect(within(freshRow).queryByTestId('item-reset-button')).toBeNull()

    // Past the budget: the button is there and explains itself.
    const stuckRow = screen.getByText('卡住的商品').closest('tr')!
    const resetBtn = within(stuckRow).getByTestId('item-reset-button')
    expect(resetBtn).toHaveTextContent('重置')
  })

  it('reset calls the reset endpoint, reloads the list and says where the item went', async () => {
    const store = makeStore({ id: 'tb-reset', name: 'TB Reset Store', platforms: ['taobao'] })
    const stuck = makeItem({
      status: 'generating',
      updated_at: new Date(Date.now() - STUCK_RESET_AFTER_MS - 5 * MINUTE).toISOString(),
    })
    const listSpy = mockList([stuck])
    const resetSpy = vi.spyOn(main34Api, 'resetStuck').mockResolvedValue(
      makeItem({ status: 'pending_human_review' }),
    )

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('测试商品')).toBeInTheDocument())
    const callsBefore = listSpy.mock.calls.length

    fireEvent.click(screen.getByTestId('item-reset-button'))
    await waitFor(() => expect(resetSpy).toHaveBeenCalledWith('tb-reset', 'item-1001'))
    // The row is re-read from the server, so it lands in its real new state.
    await waitFor(() => expect(listSpy.mock.calls.length).toBeGreaterThan(callsBefore))
    expect(
      await screen.findByText('已重置：候选图已生成，已转为待人工看图'),
    ).toBeInTheDocument()
  })

  it('caps legacy batches at the same five items as the server', () => {
    expect(BATCH_CONCURRENCY).toBe(5)
  })
})
