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
import type { CandidateOut, Main34Item, WorkbenchListResponse, WritebackActionResponse } from '../types'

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

describe('Main 3:4 Workbench Frontend (Actions and Edge Cases)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('handleReadback surfaces human_required / not_run notice instead of pretending it completed', async () => {
    const store = makeStore({ id: 'tb-r', name: 'TB Store Readback', platforms: ['taobao'] })

    const mockItemPendingPublish: Main34Item = {
      id: 'm-pub',
      store_id: 'tb-r',
      item_id: 'item-pub-1',
      title: '高支纯棉商务长袖衬衫',
      source_images: ['https://example.com/shirt.jpg'],
      current_3_4_images: [],
      status: 'pending_publish',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: 'cand-pub',
        item_id: 'item-pub-1',
        task_id: null,
        image_path: '/tasks/t4/shirt_3x4.png',
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: null,
        human_review: { decision: 'approve' },
        download_url: '/api/stores/tb-r/main-3-4/candidates/cand-pub/download',
        created_at: new Date().toISOString(),
      },
      latest_writeback: {
        writeback_id: 'wb-pub',
        candidate_id: 'cand-pub',
        before_snapshot: {},
        after_snapshot: {},
        status: 'pending_publish',
        gate_resolution: 'resolved',
        gate_code: null,
        download_url: '/api/stores/tb-r/main-3-4/candidates/cand-pub/download',
        manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
        auto_reupload_allowed: true,
        error: null,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
    }

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-r',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 0,
        pending_writeback: 0,
        readback_failed: 0,
      },
      items: [mockItemPendingPublish],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)

    // Mock M14 real readback response when contract is unverified: gate_resolution='human_required', readback_status='not_run'
    const readbackSpy = vi.spyOn(main34Api, 'readback').mockResolvedValue({
      gate_resolution: 'human_required',
      readback_status: 'not_run',
      auto_reupload_allowed: false,
      gate: {
        code: 'UNVERIFIED_SESSION',
        resolution: 'human_required',
        detail: 'Qianniu writeback route is unverified; download candidate image and upload manually',
        download_url: '/api/stores/tb-r/main-3-4/candidates/cand-pub/download',
        manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
      },
      download_url: '/api/stores/tb-r/main-3-4/candidates/cand-pub/download',
      manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
      writeback: null,
      item: mockItemPendingPublish,
    })

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('高支纯棉商务长袖衬衫')).toBeInTheDocument()
    })

    // Inline pendingPublishNotice must be visible in table row
    expect(screen.getByText(/已在千牛素材位落位，请前往千牛页面点击「发布」/)).toBeInTheDocument()

    // Click "已发布，验证回读"
    const readbackBtn = screen.getByTestId('action-publish-btn')
    fireEvent.click(readbackBtn)

    await waitFor(() => {
      expect(readbackSpy).toHaveBeenCalledWith('tb-r', 'item-pub-1', { candidate_id: 'cand-pub' })
      // Crucial: User sees the gate.detail banner explaining that readback could not run
      expect(
        screen.getByText('Qianniu writeback route is unverified; download candidate image and upload manually'),
      ).toBeInTheDocument()
    })

    // Item must still NOT be marked as completed in status badge
    expect(screen.getByTestId('item-status-badge')).not.toHaveTextContent('已完成')
  })

  it('NEEDS_HUMAN AI verdict does NOT render as pass, empty AI review displays unreviewed notice, and completed item view is read-only', async () => {
    const store = makeStore({ id: 'tb-4', name: 'TB Store 4', platforms: ['taobao'] })

    const mockItemNeedsHuman: Main34Item = {
      id: 'm-nh',
      store_id: 'tb-4',
      item_id: 'item-nh-1',
      title: '高档真丝提花旗袍连衣裙',
      source_images: ['https://example.com/qipao.jpg'],
      current_3_4_images: [],
      status: 'pending_human_review',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: 'cand-nh',
        item_id: 'item-nh-1',
        task_id: null,
        image_path: '/tasks/t3/qipao_3x4.png',
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: {
          verdict: 'needs_human',
          reasons: ['vision_reviewer_unavailable'],
          vision: {
            verdict: 'needs_human',
            reasons: ['vision_reviewer_unavailable'],
            checks: [
              { key: 'subject_intact', passed: true },
              { key: 'text_matches_original', passed: null, reason: 'vision_reviewer_unavailable' },
            ],
          },
        },
        human_review: null,
        download_url: '/api/stores/tb-4/main-3-4/candidates/cand-nh/download',
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    }

    // Item with completely empty AI review (ai_review: null)
    const mockItemEmptyReview: Main34Item = {
      ...mockItemNeedsHuman,
      id: 'm-empty',
      item_id: 'item-empty-1',
      title: '纯手工编织羊绒围巾',
      latest_candidate: {
        ...mockItemNeedsHuman.latest_candidate!,
        candidate_id: 'cand-empty',
        ai_review: null,
      },
    }

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-4',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 2,
        pending_writeback: 0,
        readback_failed: 0,
      },
      items: [mockItemNeedsHuman, mockItemEmptyReview],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('高档真丝提花旗袍连衣裙')).toBeInTheDocument()
      expect(screen.getByText('纯手工编织羊绒围巾')).toBeInTheDocument()
    })

    // 1. In table row, needs_human renders "需人工 1" / "AI：需要人工检查", NOT "AI：通过" or "AI 通过"
    expect(screen.getAllByText(/需人工 1|AI：需要人工检查/).length).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText(/AI：通过|AI 通过/)).toBeNull()

    // 2. Open modal for empty review item -> must display "未执行 AI 审核，需人工核对", NO fake check bullets
    const reviewBtns = screen.getAllByTestId('action-review-btn')
    fireEvent.click(reviewBtns[1]) // click empty review item

    expect(screen.getByText('未执行 AI 审核，需人工核对')).toBeInTheDocument()
    // Must NOT render affirmative checks
    expect(screen.queryByText('✓')).toBeNull()

    // Close modal
    fireEvent.click(screen.getByRole('button', { name: '关闭' }))

    // 3. Completed item (status: 'done') view is read-only
    const mockItemDone: Main34Item = {
      ...mockItemNeedsHuman,
      id: 'm-done',
      item_id: 'item-done-1',
      status: 'done',
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      ...mockResponse,
      items: [mockItemDone],
    })

    // Re-render
    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByText('查看结果')).toBeInTheDocument()
    })

    // Click "查看结果"
    fireEvent.click(screen.getByText('查看结果'))

    // In read-only mode, header says "查看结果（只读）"
    expect(screen.getByText('查看结果（只读）')).toBeInTheDocument()
    // Approve and reject buttons must NOT be present
    expect(screen.queryByRole('button', { name: '确认这张' })).toBeNull()
    expect(screen.queryByRole('button', { name: '退回这张' })).toBeNull()
    expect(screen.queryByRole('button', { name: '全部确认' })).toBeNull()
    expect(screen.queryByRole('button', { name: '退回所选' })).toBeNull()
  })

  it('generate route is called for missing_3_4 and retry is called for ai_rejected', async () => {
    const store = makeStore({ id: 'tb-5', name: 'TB Store 5', platforms: ['taobao'] })

    const mockItemMissing: Main34Item = {
      id: 'm-miss',
      store_id: 'tb-5',
      item_id: 'item-miss-1',
      title: '棉麻短袖休闲衬衫',
      source_images: ['https://example.com/shirt.jpg'],
      current_3_4_images: [],
      status: 'missing_3_4',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: null,
      latest_writeback: null,
    }

    const mockItemRejected: Main34Item = {
      id: 'm-rej',
      store_id: 'tb-5',
      item_id: 'item-rej-1',
      title: '羊毛防寒保暖手套',
      source_images: ['https://example.com/gloves.jpg'],
      current_3_4_images: [],
      status: 'ai_rejected',
      auto_retry_count: 1,
      max_auto_retries: 2,
      last_error: 'subject_intact failed',
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: null,
      latest_writeback: null,
    }

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-5',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {
        missing_3_4: 1,
        generating: 0,
        ai_rejected: 1,
        pending_human_review: 0,
        pending_writeback: 0,
        readback_failed: 0,
      },
      items: [mockItemMissing, mockItemRejected],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)
    const generateSpy = vi.spyOn(main34Api, 'generate').mockResolvedValue({
      ...mockItemMissing,
      status: 'generating',
    })
    const retrySpy = vi.spyOn(main34Api, 'retry').mockResolvedValue({
      ...mockItemRejected,
      status: 'generating',
    })

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('棉麻短袖休闲衬衫')).toBeInTheDocument()
      expect(screen.getByText('羊毛防寒保暖手套')).toBeInTheDocument()
    })

    // Click "生成" on missing_3_4 item
    const generateBtn = screen.getByRole('button', { name: '生成' })
    fireEvent.click(generateBtn)

    await waitFor(() => {
      // Must call /generate on missing_3_4
      expect(generateSpy).toHaveBeenCalledWith('tb-5', 'item-miss-1', {
        generation_method: 'ai',
        ai_mode: 'full_image',
        prompt_style: 'auto',
      })
      // Must NOT call /retry on missing_3_4
      expect(retrySpy).not.toHaveBeenCalled()
    })

    // Click "重新生成" on ai_rejected item
    const regenerateBtn = screen.getByRole('button', { name: '重新生成' })
    fireEvent.click(regenerateBtn)

    await waitFor(() => {
      // Must call /retry on ai_rejected
      expect(retrySpy).toHaveBeenCalledWith('tb-5', 'item-rej-1', {
        generation_method: 'ai',
        ai_mode: 'full_image',
        prompt_style: 'auto',
      })
    })
  })

  it('P2-2 negative control: handleBatchGenerate includes skipped count in banner when selecting ineligible rows', async () => {
    const store = makeStore({ id: 'tb-batch', name: 'TB Batch Store', platforms: ['taobao'] })

    const itemMissing: Main34Item = {
      id: 'item-m',
      store_id: 'tb-batch',
      item_id: 'id-m',
      title: '商品1-缺图',
      source_images: [],
      current_3_4_images: [],
      status: 'missing_3_4',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: null,
      latest_writeback: null,
    }

    const itemHumanReview: Main34Item = {
      id: 'item-h',
      store_id: 'tb-batch',
      item_id: 'id-h',
      title: '商品2-待人工',
      source_images: [],
      current_3_4_images: [],
      status: 'pending_human_review',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: null,
      latest_writeback: null,
    }

    const itemDone: Main34Item = {
      id: 'item-d',
      store_id: 'tb-batch',
      item_id: 'id-d',
      title: '商品3-已完成',
      source_images: [],
      current_3_4_images: [],
      status: 'done',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: null,
      latest_writeback: null,
    }

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-batch',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {
        missing_3_4: 1,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 1,
        pending_writeback: 0,
        readback_failed: 0,
        done: 1,
      },
      items: [itemMissing, itemHumanReview, itemDone],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)
    const generateSpy = vi.spyOn(main34Api, 'generate').mockResolvedValue({
      ...itemMissing,
      status: 'generating',
    })
    const retrySpy = vi.spyOn(main34Api, 'retry')

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('商品1-缺图')).toBeInTheDocument()
      expect(screen.getByText('商品2-待人工')).toBeInTheDocument()
      expect(screen.getByText('商品3-已完成')).toBeInTheDocument()
    })

    // Click "select all" checkbox
    const selectAllCheckbox = screen.getAllByRole('checkbox')[0]
    fireEvent.click(selectAllCheckbox)

    // Click "批量生成"
    const batchBtn = screen.getByRole('button', { name: '批量生成' })
    fireEvent.click(batchBtn)

    await waitFor(() => {
      // Must submit the missing_3_4 item
      expect(generateSpy).toHaveBeenCalledWith('tb-batch', 'id-m', {
        generation_method: 'ai',
        ai_mode: 'full_image',
        prompt_style: 'auto',
      })
      // Must NOT submit or retry items 2 and 3
      expect(retrySpy).not.toHaveBeenCalled()
      // Crucial: Banner shows submitted count and skipped count (negative control)
      expect(screen.getByText(/已提交 1 件，跳过 2 件（状态不允许）/)).toBeInTheDocument()
    })
  })

  it('P2-1 verification: action-publish-btn busy state uses verifying text and does not contain 发布', async () => {
    const store = makeStore({ id: 'tb-p2', name: 'TB P2 Store', platforms: ['taobao'] })

    const mockItemPendingPublish: Main34Item = {
      id: 'm-p2',
      store_id: 'tb-p2',
      item_id: 'id-p2',
      title: '高弹透气运动裤',
      source_images: [],
      current_3_4_images: [],
      status: 'pending_publish',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: 'cand-p2',
        item_id: 'id-p2',
        task_id: null,
        image_path: '/tasks/p2/out.png',
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: null,
        human_review: null,
        download_url: '/download',
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-p2',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {},
      items: [mockItemPendingPublish],
    })

    // Create a delayed promise to inspect the button during busy state
    let resolveReadback!: (val: WritebackActionResponse) => void
    const readbackPromise = new Promise<WritebackActionResponse>(resolve => {
      resolveReadback = resolve
    })
    vi.spyOn(main34Api, 'readback').mockImplementation(() => readbackPromise)

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('高弹透气运动裤')).toBeInTheDocument()
    })

    const readbackBtn = screen.getByTestId('action-publish-btn')
    expect(readbackBtn).toHaveTextContent('已发布，验证回读')

    // Click to enter busy state
    fireEvent.click(readbackBtn)

    // While busy:
    expect(readbackBtn).toHaveTextContent('正在回读…')
    // P2-1 check: Must NOT contain "发布" in busy state!
    expect(readbackBtn.textContent).not.toContain('发布')

    // Resolve readback to clean up
    resolveReadback({
      gate_resolution: 'resolved',
      readback_status: 'matched',
      auto_reupload_allowed: true,
      manual_upload_url: 'https://myseller.taobao.com',
      item: { ...mockItemPendingPublish, status: 'done' },
    })

    await waitFor(() => {
      expect(readbackBtn).not.toBeDisabled()
    })
  })

  it('batch-approve-btn approves only pending_human_review items, excludes occupied 1:1 square candidates, and handles empty eligible selection', async () => {
    const store = makeStore({ id: 'tb-bapp', name: 'TB Batch Approve', platforms: ['taobao'] })
    const makeCand = (id: string, itemId: string, slotIndex: number, aspect: '3:4' | '1:1' = '3:4'): CandidateOut => ({
      candidate_id: id,
      item_id: itemId,
      task_id: null,
      image_path: `/tasks/t/${id}.jpg`,
      prompt_version: 'v1',
      model: 'gemini-3.1',
      reference_images: [`https://example.com/s${slotIndex}.jpg`],
      ai_review: { verdict: 'pass', reasons: [] },
      human_review: null,
      download_url: `/api/stores/tb-bapp/main-3-4/candidates/${id}/download`,
      created_at: new Date().toISOString(),
      slot_index: slotIndex,
      source_index: slotIndex,
      target_aspect: aspect,
    })

    const c1a = makeCand('cand-a1', 'id-a', 1, '3:4')
    const c1b = makeCand('cand-a2', 'id-a', 2, '3:4')
    const c1SquareOccupied = makeCand('cand-a-sq1', 'id-a', 1, '1:1')
    const itemReview1: Main34Item = {
      id: 'row-a',
      store_id: 'tb-bapp',
      item_id: 'id-a',
      title: '批量确认商品1',
      source_images: ['https://example.com/s1.jpg', 'https://example.com/s2.jpg'],
      current_3_4_images: [],
      status: 'pending_human_review',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: c1a,
      candidates: [c1a, c1b, c1SquareOccupied],
      latest_writeback: null,
    }

    const c2 = makeCand('cand-b1', 'id-b', 1, '3:4')
    const itemReview2: Main34Item = {
      id: 'row-b',
      store_id: 'tb-bapp',
      item_id: 'id-b',
      title: '批量确认商品2',
      source_images: ['https://example.com/b1.jpg'],
      current_3_4_images: [],
      status: 'pending_human_review',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: c2,
      candidates: [c2],
      latest_writeback: null,
    }

    const itemMissing: Main34Item = {
      id: 'row-c',
      store_id: 'tb-bapp',
      item_id: 'id-c',
      title: '缺图商品3',
      source_images: ['https://example.com/c1.jpg'],
      current_3_4_images: [],
      status: 'missing_3_4',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: null,
      latest_writeback: null,
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-bapp',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_human_review: 2, missing_3_4: 1 },
      items: [itemReview1, itemReview2, itemMissing],
    })
    const submitSpy = vi.spyOn(main34Api, 'submitHumanReview').mockImplementation(async (_sid, itemId) => ({
      ...(itemId === 'id-a' ? itemReview1 : itemReview2),
      status: 'pending_writeback',
    }))

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByText('批量确认商品1')).toBeInTheDocument()
      expect(screen.getByText('缺图商品3')).toBeInTheDocument()
    })

    expect(screen.queryByTestId('batch-approve-btn')).toBeNull()

    // Select only the ineligible missing_3_4 row first -> shows batchApproveNone without API call
    const checkboxes = screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[3])
    const approveBtn = await screen.findByTestId('batch-approve-btn')
    fireEvent.click(approveBtn)

    await waitFor(() => {
      expect(screen.getByText('所选商品中没有待人工看图项')).toBeInTheDocument()
    })
    expect(submitSpy).not.toHaveBeenCalled()

    // Select all 3 items and batch approve -> approves only the 2 pending_human_review items
    fireEvent.click(checkboxes[0])
    fireEvent.click(screen.getByTestId('batch-approve-btn'))

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledTimes(2)
      expect(screen.getByText('已确认 2 件商品，进入待补图')).toBeInTheDocument()
    })
    expect(submitSpy).toHaveBeenNthCalledWith(1, 'tb-bapp', 'id-a', {
      decision: 'approve',
      candidate_ids: ['cand-a1', 'cand-a2'],
      checklist: { check1: true, check2: true, check3: true },
    })
    expect(submitSpy).toHaveBeenNthCalledWith(2, 'tb-bapp', 'id-b', {
      decision: 'approve',
      candidate_ids: ['cand-b1'],
      checklist: { check1: true, check2: true, check3: true },
    })
  })

})
