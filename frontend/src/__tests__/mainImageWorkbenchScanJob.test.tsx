import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from '../i18n'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { main34Api } from '../api'
import type { Main34Item, ScanJobOut, Store } from '../types'

function wrap(ui: React.ReactElement) {
  return <I18nextProvider i18n={i18n}>{ui}</I18nextProvider>
}

const makeStore = (id = 'tb-scan-1', name = '测试店铺'): Store => ({
  id,
  name,
  platforms: ['taobao'],
  countries: ['CN'],
  browser_backend: 'chrome',
  browser_config: {},
  ziniao_account_id: null,
  browser_oauth: null,
  platform_countries: {},
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
})

const makeItem = (id: string, title: string): Main34Item => ({
  id: `row-${id}`,
  store_id: 'tb-scan-1',
  item_id: id,
  title,
  source_images: ['https://img.alicdn.com/a.jpg'],
  current_3_4_images: [],
  shelf_status: 'on_sale',
  status: 'missing_3_4',
  auto_retry_count: 0,
  max_auto_retries: 2,
  last_error: null,
  last_scanned_at: '2026-11-30T11:31:00Z',
  created_at: '2026-11-30T11:31:00Z',
  updated_at: '2026-11-30T11:31:00Z',
  latest_candidate: null,
  candidates: [],
  slot_states: [],
  latest_writeback: null,
})

const makeScanJob = (overrides: Partial<ScanJobOut> = {}): ScanJobOut => ({
  job_id: 'scan-job-1',
  store_id: 'tb-scan-1',
  status: 'running',
  phase: 'scanning_pages',
  mode: 'auto',
  start_page: 1,
  last_completed_page: 1,
  next_page: 2,
  pages_scanned: 1,
  total_pages: 62,
  total_items: 1221,
  page_size: 20,
  persisted_count: 20,
  resumable: false,
  created_at: '2026-11-30T11:31:00Z',
  updated_at: '2026-11-30T11:31:05Z',
  completed_at: null,
  ...overrides,
})

describe('MainImageWorkbench background scan jobs', () => {
  beforeEach(async () => {
    vi.restoreAllMocks()
    await i18n.changeLanguage('zh')
    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: [],
      default_generation_model: '',
      review_models: [],
      default_review_model: '',
    })
    vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('starts a background scan job, shows incremental progress and refreshes items on completion', async () => {
    const store = makeStore()
    let listCalls = 0
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => {
      listCalls += 1
      return {
        store_id: store.id,
        supported: true,
        platforms: ['taobao'],
        batch_jobs_supported: true,
        scan_jobs_supported: true,
        last_scanned_at: listCalls > 1 ? '2026-11-30T11:35:00Z' : null,
        counts: { missing_3_4: listCalls > 1 ? 1 : 0 },
        shelf_counts: { on_sale: listCalls > 1 ? 1 : 0, in_stock: 0, delisted: 0, total: listCalls > 1 ? 1 : 0 },
        total: listCalls > 1 ? 1 : 0,
        items: listCalls > 1 ? [makeItem('100001', '长盘点测试商品')] : [],
      }
    })
    vi.spyOn(main34Api, 'getLatestScanJob').mockResolvedValue(null)
    const createSpy = vi.spyOn(main34Api, 'createScanJob').mockResolvedValue(
      makeScanJob({ status: 'queued', phase: 'preparing', last_completed_page: null, persisted_count: 0, total_pages: null, total_items: null }),
    )
    const getSpy = vi.spyOn(main34Api, 'getScanJob')
      .mockResolvedValueOnce(makeScanJob({ status: 'running', last_completed_page: 28, next_page: 29, persisted_count: 560 }))
      .mockResolvedValueOnce(makeScanJob({
        status: 'completed',
        phase: 'done',
        last_completed_page: 62,
        next_page: null,
        persisted_count: 1221,
        completed_at: '2026-11-30T11:35:00Z',
      }))

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByRole('button', { name: /重新盘点/ })).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: /重新盘点/ }))

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(store.id, { mode: 'auto', resume: false })
      expect(getSpy).toHaveBeenCalled()
    }, { timeout: 5000 })

    await waitFor(() => {
      expect(screen.getByText('长盘点测试商品')).toBeInTheDocument()
      expect(screen.getByText(/盘点完成：已同步 1221 件商品/)).toBeInTheDocument()
    }, { timeout: 5000 })
  })

  it('surfaces a resumable checkpoint on load and resumes from next_page when clicked', async () => {
    const store = makeStore()
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: store.id,
      supported: true,
      platforms: ['taobao'],
      batch_jobs_supported: true,
      scan_jobs_supported: true,
      last_scanned_at: '2026-11-30T11:31:13Z',
      counts: { missing_3_4: 363 },
      shelf_counts: { on_sale: 0, in_stock: 0, delisted: 0, total: 560 },
      total: 560,
      items: [makeItem('100001', '已保存商品')],
    })
    vi.spyOn(main34Api, 'getLatestScanJob').mockResolvedValue(
      makeScanJob({
        job_id: 'checkpoint-tb-scan',
        status: 'interrupted',
        last_completed_page: 28,
        next_page: 29,
        persisted_count: 560,
        total_items: 1221,
        total_pages: 62,
        resumable: true,
      }),
    )
    const createSpy = vi.spyOn(main34Api, 'createScanJob').mockResolvedValue(
      makeScanJob({
        job_id: 'scan-resume-2',
        status: 'completed',
        phase: 'done',
        start_page: 29,
        last_completed_page: 62,
        next_page: null,
        persisted_count: 1221,
        total_items: 1221,
        resumable: false,
        completed_at: '2026-11-30T11:40:00Z',
      }),
    )

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('scan-resume-banner')).toBeInTheDocument())
    expect(screen.getByTestId('scan-resume-banner')).toHaveTextContent('第 29 页')
    expect(screen.getByTestId('scan-resume-banner')).toHaveTextContent('560/1221')

    fireEvent.click(screen.getByTestId('resume-scan-job-btn'))
    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(store.id, { mode: 'auto', resume: true })
      expect(screen.queryByTestId('scan-resume-banner')).not.toBeInTheDocument()
    })
  })

  it('recovers an in-flight scan job on mount, survives a transient poll error, and isolates store switches', async () => {
    const storeA = makeStore('tb-scan-a', 'A 店铺')
    const storeB = makeStore('tb-scan-b', 'B 店铺')
    vi.spyOn(main34Api, 'getItems').mockImplementation(async (storeId) => ({
      store_id: storeId,
      supported: true,
      platforms: ['taobao'],
      batch_jobs_supported: true,
      scan_jobs_supported: true,
      last_scanned_at: null,
      counts: {},
      shelf_counts: { on_sale: 0, in_stock: 0, delisted: 0, total: 0 },
      total: 0,
      items: [],
    }))
    vi.spyOn(main34Api, 'getLatestScanJob').mockImplementation(async (storeId) => {
      if (storeId === storeA.id) {
        return makeScanJob({ job_id: 'scan-a', store_id: storeA.id, status: 'running', last_completed_page: 5, next_page: 6, persisted_count: 100 })
      }
      return null
    })
    const pollSpy = vi.spyOn(main34Api, 'getScanJob')
      .mockRejectedValueOnce(new Error('temporary network error'))
      .mockResolvedValueOnce(makeScanJob({
        job_id: 'scan-a',
        store_id: storeA.id,
        status: 'completed',
        phase: 'done',
        last_completed_page: 62,
        next_page: null,
        persisted_count: 1221,
        completed_at: '2026-11-30T11:45:00Z',
      }))

    const { rerender } = render(wrap(<MainImageWorkbench store={storeA} />))
    await waitFor(() => expect(screen.getByTestId('scan-progress-banner')).toBeInTheDocument())
    await waitFor(() => expect(pollSpy).toHaveBeenCalledTimes(2), { timeout: 6000 })
    await waitFor(() => expect(screen.getByText(/盘点完成：已同步 1221 件商品/)).toBeInTheDocument())

    rerender(wrap(<MainImageWorkbench store={storeB} />))
    await waitFor(() => expect(screen.queryByTestId('scan-progress-banner')).not.toBeInTheDocument())
    expect(screen.queryByText(/盘点完成：已同步 1221 件商品/)).not.toBeInTheDocument()
  })

  it('offers one-click browser launch when scan stops on login_required', async () => {
    const store = makeStore('tb-login-1', '登录测试店')
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: store.id,
      supported: true,
      platforms: ['taobao'],
      batch_jobs_supported: true,
      scan_jobs_supported: true,
      last_scanned_at: null,
      counts: {},
      shelf_counts: { on_sale: 0, in_stock: 0, delisted: 0, total: 0 },
      total: 0,
      items: [],
    })
    vi.spyOn(main34Api, 'getLatestScanJob').mockResolvedValue(
      makeScanJob({
        job_id: 'scan-login',
        store_id: store.id,
        status: 'login_required',
        error_code: 'LOGIN_REQUIRED',
        last_completed_page: 28,
        next_page: 29,
        persisted_count: 560,
        resumable: true,
      }),
    )

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('resume-open-browser-btn')).toBeInTheDocument())
    expect(screen.getByTestId('workbench-open-browser-btn')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '开始处理' })).not.toBeInTheDocument()
  })
})
