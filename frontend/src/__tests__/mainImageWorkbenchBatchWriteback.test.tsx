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
import { api, main34Api } from '../api'
import type { Main34Item } from '../types'

// Setup i18n instance for testing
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

describe('Main 3:4 Workbench Frontend (Batch Writeback)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('batch-writeback-btn submits all selected pending_writeback items and handles ineligible selections', async () => {
    const store = makeStore({ id: 'tb-bwb-ok', name: 'TB Batch WB OK', platforms: ['taobao'] })
    const makeWbItem = (id: string, itemId: string, candId: string, status: Main34Item['status']): Main34Item => ({
      id,
      store_id: 'tb-bwb-ok',
      item_id: itemId,
      title: `批量补图-${itemId}`,
      source_images: ['https://example.com/1.jpg'],
      current_3_4_images: [],
      status,
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: candId,
        item_id: itemId,
        task_id: null,
        image_path: `/tasks/t/${candId}.jpg`,
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: { verdict: 'pass', reasons: [] },
        human_review: { decision: 'approve' },
        download_url: `/download/${candId}`,
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    })

    const wb1 = makeWbItem('wb-1', 'item-wb-1', 'cand-wb-1', 'pending_writeback')
    const wb2 = makeWbItem('wb-2', 'item-wb-2', 'cand-wb-2', 'pending_writeback')
    const doneItem = makeWbItem('wb-3', 'item-wb-3', 'cand-wb-3', 'done')

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-bwb-ok',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 2, done: 1 },
      items: [wb1, wb2, doneItem],
    })
    vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: 'item-wb-1', slots: [] })
    const writebackSpy = vi.spyOn(main34Api, 'writeback').mockImplementation(async (_sid, itemId) => ({
      gate_resolution: 'resolved',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      manual_upload_url: 'https://myseller.taobao.com',
      writeback: null,
      item: itemId === 'item-wb-1' ? wb1 : wb2,
    }))

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByText('批量补图-item-wb-1')).toBeInTheDocument()
      expect(screen.getByText('批量补图-item-wb-3')).toBeInTheDocument()
    })

    // Select only the done item -> batchWritebackNone
    const checkboxes = screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[3])
    fireEvent.click(await screen.findByTestId('batch-writeback-btn'))

    await waitFor(() => {
      expect(screen.getByText('所选商品中没有待补图项')).toBeInTheDocument()
    })
    expect(writebackSpy).not.toHaveBeenCalled()

    // Select all 3 items -> only the 2 pending_writeback items are written back
    fireEvent.click(checkboxes[0])
    fireEvent.click(screen.getByTestId('batch-writeback-btn'))

    await waitFor(() => {
      expect(writebackSpy).toHaveBeenCalledTimes(2)
      expect(screen.getByText('已提交 2 件补图到千牛，请在千牛页面确认发布')).toBeInTheDocument()
    })
    expect(writebackSpy).toHaveBeenNthCalledWith(1, 'tb-bwb-ok', 'item-wb-1', { candidate_id: 'cand-wb-1' })
    expect(writebackSpy).toHaveBeenNthCalledWith(2, 'tb-bwb-ok', 'item-wb-2', { candidate_id: 'cand-wb-2' })
  })

  it('batch-writeback-btn pauses immediately on first human_required challenge, reports succeeded count, triggers challenge popup + polling, and keeps remaining items selected', async () => {
    const store = makeStore({ id: 'tb-bwb-pause', name: 'TB Batch WB Pause', platforms: ['taobao'] })
    const makeWbItem = (idx: number): Main34Item => ({
      id: `p-row-${idx}`,
      store_id: 'tb-bwb-pause',
      item_id: `p-item-${idx}`,
      title: `风控中断测试-${idx}`,
      source_images: ['https://example.com/1.jpg'],
      current_3_4_images: [],
      status: 'pending_writeback',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: `p-cand-${idx}`,
        item_id: `p-item-${idx}`,
        task_id: null,
        image_path: `/tasks/t/p-${idx}.jpg`,
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: { verdict: 'pass', reasons: [] },
        human_review: { decision: 'approve' },
        download_url: `/download/p-cand-${idx}`,
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    })

    const items = [makeWbItem(1), makeWbItem(2), makeWbItem(3)]
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-bwb-pause',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 3 },
      items,
    })
    vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: 'p-item-1', slots: [] })
    const writebackSpy = vi
      .spyOn(main34Api, 'writeback')
      .mockResolvedValueOnce({
        gate_resolution: 'resolved',
        readback_status: 'not_run',
        auto_reupload_allowed: true,
        manual_upload_url: 'https://myseller.taobao.com',
        writeback: null,
        item: items[0],
      })
      .mockResolvedValueOnce({
        gate_resolution: 'human_required',
        readback_status: 'not_run',
        auto_reupload_allowed: true,
        gate: {
          code: 'security_check_required',
          resolution: 'human_required',
          detail: '触发滑块风控',
        },
        manual_upload_url: 'https://myseller.taobao.com',
        writeback: null,
        item: items[1],
      })
    const openSpy = vi.spyOn(main34Api, 'openChallenge').mockResolvedValue({ opened: true })
    const statusSpy = vi
      .spyOn(main34Api, 'challengeStatus')
      .mockResolvedValueOnce({ challenged: false, cleared: true })
    const browserPostSpy = vi.spyOn(api, 'post')

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByText('风控中断测试-1')).toBeInTheDocument()
      expect(screen.getByText('风控中断测试-3')).toBeInTheDocument()
    })

    fireEvent.click(screen.getAllByRole('checkbox')[0])
    const batchWbBtn = await screen.findByTestId('batch-writeback-btn')

    vi.useFakeTimers()
    try {
      await act(async () => {
        fireEvent.click(batchWbBtn)
      })

      // Must stop after item 2 without calling writeback for item 3
      expect(writebackSpy).toHaveBeenCalledTimes(2)
      expect(writebackSpy).toHaveBeenNthCalledWith(1, 'tb-bwb-pause', 'p-item-1', { candidate_id: 'p-cand-1' })
      expect(writebackSpy).toHaveBeenNthCalledWith(2, 'tb-bwb-pause', 'p-item-2', { candidate_id: 'p-cand-2' })

      expect(openSpy).toHaveBeenCalledTimes(1)
      expect(openSpy).toHaveBeenCalledWith('tb-bwb-pause')
      expect(browserPostSpy).not.toHaveBeenCalled()

      // Banner includes succeeded count, remaining count, gate detail, and opened challenge hint
      expect(
        screen.getByText(
          '已提交 1 件，因千牛需要人工验证已暂停（剩余 2 件未写入）：触发滑块风控 · 已打开验证页，请在浏览器里拖动滑块，我会自动检测结果',
        ),
      ).toBeInTheDocument()
      // Succeeded item 1 deselected; 2 remaining items stay selected for retry
      expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 2 件（跨页）')

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
      expect(statusSpy).toHaveBeenCalledTimes(1)
      expect(screen.getByText('验证已通过，可以重试上传')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('batch-writeback-btn stops on session_unavailable and opens store browser directly without openChallenge', async () => {
    const store = makeStore({ id: 'tb-bwb-login', name: 'TB Batch WB Login', platforms: ['taobao'] })
    const makeWbItem = (idx: number): Main34Item => ({
      id: `l-row-${idx}`,
      store_id: 'tb-bwb-login',
      item_id: `l-item-${idx}`,
      title: `登录中断测试-${idx}`,
      source_images: ['https://example.com/1.jpg'],
      current_3_4_images: [],
      status: 'pending_writeback',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: `l-cand-${idx}`,
        item_id: `l-item-${idx}`,
        task_id: null,
        image_path: `/tasks/t/l-${idx}.jpg`,
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: { verdict: 'pass', reasons: [] },
        human_review: { decision: 'approve' },
        download_url: `/download/l-cand-${idx}`,
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    })

    const items = [makeWbItem(1), makeWbItem(2)]
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-bwb-login',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 2 },
      items,
    })
    vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: 'l-item-1', slots: [] })
    const writebackSpy = vi.spyOn(main34Api, 'writeback').mockResolvedValueOnce({
      gate_resolution: 'human_required',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      gate: {
        code: 'session_unavailable',
        resolution: 'human_required',
        detail: '千牛登录态已失效',
      },
      manual_upload_url: 'https://myseller.taobao.com',
      writeback: null,
      item: items[0],
    })
    const openSpy = vi.spyOn(main34Api, 'openChallenge')
    const browserPostSpy = vi.spyOn(api, 'post').mockResolvedValue({ ok: true })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByText('登录中断测试-1')).toBeInTheDocument()
      expect(screen.getByText('登录中断测试-2')).toBeInTheDocument()
    })

    fireEvent.click(screen.getAllByRole('checkbox')[0])
    fireEvent.click(await screen.findByTestId('batch-writeback-btn'))

    await waitFor(() => {
      expect(writebackSpy).toHaveBeenCalledTimes(1)
      expect(browserPostSpy).toHaveBeenCalledWith('/api/stores/tb-bwb-login/browser/start?open_home=1')
    })
    expect(openSpy).not.toHaveBeenCalled()
    const banner = screen
      .getByText('已提交 0 件，因千牛需要人工验证已暂停（剩余 2 件未写入）：千牛登录态已失效')
      .closest('div')!
    expect(banner.className).toContain('bg-red-50')
  })
})
