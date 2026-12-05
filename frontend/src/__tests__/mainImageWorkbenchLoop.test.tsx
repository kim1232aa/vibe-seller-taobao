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
import type { AIReviewResponse, Main34Item, WorkbenchListResponse } from '../types'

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

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'row-loop-1',
    store_id: 'tb-loop',
    item_id: 'item-loop-1',
    title: '纯棉针织开衫外套',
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

function makeCandidate(id: string) {
  return {
    candidate_id: id,
    item_id: 'item-loop-1',
    task_id: null,
    image_path: `/tmp/${id}.jpg`,
    prompt_version: 'v1',
    model: 'pillow',
    reference_images: ['https://example.com/1x1.jpg'],
    ai_review: null,
    human_review: null,
    download_url: `/api/stores/tb-loop/main-3-4/candidates/${id}/download`,
    created_at: new Date().toISOString(),
  }
}

function makeListResponse(items: Main34Item[]): WorkbenchListResponse {
  return {
    store_id: 'tb-loop',
    supported: true,
    platforms: ['taobao'],
    last_scanned_at: new Date().toISOString(),
    counts: {
      missing_3_4: items.filter(i => i.status === 'missing_3_4').length,
      ai_rejected: items.filter(i => i.status === 'ai_rejected').length,
      pending_human_review: items.filter(i => i.status === 'pending_human_review').length,
    },
    items,
  }
}

describe('Main 3:4 Workbench Closed Generate -> AI Review -> Auto-Retry Loop (M32)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: ['gptfree-pool/gpt-image-2.6'],
      default_generation_model: 'gptfree-pool/gpt-image-2.6',
      review_models: ['auto/gemini-4-hydrogen'],
      default_review_model: 'auto/gemini-4-hydrogen',
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('automatically triggers aiReview(auto_retry: true) after generate, displays live reviewing & 1/2 -> 2/2 auto-retry banners, and parks at ai_rejected on 3rd reject', async () => {
    const store = makeStore({ id: 'tb-loop', name: 'TB Loop Store', platforms: ['taobao'] })
    const initialItem = makeItem()
    const reviewingItem0 = makeItem({
      status: 'ai_reviewing',
      auto_retry_count: 0,
      latest_candidate: makeCandidate('cand-0'),
    })
    const parkedItem = makeItem({
      status: 'ai_rejected',
      auto_retry_count: 2,
      last_error: 'extra item',
      latest_candidate: makeCandidate('cand-2'),
    })

    let serverItems: Main34Item[] = [initialItem]
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeListResponse(serverItems))
    vi.spyOn(main34Api, 'generate').mockResolvedValue(reviewingItem0)

    const reviewResolvers: Array<(val: AIReviewResponse) => void> = []
    const aiReviewSpy = vi.spyOn(main34Api, 'aiReview').mockImplementation(
      () => new Promise<AIReviewResponse>(resolve => { reviewResolvers.push(resolve) }),
    )

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByText('纯棉针织开衫外套')).toBeInTheDocument()
    })

    await screen.findByRole('option', { name: 'Magpie / auto/gemini-4-hydrogen' })
    fireEvent.click(screen.getByTestId('action-generate-btn'))

    await waitFor(() => {
      expect(aiReviewSpy).toHaveBeenCalledTimes(1)
      expect(aiReviewSpy).toHaveBeenNthCalledWith(1, 'tb-loop', 'item-loop-1', {
      auto_retry: true,
      review_model: 'auto/gemini-4-hydrogen',
    })
      expect(screen.getByTestId('ai-review-loop-banner')).toHaveTextContent('正在 AI 审核')
      expect(screen.getByTestId('item-status-badge')).toHaveTextContent('AI 审核中')
    })

    // 1st rejection -> auto-retry 1/2
    reviewResolvers.shift()!({
      item: makeItem({ status: 'ai_reviewing', auto_retry_count: 1, latest_candidate: makeCandidate('cand-1') }),
      candidate: makeCandidate('cand-0'),
      review: { verdict: 'reject', reasons: ['text distorted'] },
      auto_retry_eligible: true,
      auto_retried: true,
      parked: false,
    })

    await waitFor(() => {
      expect(aiReviewSpy).toHaveBeenCalledTimes(2)
      expect(screen.getByTestId('ai-review-loop-banner')).toHaveTextContent('AI 驳回，自动重试 1/2')
      expect(screen.getByTestId('ai-review-loop-banner')).toHaveTextContent('text distorted')
    })

    // 2nd rejection -> auto-retry 2/2
    reviewResolvers.shift()!({
      item: makeItem({ status: 'ai_reviewing', auto_retry_count: 2, latest_candidate: makeCandidate('cand-2') }),
      candidate: makeCandidate('cand-1'),
      review: { verdict: 'reject', reasons: ['wrong collar'] },
      auto_retry_eligible: false,
      auto_retried: true,
      parked: false,
    })

    await waitFor(() => {
      expect(aiReviewSpy).toHaveBeenCalledTimes(3)
      expect(screen.getByTestId('ai-review-loop-banner')).toHaveTextContent('AI 驳回，自动重试 2/2')
    })

    // 3rd rejection -> parked at ai_rejected
    serverItems = [parkedItem]
    reviewResolvers.shift()!({
      item: parkedItem,
      candidate: makeCandidate('cand-2'),
      review: { verdict: 'reject', reasons: ['extra item'] },
      auto_retry_eligible: false,
      auto_retried: false,
      parked: true,
    })

    await waitFor(() => {
      expect(screen.queryByTestId('ai-review-loop-banner')).toBeNull()
      expect(screen.getByText(/AI 驳回，已自动重试 2\/2 次仍未通过/)).toBeInTheDocument()
      expect(screen.getAllByText(/extra item/).length).toBeGreaterThanOrEqual(1)
      expect(screen.getByTestId('item-status-badge')).toHaveTextContent('AI 驳回')
    })
    expect(aiReviewSpy).toHaveBeenCalledTimes(3)
  })

  it('surfaces honest human-review notice when AI reviewer is unavailable (needs_human)', async () => {
    const store = makeStore({ id: 'tb-loop', name: 'TB Loop Store', platforms: ['taobao'] })
    const initialItem = makeItem()
    const reviewingItem = makeItem({ status: 'ai_reviewing', latest_candidate: makeCandidate('cand-nh') })
    const needsHumanItem = makeItem({
      status: 'pending_human_review',
      latest_candidate: makeCandidate('cand-nh'),
    })

    let serverItems: Main34Item[] = [initialItem]
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeListResponse(serverItems))
    vi.spyOn(main34Api, 'generate').mockResolvedValue(reviewingItem)
    vi.spyOn(main34Api, 'aiReview').mockImplementation(async () => {
      serverItems = [needsHumanItem]
      return {
        item: needsHumanItem,
        candidate: makeCandidate('cand-nh'),
        review: { verdict: 'needs_human', reasons: ['vision_reviewer_unavailable'] },
        auto_retry_eligible: true,
        auto_retried: false,
        parked: false,
      }
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('action-generate-btn')).toBeInTheDocument())

    await screen.findByRole('option', { name: 'Magpie / auto/gemini-4-hydrogen' })
    fireEvent.click(screen.getByTestId('action-generate-btn'))

    await waitFor(() => {
      expect(screen.getByText(/AI 审核暂不可用（vision_reviewer_unavailable），已转为待人工看图/)).toBeInTheDocument()
      expect(screen.getByTestId('item-status-badge')).toHaveTextContent('待人工看图')
    })
  })

  it('retry shows busy state, distinguishes typed failure with last_error from regeneration success, and auto-reviews on success', async () => {
    const store = makeStore({ id: 'tb-loop', name: 'TB Loop Store', platforms: ['taobao'] })
    const rejectedItem = makeItem({
      status: 'ai_rejected',
      auto_retry_count: 1,
      last_error: 'old reject reason',
      latest_candidate: makeCandidate('cand-old'),
    })
    const failedRetryItem = makeItem({
      status: 'ai_rejected',
      auto_retry_count: 1,
      last_error: 'no_usable_images (0/1 produced): upstream 502',
      latest_candidate: makeCandidate('cand-old'),
    })
    const regeneratedItem = makeItem({
      status: 'ai_reviewing',
      auto_retry_count: 1,
      last_error: null,
      latest_candidate: makeCandidate('cand-new'),
    })
    const passedItem = makeItem({
      status: 'pending_human_review',
      auto_retry_count: 1,
      last_error: null,
      latest_candidate: makeCandidate('cand-new'),
    })

    let serverItems: Main34Item[] = [rejectedItem]
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeListResponse(serverItems))

    let retryResolver!: (val: Main34Item) => void
    const retrySpy = vi.spyOn(main34Api, 'retry').mockImplementation(
      () => new Promise<Main34Item>(resolve => { retryResolver = resolve }),
    )
    const aiReviewSpy = vi.spyOn(main34Api, 'aiReview').mockImplementation(async () => {
      serverItems = [passedItem]
      return {
        item: passedItem,
        candidate: makeCandidate('cand-new'),
        review: { verdict: 'pass', reasons: [] },
        auto_retry_eligible: true,
        auto_retried: false,
        parked: false,
      }
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByRole('button', { name: '重新生成' })).toBeInTheDocument())
    await screen.findByRole('option', { name: 'Magpie / auto/gemini-4-hydrogen' })

    const retryBtn = screen.getByRole('button', { name: '重新生成' })
    fireEvent.click(retryBtn)

    // Busy state while retry is in flight
    expect(retryBtn).toBeDisabled()
    expect(retryBtn).toHaveAttribute('aria-busy', 'true')
    expect(retryBtn).toHaveTextContent('正在提交…')

    // Typed failure: returns ai_rejected + new last_error
    serverItems = [failedRetryItem]
    retryResolver(failedRetryItem)

    await waitFor(() => {
      expect(screen.getByText(/重新生成失败：no_usable_images \(0\/1 produced\): upstream 502/)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: '重新生成' })).not.toBeDisabled()
    })
    expect(aiReviewSpy).not.toHaveBeenCalled()

    // Second click succeeds -> regenerates -> auto-calls aiReview -> passes
    fireEvent.click(screen.getByRole('button', { name: '重新生成' }))
    await waitFor(() => expect(retrySpy).toHaveBeenCalledTimes(2))
    retryResolver(regeneratedItem)

    await waitFor(() => {
      expect(aiReviewSpy).toHaveBeenCalledWith('tb-loop', 'item-loop-1', {
      auto_retry: true,
      review_model: 'auto/gemini-4-hydrogen',
    })
      expect(screen.getByText('AI 审核通过，请点击「去看图」进行人工确认')).toBeInTheDocument()
      expect(screen.getByTestId('item-status-badge')).toHaveTextContent('待人工看图')
    })
  })

  it('surfaces last_error banner when human_rejected retry fails', async () => {
    const store = makeStore({ id: 'tb-loop', name: 'TB Loop Store', platforms: ['taobao'] })
    const humanRejected = makeItem({
      status: 'human_rejected',
      last_error: 'too dark',
      latest_candidate: makeCandidate('cand-hr'),
    })
    const retryFailed = makeItem({
      status: 'human_rejected',
      last_error: 'fetch_failed: connection reset',
      latest_candidate: makeCandidate('cand-hr'),
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(makeListResponse([humanRejected]))
    vi.spyOn(main34Api, 'retry').mockResolvedValue(retryFailed)
    const aiReviewSpy = vi.spyOn(main34Api, 'aiReview')

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByRole('button', { name: '按意见重生成' })).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: '按意见重生成' }))

    await waitFor(() => {
      expect(screen.getByText(/重新生成失败：fetch_failed: connection reset/)).toBeInTheDocument()
    })
    expect(aiReviewSpy).not.toHaveBeenCalled()
  })

  it('batch generate automatically triggers aiReview(auto_retry: true) when generate returns ai_reviewing', async () => {
    const store = makeStore({ id: 'tb-loop', name: 'TB Loop Store', platforms: ['taobao'] })
    const item = makeItem({ id: 'b-loop', item_id: 'batch-1', title: '批量闭环测试款' })
    const reviewing = makeItem({
      id: 'b-loop',
      item_id: 'batch-1',
      title: '批量闭环测试款',
      status: 'ai_reviewing',
      latest_candidate: makeCandidate('cand-b1'),
    })
    const passed = makeItem({
      id: 'b-loop',
      item_id: 'batch-1',
      title: '批量闭环测试款',
      status: 'pending_human_review',
      latest_candidate: makeCandidate('cand-b1'),
    })

    let serverItems: Main34Item[] = [item]
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeListResponse(serverItems))
    vi.spyOn(main34Api, 'generate').mockResolvedValue(reviewing)
    const aiReviewSpy = vi.spyOn(main34Api, 'aiReview').mockImplementation(async () => {
      serverItems = [passed]
      return {
        item: passed,
        candidate: makeCandidate('cand-b1'),
        review: { verdict: 'pass', reasons: [] },
        auto_retry_eligible: true,
        auto_retried: false,
        parked: false,
      }
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('批量闭环测试款')).toBeInTheDocument())
    await screen.findByRole('option', { name: 'Magpie / auto/gemini-4-hydrogen' })

    fireEvent.click(screen.getAllByRole('checkbox')[0])
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))

    await waitFor(() => {
      expect(aiReviewSpy).toHaveBeenCalledWith('tb-loop', 'batch-1', {
      auto_retry: true,
      review_model: 'auto/gemini-4-hydrogen',
    })
      expect(screen.getByText('AI 审核通过，请点击「去看图」进行人工确认')).toBeInTheDocument()
    })
  })
})
