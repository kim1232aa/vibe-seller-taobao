import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { main34Api } from '../api'
import { publishBatchProgress, setBatchSseConnected } from '../components/mainImageWorkbench/batchLiveProgress'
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

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'job-row-1',
    store_id: 'tb-job',
    item_id: 'item-job-1',
    title: '后台批处理测试款',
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

function makeList(items: Main34Item[], supported = true): WorkbenchListResponse {
  return {
    store_id: 'tb-job',
    supported,
    platforms: ['taobao'],
    batch_jobs_supported: supported,
    last_scanned_at: new Date().toISOString(),
    total: items.length,
    counts: {},
    items,
  }
}

describe('Main 3:4 workbench background batch jobs', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    setBatchSseConnected(false)
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('submits one job, renders slot-level progress, and resets actionLoading in finally', async () => {
    const store = makeStore({ id: 'tb-job', name: 'TB Job Store', platforms: ['taobao'] })
    const item = makeItem()
    const failedItem = makeItem({
      id: 'job-row-fail',
      item_id: 'item-job-fail',
      title: '失败后恢复可点击测试款',
    })
    const runningJob: BatchJobOut = {
      job_id: 'job-1',
      status: 'running',
      total: 2,
      completed: 0,
      succeeded: 0,
      failed: 0,
      skipped: 0,
      running: 2,
      queued: 0,
      slots_total: 10,
      slots_completed: 3,
      items: [
        {
          id: item.id,
          item_id: item.item_id,
          status: 'generating',
          detail: null,
          item_status: 'generating',
          review_verdict: null,
          auto_retry_count: 0,
          target_slots: 5,
          produced_slots: 3,
          reviewed_slots: 0,
        },
        {
          id: failedItem.id,
          item_id: failedItem.item_id,
          status: 'reviewing',
          detail: null,
          item_status: 'ai_reviewing',
          review_verdict: null,
          auto_retry_count: 0,
          target_slots: 5,
          produced_slots: 5,
          reviewed_slots: 2,
        },
      ],
    }
    const doneJob: BatchJobOut = {
      ...runningJob,
      status: 'completed',
      completed: 2,
      succeeded: 1,
      failed: 1,
      running: 0,
      queued: 0,
      slots_completed: 5,
      items: [
        {
          ...runningJob.items[0],
          status: 'succeeded',
          item_status: 'pending_human_review',
          review_verdict: 'pass',
          produced_slots: 5,
          reviewed_slots: 5,
        },
        {
          ...runningJob.items[1],
          status: 'failed',
          detail: 'gateway 502',
          item_status: 'missing_3_4',
          produced_slots: 0,
          reviewed_slots: 0,
        },
      ],
    }

    let serverItems = [item, failedItem]
    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: ['gptfree-pool/gpt-image-2.6'],
      default_generation_model: 'gptfree-pool/gpt-image-2.6',
      review_models: ['auto/gemini-4-hydrogen'],
      default_review_model: 'auto/gemini-4-hydrogen',
    })
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeList(serverItems))
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)
    const generateSpy = vi.spyOn(main34Api, 'generate')
    const aiReviewSpy = vi.spyOn(main34Api, 'aiReview')
    const createSpy = vi.spyOn(main34Api, 'createBatchJob').mockResolvedValue(runningJob)
    const getJobSpy = vi
      .spyOn(main34Api, 'getBatchJob')
      .mockImplementation(async () => {
        if (getJobSpy.mock.calls.length >= 2) {
          serverItems = [
            makeItem({ status: 'pending_human_review' }),
            failedItem,
          ]
          return doneJob
        }
        return runningJob
      })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('后台批处理测试款')).toBeInTheDocument())
    await screen.findByRole('option', { name: 'Magpie / auto/gemini-4-hydrogen' })

    fireEvent.click(screen.getAllByRole('checkbox')[0])
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))

    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1))
    expect(createSpy).toHaveBeenCalledWith('tb-job', {
      item_ids: [item.id, failedItem.id],
      generation_method: 'ai',
      ai_mode: 'full_image',
      prompt_style: 'auto',
      review_model: 'auto/gemini-4-hydrogen',
    })
    expect(generateSpy).not.toHaveBeenCalled()
    expect(aiReviewSpy).not.toHaveBeenCalled()

    await waitFor(() => {
      expect(screen.getByTestId('batch-progress-banner')).toHaveTextContent(
        '已完成 3/10 格 · 进行中 2 件 · 排队 0 件',
      )
      expect(screen.getByTestId(`batch-item-progress-${item.id}`)).toHaveTextContent(
        '生成 3/5 格 · 审核 0/5 格',
      )
      expect(screen.getByTestId(`batch-item-progress-${failedItem.id}`)).toHaveTextContent(
        '生成 5/5 格 · 审核 2/5 格',
      )
    })

    await waitFor(() => expect(getJobSpy).toHaveBeenCalledTimes(2), { timeout: 2500 })

    await waitFor(() => {
      // The banner now names every failed item (item id + reason), not just
      // the first one's reason.
      expect(screen.getByText(/完成 1 件，失败 1 件：item-job-fail：gateway 502/)).toBeInTheDocument()
      expect(screen.queryByTestId('batch-progress-banner')).toBeNull()
    })

    // Regression check for the line-448 finally bug: failedItem remains
    // missing_3_4 and its row generate button MUST NOT stay stuck disabled/busy.
    const retryFailedBtn = screen.getByTestId('action-generate-btn')
    expect(retryFailedBtn).not.toBeDisabled()
    expect(retryFailedBtn).toHaveAttribute('aria-busy', 'false')
  })

  it('cancels an active batch job and clears busy state', async () => {
    const store = makeStore({ id: 'tb-job', name: 'TB Job Store', platforms: ['taobao'] })
    const item = makeItem()
    const runningJob: BatchJobOut = {
      job_id: 'job-cancel-1',
      status: 'running',
      total: 1,
      completed: 0,
      succeeded: 0,
      failed: 0,
      skipped: 0,
      running: 1,
      queued: 0,
      slots_total: 5,
      slots_completed: 1,
      items: [
        {
          id: item.id,
          item_id: item.item_id,
          status: 'generating',
          detail: null,
          item_status: 'generating',
          review_verdict: null,
          auto_retry_count: 0,
          target_slots: 5,
          produced_slots: 2,
          reviewed_slots: 0,
        },
      ],
    }
    const cancelledJob: BatchJobOut = {
      ...runningJob,
      status: 'cancelled',
      completed: 1,
      skipped: 1,
      running: 0,
      queued: 0,
      items: [
        {
          ...runningJob.items[0],
          status: 'skipped',
          detail: 'Cancelled by user',
          item_status: 'missing_3_4',
        },
      ],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(makeList([item]))
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)
    vi.spyOn(main34Api, 'createBatchJob').mockResolvedValue(runningJob)
    vi.spyOn(main34Api, 'getBatchJob').mockResolvedValue(runningJob)
    const cancelSpy = vi.spyOn(main34Api, 'cancelBatchJob').mockResolvedValue(cancelledJob)

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('后台批处理测试款')).toBeInTheDocument())

    fireEvent.click(screen.getAllByRole('checkbox')[0])
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))

    const cancelBtn = await screen.findByTestId('cancel-batch-job-btn')
    fireEvent.click(cancelBtn)

    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith('tb-job', 'job-cancel-1')
      expect(screen.getByText('批量任务已取消：成功 0 件，已跳过 1 件')).toBeInTheDocument()
      expect(screen.queryByTestId('batch-progress-banner')).toBeNull()
    })
    expect(screen.getByTestId('action-generate-btn')).not.toBeDisabled()
  })

  it('resumes polling /batch-jobs/latest on mount when a batch is still running', async () => {
    const store = makeStore({ id: 'tb-job', name: 'TB Job Store', platforms: ['taobao'] })
    const item = makeItem({ status: 'generating' })
    const runningJob: BatchJobOut = {
      job_id: 'job-resume-1',
      status: 'running',
      total: 1,
      completed: 0,
      succeeded: 0,
      failed: 0,
      skipped: 0,
      running: 1,
      queued: 0,
      slots_total: 5,
      slots_completed: 2,
      items: [
        {
          id: item.id,
          item_id: item.item_id,
          status: 'reviewing',
          detail: null,
          item_status: 'ai_reviewing',
          review_verdict: null,
          auto_retry_count: 0,
          target_slots: 5,
          produced_slots: 5,
          reviewed_slots: 2,
        },
      ],
    }
    const doneJob: BatchJobOut = {
      ...runningJob,
      status: 'completed',
      completed: 1,
      succeeded: 1,
      running: 0,
      slots_completed: 5,
      items: [
        {
          ...runningJob.items[0],
          status: 'succeeded',
          item_status: 'pending_human_review',
          review_verdict: 'pass',
          reviewed_slots: 5,
        },
      ],
    }

    let serverItems = [item]
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeList(serverItems))
    const latestSpy = vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(runningJob)
    const getJobSpy = vi.spyOn(main34Api, 'getBatchJob').mockImplementation(async () => {
      serverItems = [makeItem({ status: 'pending_human_review' })]
      return doneJob
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(latestSpy).toHaveBeenCalledWith('tb-job')
      expect(screen.getByTestId('batch-progress-banner')).toHaveTextContent(
        '已完成 2/5 格 · 进行中 1 件 · 排队 0 件',
      )
    })

    await waitFor(() => expect(getJobSpy).toHaveBeenCalledWith('tb-job', 'job-resume-1'), { timeout: 2500 })
    await waitFor(() => {
      expect(screen.getByText('已成功提交 1 件商品处理')).toBeInTheDocument()
      expect(screen.getByTestId('item-status-badge')).toHaveTextContent('待人工看图')
    })
  })

  it('falls back to the existing per-item loop when the server does not declare batch support', async () => {
    const store = makeStore({ id: 'tb-job', name: 'TB Job Store', platforms: ['taobao'] })
    const item = makeItem()
    let serverItems = [item]
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeList(serverItems, false))
    vi.spyOn(main34Api, 'generate').mockImplementation(async () => {
      serverItems = [makeItem({ status: 'pending_human_review' })]
      return serverItems[0]
    })
    vi.spyOn(main34Api, 'aiReview').mockResolvedValue({
      item: serverItems[0],
      candidate: {
        candidate_id: 'cand-1',
        item_id: item.item_id,
        task_id: null,
        image_path: '/tmp/cand-1.jpg',
        prompt_version: 'v1',
        model: 'pillow',
        reference_images: [],
        ai_review: null,
        human_review: null,
        download_url: '/x',
        created_at: new Date().toISOString(),
      },
      review: { verdict: 'pass', reasons: [] },
      reviews: [],
      auto_retry_eligible: true,
      auto_retried: false,
      parked: false,
    })
    const createSpy = vi.spyOn(main34Api, 'createBatchJob')

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('后台批处理测试款')).toBeInTheDocument())
    fireEvent.click(screen.getAllByRole('checkbox')[0])
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))

    await waitFor(() => {
      expect(main34Api.generate).toHaveBeenCalledWith('tb-job', 'item-job-1', {
        generation_method: 'ai',
        ai_mode: 'full_image',
        prompt_style: 'auto',
      })
    })
    expect(createSpy).not.toHaveBeenCalled()
  })

  it('resumes only on click and refreshes on SSE, polling only offline', async () => {
    const store = makeStore({ id: 'tb-job', name: 'TB Job Store', platforms: ['taobao'] })
    const item = makeItem()
    const interrupted = {
      job_id: 'job-before-restart', status: 'interrupted',
      total: 1, completed: 0, succeeded: 0, failed: 0, skipped: 0,
      items: [{
        id: item.id, item_id: item.item_id, status: 'interrupted', detail: null,
        item_status: item.status, review_verdict: null, auto_retry_count: 0,
      }],
    } as unknown as BatchJobOut
    const running: BatchJobOut = { ...interrupted, job_id: 'job-resumed', status: 'running', items: [] }
    const resumed = vi.spyOn(main34Api, 'resumeBatchJob').mockResolvedValue(running)
    const get = vi.spyOn(main34Api, 'getBatchJob').mockResolvedValue(running)
    vi.spyOn(main34Api, 'getItems').mockResolvedValue(makeList([item]))
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(interrupted)
    setBatchSseConnected(true)
    render(wrap(<MainImageWorkbench store={store} />))
    const resume = await screen.findByRole('button', { name: '继续未完成' })
    expect(resumed).not.toHaveBeenCalled()
    fireEvent.click(resume)
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1))
    expect(resumed).toHaveBeenCalledWith('tb-job', 'job-before-restart')

    vi.useFakeTimers()
    await act(async () => { await vi.advanceTimersByTimeAsync(3200) })
    expect(get).toHaveBeenCalledTimes(1)
    await act(async () => publishBatchProgress('another-job'))
    expect(get).toHaveBeenCalledTimes(1)
    await act(async () => publishBatchProgress('job-resumed'))
    expect(get).toHaveBeenCalledTimes(2)
    await act(async () => setBatchSseConnected(false))
    await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
    expect(get).toHaveBeenCalledTimes(4)
  })

  it('sends the toolbar choices in the snake_case keys the server reads', async () => {
    const store = makeStore({ id: 'tb-job', name: 'TB Job Store', platforms: ['taobao'] })
    const item = makeItem()
    const runningJob: BatchJobOut = {
      job_id: 'job-model',
      status: 'running',
      total: 1,
      completed: 0,
      succeeded: 0,
      failed: 0,
      skipped: 0,
      running: 1,
      queued: 0,
      slots_total: 5,
      slots_completed: 0,
      items: [
        {
          id: item.id,
          item_id: item.item_id,
          status: 'generating',
          detail: null,
          item_status: 'generating',
          review_verdict: null,
          auto_retry_count: 0,
          target_slots: 5,
          produced_slots: 0,
          reviewed_slots: 0,
        },
      ],
    }
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => makeList([item]))
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)
    const createSpy = vi.spyOn(main34Api, 'createBatchJob').mockResolvedValue(runningJob)
    vi.spyOn(main34Api, 'getBatchJob').mockResolvedValue(runningJob)
    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: ['auto/MiniMax-Image', 'acme:auto/MiniMax-Image'],
      default_generation_model: 'acme:auto/MiniMax-Image',
      provider_names: { acme: 'Acme' },
      model_labels: {
        'auto/MiniMax-Image': 'Magpie / MiniMax Image',
        'acme:auto/MiniMax-Image': 'Acme / MiniMax Image',
        'auto/gemini-3.8-flash': 'Magpie / Gemini 3.8 Flash',
      },
      review_models: ['auto/gemini-3.8-flash'],
      default_review_model: 'auto/gemini-3.8-flash',
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('后台批处理测试款')).toBeInTheDocument())

    await screen.findByRole('option', { name: '默认（Acme / MiniMax Image）' })
    expect(screen.getByRole('option', { name: 'Magpie / MiniMax Image' })).toBeInTheDocument()
    fireEvent.change(screen.getByTestId('ai-model-select'), {
      target: { value: 'acme:auto/MiniMax-Image' },
    })
    fireEvent.change(screen.getByTestId('review-model-select'), {
      target: { value: 'auto/gemini-3.8-flash' },
    })
    fireEvent.click(screen.getAllByRole('checkbox')[0])
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))

    await waitFor(() => expect(createSpy).toHaveBeenCalledTimes(1))
    expect(createSpy).toHaveBeenCalledWith('tb-job', {
      item_ids: [item.id],
      generation_method: 'ai',
      ai_mode: 'full_image',
      prompt_style: 'auto',
      ai_model: 'acme:auto/MiniMax-Image',
      review_model: 'auto/gemini-3.8-flash',
    })
  })
})
