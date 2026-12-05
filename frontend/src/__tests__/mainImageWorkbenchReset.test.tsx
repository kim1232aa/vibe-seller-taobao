import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18next from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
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

  it('offers server-discovered reviewer models with default preselected and hides extend/template controls', async () => {
    const store = makeStore({ id: 'tb-reset', name: 'TB Reset Store', platforms: ['taobao'] })
    mockList([makeItem()])
    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: ['gptfree-pool/gpt-image-2.6'],
      default_generation_model: 'gptfree-pool/gpt-image-2.6',
      review_models: ['auto/gemini-4-hydrogen', 'auto/gpt-6-astra'],
      default_review_model: 'auto/gemini-4-hydrogen',
      model_labels: {
        'gptfree-pool/gpt-image-2.6': 'Magpie / GPT Image 2.6',
        'auto/gemini-4-hydrogen': 'Magpie / Gemini 4 Hydrogen',
        'auto/gpt-6-astra': 'Magpie / GPT-6 Astra',
      },
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('测试商品')).toBeInTheDocument())

    const select = screen.getByTestId('review-model-select') as HTMLSelectElement
    await waitFor(() => {
      expect(Array.from(select.options).map(o => o.value)).toEqual([
        'auto/gemini-4-hydrogen',
        'auto/gpt-6-astra',
      ])
    })
    expect(Array.from(select.options).map(o => o.text)).toEqual([
      'Magpie / Gemini 4 Hydrogen',
      'Magpie / GPT-6 Astra',
    ])
    expect(select.value).toBe('auto/gemini-4-hydrogen')
    expect(screen.queryByTestId('generation-method-select')).toBeNull()
    expect(screen.queryByTestId('ai-mode-select')).toBeNull()
    expect(screen.queryByTestId('prompt-style-group')).toBeNull()
    expect(screen.queryByTestId('prompt-style-auto')).toBeNull()
  })

  it('sends the chosen review_model on aiReview', async () => {
    const store = makeStore({ id: 'tb-reset', name: 'TB Reset Store', platforms: ['taobao'] })
    mockList([makeItem()])
    const chosen = 'auto/gpt-6-astra'
    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: ['gptfree-pool/gpt-image-2.6'],
      default_generation_model: 'gptfree-pool/gpt-image-2.6',
      review_models: ['auto/gemini-4-hydrogen', chosen],
      default_review_model: 'auto/gemini-4-hydrogen',
    })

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
    await screen.findByRole('option', { name: `Magpie / ${chosen}` })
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

  it('skips a selected item, refreshes the filtered list and resumes only on explicit regeneration', async () => {
    const store = makeStore({ id: 'tb-reset', platforms: ['taobao'] })
    let item = makeItem()
    const list = vi.spyOn(main34Api, 'getItems').mockImplementation(async (_store, params) =>
      makeListResponse(!params?.status || params.status === item.status ? [item] : []),
    )
    const skip = vi.spyOn(main34Api, 'skip').mockImplementation(async () => {
      item = { ...item, status: 'skipped' }
      return item
    })
    const retry = vi.spyOn(main34Api, 'retry').mockImplementation(async () => {
      item = { ...item, status: 'generating' }
      return item
    })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true)
    render(wrap(<MainImageWorkbench store={store} />))
    await screen.findByText(item.title)
    fireEvent.click(screen.getByTestId('filter-btn-missing_3_4'))
    await waitFor(() => expect(list.mock.lastCall?.[1]?.status).toBe('missing_3_4'))
    const row = within(screen.getByText(item.title).closest('tr')!)
    fireEvent.click(row.getByRole('checkbox'))
    const skipButton = row.getByRole('button', { name: '跳过这个商品' })
    fireEvent.click(skipButton)
    expect(confirm).toHaveBeenCalled()
    expect(skip).not.toHaveBeenCalled()
    fireEvent.click(skipButton)
    await waitFor(() => expect(screen.queryByText(item.title, { exact: true })).not.toBeInTheDocument())
    expect(skip).toHaveBeenCalledWith(store.id, item.item_id)
    expect(screen.getByRole('status')).toHaveTextContent(/已跳过.*已跳过.*重新生成/)
    expect(retry).not.toHaveBeenCalled()
    expect(screen.getByText('已选 0 件')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('filter-btn-skipped'))
    const skippedRow = within((await screen.findByText(item.title)).closest('tr')!)
    expect(skippedRow.getByRole('checkbox')).not.toBeChecked()
    expect(skippedRow.queryByRole('button', { name: '跳过这个商品' })).toBeNull()
    fireEvent.click(skippedRow.getByRole('button', { name: '恢复并重新生成' }))
    await waitFor(() => expect(retry).toHaveBeenCalledWith(store.id, item.item_id, expect.any(Object)))
    await waitFor(() => expect(screen.queryByText(item.title, { exact: true })).not.toBeInTheDocument())
    expect(screen.queryByText(/已跳过.*恢复并重新生成/)).not.toBeInTheDocument()
  })

  it('offers skip only for statuses accepted by the server and keeps the row on failure', async () => {
    const statuses = ['missing_3_4', 'ai_rejected', 'human_rejected', 'readback_failed', 'unscanned', 'pending_human_review', 'done', 'writing'] as const
    mockList(statuses.map(status => makeItem({ id: `row-${status}`, item_id: `item-${status}`, title: `example-${status}`, status })))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    vi.spyOn(main34Api, 'skip').mockRejectedValue(new Error('商品状态已变化，请刷新后重试'))
    render(wrap(<MainImageWorkbench store={makeStore({ id: 'tb-reset', platforms: ['taobao'] })} />))
    await screen.findByText('example-done')
    const allowed = screen.getAllByRole('button', { name: '跳过这个商品' })
    expect(allowed.map(button => within(button.closest('tr')!).getByText(/^example-/).textContent)).toEqual([
      'example-missing_3_4', 'example-ai_rejected', 'example-human_rejected', 'example-readback_failed',
    ])
    fireEvent.click(allowed[0])
    expect(await screen.findByRole('alert')).toHaveTextContent('商品状态已变化，请刷新后重试')
    expect(within(allowed[0].closest('tr')!).getByTestId('item-status-badge')).toHaveTextContent('缺 3:4')
    expect(allowed[0]).toBeEnabled()
  })

  it('checks the actual default or selected model before submitting portrait rows and batches', async () => {
    const item = makeItem()
    const store = makeStore({ id: item.store_id, platforms: ['taobao'] })
    const blocked = 'example:doubao-seedream-4-0-250828'
    const supported = 'example:qwen-image-2.0'
    mockList([item])
    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({ generation_models: [blocked, supported], default_generation_model: blocked, review_models: [], default_review_model: '' })
    const generate = vi.spyOn(main34Api, 'generate').mockResolvedValue({ ...item, status: 'generating' })
    render(wrap(<MainImageWorkbench store={store} />))
    await screen.findByRole('option', { name: /qwen-image-2\.0/ })
    fireEvent.click(screen.getByTestId('action-generate-btn'))
    expect(generate).not.toHaveBeenCalled()
    fireEvent.click(within(screen.getByText(item.title).closest('tr')!).getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))
    expect(generate).not.toHaveBeenCalled()
    expect(screen.getAllByText(/3:4.*更换生图模型/).length).toBeGreaterThan(0)
    const square = screen.getByTestId('slot-11-2-trigger')
    await waitFor(() => expect(square).toBeEnabled())
    fireEvent.click(square)
    fireEvent.click(await screen.findByTestId('slot-11-generate-2'))
    await waitFor(() => expect(generate).toHaveBeenCalledWith(store.id, item.item_id, expect.objectContaining({ target_aspect: '1:1', ai_model: blocked })))
    await waitFor(() => expect(screen.getByTestId('action-generate-btn')).toBeEnabled())
    fireEvent.change(screen.getByTestId('ai-model-select'), { target: { value: supported } })
    expect(await screen.findByText(/1728×2368/)).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('action-generate-btn'))
    await waitFor(() => expect(generate).toHaveBeenCalledWith(store.id, item.item_id, expect.objectContaining({ ai_model: supported })))
  })

  it('caps legacy batches at the same five items as the server', () => {
    expect(BATCH_CONCURRENCY).toBe(5)
  })
})
