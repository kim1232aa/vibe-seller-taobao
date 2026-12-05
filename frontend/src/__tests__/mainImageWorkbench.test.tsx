import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { TasksView, type TasksViewProps } from '../views/TasksView'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { createDraftStore } from '../lib/draftStore'
import { api, main34Api } from '../api'
import type { CandidateOut, Main34Item, WorkbenchListResponse } from '../types'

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

const BASE_TASKSVIEW_PROPS: TasksViewProps = {
  isMobile: false,
  onOpenNav: vi.fn(),
  taskPanelActive: true,
  taskPanelTitle: 'Test Store',
  tasks: [],
  tasksLoading: false,
  selectedTask: null,
  steps: [],
  screenshots: {},
  logs: [],
  agentMessages: [],
  todoItems: [],
  pendingQuestions: null,
  conversationItems: [],
  selectedAnswers: {},
  otherInputs: {},
  showOtherInput: {},
  chatDraft: createDraftStore(),
  chatAttachments: [],
  setChatAttachments: vi.fn(),
  sendChatMessage: vi.fn(),
  stopAgent: vi.fn(),
  retryTask: vi.fn(),
  continueTask: vi.fn(),
  deleteTask: vi.fn(),
  debugMode: false,
  setDebugMode: vi.fn(),
  selectTask: vi.fn(),
  setSelectedTask: vi.fn(),
  setTasks: vi.fn(),
  selectAnswer: vi.fn(),
  setAnswer: vi.fn(),
  toggleOtherInput: vi.fn(),
  setOtherAnswer: vi.fn(),
  submitAllAnswers: vi.fn(),
  submitImageDecision: vi.fn(),
  profiles: [],
  setEditingProfile: vi.fn(),
  setShowProfileModal: vi.fn(),
  questionBannerRef: { current: null },
  currentUser: {
    id: 'u1',
    username: 'tester',
    email: null,
    role: 'admin',
    is_active: true,
    avatar_url: null,
    plan_mode_default: false,
    debug_mode: false,
    default_profile_id: 'default',
    sync_profile_to_schedules: false,
    created_at: '',
  },
  showAllTasks: false,
  openCreateModal: vi.fn(),
  taskSubTab: 'onetime',
  setTaskSubTab: vi.fn(),
  schedules: [],
  selectedSchedule: null,
  scheduleTasks: [],
  showCreateSchedule: false,
  setShowCreateSchedule: vi.fn(),
  selectSchedule: vi.fn(),
  deleteSchedule: vi.fn(),
  toggleSchedulePause: vi.fn(),
  triggerSchedule: vi.fn(),
  replanSchedule: vi.fn(),
  setSelectedSchedule: vi.fn(),
  closeSchedule: vi.fn(),
  onScheduleUpdated: vi.fn(),
  selectedStore: null,
  stores: [],
}

describe('Main 3:4 Workbench Frontend (Tab and Core Workflow)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('the tab is hidden for a non-taobao store and shown for a taobao store (including platform_countries and case-insensitivity), and switching from scheduled to main_image mounts workbench', async () => {
    // 1. Non-taobao store (e.g. Amazon)
    const amazonStore = makeStore({
      id: 'store-amazon',
      name: 'Amazon US Store',
      platforms: ['amazon'],
    })

    const { rerender } = render(
      wrap(
        <TasksView
          {...BASE_TASKSVIEW_PROPS}
          selectedStore={amazonStore}
          stores={[amazonStore]}
        />,
      ),
    )

    // The "主图补齐" tab must NOT be visible
    expect(screen.queryByRole('button', { name: '主图补齐' })).toBeNull()

    // 2. Taobao store with uppercase / platform_countries fallback
    const taobaoStore = makeStore({
      id: 'store-tb',
      name: 'Taobao Flagship Store',
      platforms: [],
      platform_countries: { Taobao: ['CN'] },
    })

    const setTaskSubTabMock = vi.fn()
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'store-tb',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: null,
      counts: {},
      items: [],
    })

    rerender(
      wrap(
        <TasksView
          {...BASE_TASKSVIEW_PROPS}
          selectedStore={taobaoStore}
          stores={[taobaoStore]}
          taskSubTab="scheduled"
          setTaskSubTab={setTaskSubTabMock}
        />,
      ),
    )

    // The "主图补齐" tab MUST be visible
    const mainTabBtn = screen.getByRole('button', { name: '主图补齐' })
    expect(mainTabBtn).toBeInTheDocument()

    // 3. Click "主图补齐" from "scheduled" tab -> must call setTaskSubTab('onetime')
    fireEvent.click(mainTabBtn)
    expect(setTaskSubTabMock).toHaveBeenCalledWith('onetime')

    // 4. Re-render with controlled taskSubTab="onetime" to confirm workbench mounts
    rerender(
      wrap(
        <TasksView
          {...BASE_TASKSVIEW_PROPS}
          selectedStore={taobaoStore}
          stores={[taobaoStore]}
          taskSubTab="onetime"
          setTaskSubTab={setTaskSubTabMock}
        />,
      ),
    )

    // Click "主图补齐" to ensure active tab
    fireEvent.click(screen.getByRole('button', { name: '主图补齐' }))

    await waitFor(() => {
      // MainImageWorkbench is mounted: search placeholder and rescan button present
      expect(screen.getByPlaceholderText('搜索：商品名 / 商品ID')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /重新盘点/ })).toBeInTheDocument()
      // Never scanned store displays "未盘点"
      expect(screen.getByText(/未盘点/)).toBeInTheDocument()
    })
  })

  it('confirming a candidate does not trigger the writeback request', async () => {
    const store = makeStore({ id: 'tb-1', name: 'TB Store', platforms: ['taobao'] })

    const mockItem: Main34Item = {
      id: 'm1',
      store_id: 'tb-1',
      item_id: 'item-888',
      title: '女士秋季卫衣外套',
      source_images: ['https://example.com/img1.jpg'],
      current_3_4_images: [],
      status: 'pending_human_review',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: 'cand-123',
        item_id: 'item-888',
        task_id: null,
        image_path: '/tasks/t1/out.png',
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: {
          verdict: 'pass',
          reasons: [],
          vision: {
            verdict: 'pass',
            reasons: [],
            checks: [
              { key: 'subject_intact', passed: true },
              { key: 'text_matches_original', passed: true },
            ],
          },
        },
        human_review: null,
        download_url: '/api/stores/tb-1/main-3-4/candidates/cand-123/download',
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    }

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-1',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 1,
        pending_writeback: 0,
        readback_failed: 0,
      },
      items: [mockItem],
    }

    const getItemsSpy = vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)
    const submitHumanReviewSpy = vi.spyOn(main34Api, 'submitHumanReview').mockResolvedValue({
      ...mockItem,
      status: 'pending_writeback',
    })
    const writebackSpy = vi.spyOn(main34Api, 'writeback')

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalled()
      expect(screen.getByText('女士秋季卫衣外套')).toBeInTheDocument()
    })

    // Click "去看图" button in action column to open human review panel
    const reviewBtn = screen.getByTestId('action-review-btn')
    fireEvent.click(reviewBtn)

    // Modal is open
    expect(screen.getByText('人工看图审核')).toBeInTheDocument()

    // Click "确认这张"
    const confirmBtn = screen.getByRole('button', { name: '确认这张' })
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(submitHumanReviewSpy).toHaveBeenCalledWith('tb-1', 'item-888', {
        decision: 'approve',
        candidate_id: 'cand-123',
        candidate_ids: ['cand-123'],
        note: undefined,
        checklist: { check1: false, check2: false, check3: false },
      })
    })

    // CRITICAL: confirming a candidate must ONLY move state, MUST NOT call writeback!
    expect(writebackSpy).not.toHaveBeenCalled()
  })

  it('the stat cards/tab filter map to the right status query (M14 valid statuses)', async () => {
    const store = makeStore({ id: 'tb-2', name: 'TB Store 2', platforms: ['taobao'] })

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-2',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {
        missing_3_4: 10,
        generating: 2,
        ai_rejected: 5,
        pending_human_review: 8,
        pending_writeback: 3,
        readback_failed: 1,
        done: 4,
      },
      items: [],
    }

    const getItemsSpy = vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', expect.objectContaining({ status: undefined, q: undefined }))
    })

    // Click stat card "缺 3:4" -> maps to M14 status "missing_3_4"
    const missingCard = screen.getByTestId('stat-card-missing_3_4')
    fireEvent.click(missingCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', expect.objectContaining({ status: 'missing_3_4', q: undefined }))
    })

    // Click filter button "AI 驳回" -> maps to M14 status "ai_rejected"
    const aiRejectedBtn = screen.getByTestId('filter-btn-ai_rejected')
    fireEvent.click(aiRejectedBtn)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', expect.objectContaining({ status: 'ai_rejected', q: undefined }))
    })

    // Click stat card "待人工看图" -> maps to M14 status "pending_human_review"
    const pendingHumanCard = screen.getByTestId('stat-card-pending_human_review')
    fireEvent.click(pendingHumanCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', expect.objectContaining({ status: 'pending_human_review', q: undefined }))
    })

    // Click filter button "已完成" -> maps to M14 status "done"
    const doneBtn = screen.getByTestId('filter-btn-done')
    fireEvent.click(doneBtn)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', expect.objectContaining({ status: 'done', q: undefined }))
    })

    // Click stat card "回读失败" -> maps to M14 status "readback_failed"
    const readbackFailedCard = screen.getByTestId('stat-card-readback_failed')
    fireEvent.click(readbackFailedCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', expect.objectContaining({ status: 'readback_failed', q: undefined }))
    })
  })

  it('a HUMAN_REQUIRED writeback renders as pending rather than done with manual entry (persisted gate_resolution)', async () => {
    const store = makeStore({ id: 'tb-3', name: 'TB Store 3', platforms: ['taobao'] })

    const mockItem: Main34Item = {
      id: 'm-hr',
      store_id: 'tb-3',
      item_id: 'item-999',
      title: '男士加绒保暖连帽衫',
      source_images: ['https://example.com/hoodie1.jpg'],
      current_3_4_images: [],
      status: 'pending_writeback',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: 'cand-999',
        item_id: 'item-999',
        task_id: null,
        image_path: '/tasks/t2/hoodie_3x4.png',
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: null,
        human_review: { decision: 'approve' },
        download_url: '/api/stores/tb-3/main-3-4/candidates/cand-999/download',
        created_at: new Date().toISOString(),
      },
      latest_writeback: {
        writeback_id: 'wb-999',
        candidate_id: 'cand-999',
        before_snapshot: { images_3_4: [] },
        after_snapshot: { images_3_4: [] },
        status: 'pending_writeback',
        gate_resolution: 'human_required',
        gate_code: 'SLIDER_CAPTCHA',
        download_url: '/api/stores/tb-3/main-3-4/candidates/cand-999/download',
        manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
        auto_reupload_allowed: true,
        error: 'Qianniu slider captcha requires manual intervention',
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
    }

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-3',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 0,
        pending_writeback: 1,
        readback_failed: 0,
      },
      items: [mockItem],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)
    const writebackSpy = vi.spyOn(main34Api, 'writeback').mockResolvedValue({
      gate_resolution: 'human_required',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      gate: {
        code: 'SLIDER_CAPTCHA',
        resolution: 'human_required',
        detail: 'Qianniu slider captcha requires manual intervention',
        download_url: '/api/stores/tb-3/main-3-4/candidates/cand-999/download',
        manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
      },
      download_url: '/api/stores/tb-3/main-3-4/candidates/cand-999/download',
      manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20',
      writeback: mockItem.latest_writeback,
      item: mockItem,
    })

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('男士加绒保暖连帽衫')).toBeInTheDocument()
    })

    // Click writeback button to exercise handleWriteback
    const writebackBtn = screen.getByTestId('action-writeback-btn')
    fireEvent.click(writebackBtn)

    await waitFor(() => {
      expect(writebackSpy).toHaveBeenCalledWith('tb-3', 'item-999', { candidate_id: 'cand-999' })
      // Visible error banner appears from gate.detail (never weak info style)
      const bannerEl = screen.getByText('Qianniu slider captcha requires manual intervention').closest('div')!
      expect(bannerEl).toBeInTheDocument()
      expect(bannerEl.className).toContain('bg-red-50')
      expect(bannerEl.className).toContain('text-red-800')
      expect(bannerEl.className).not.toContain('bg-indigo-50')
    })

    // Must be rendered as "待补图" status badge
    expect(screen.getByTestId('item-status-badge')).toHaveTextContent('待补图')
    expect(screen.getByTestId('human-required-badge')).toHaveTextContent('等待商家验证')

    // Must NOT render as "已完成"
    expect(screen.getByTestId('item-status-badge')).not.toHaveTextContent('已完成')

    // Manual intervention links must be present
    expect(screen.getByText('下载图片')).toBeInTheDocument()
    expect(screen.getByText('打开千牛页面')).toBeInTheDocument()
  })

  it('handleWriteback sends only candidate_ids for multi-slot approvals, uses candidate_id for single approval, and shows error banner default text when gate.detail is empty', async () => {
    const makeCand = (id: string, slotIndex: number, approved: boolean): CandidateOut => ({
      candidate_id: id,
      item_id: 'item-multi',
      task_id: null,
      image_path: `/tasks/t/${id}.jpg`,
      prompt_version: 'v1',
      model: 'pillow',
      reference_images: [`https://example.com/src_${slotIndex}.jpg`],
      ai_review: { verdict: 'pass', reasons: [] },
      human_review: approved ? { decision: 'approve' } : { decision: 'reject' },
      download_url: `/api/stores/tb-wb/main-3-4/candidates/${id}/download`,
      created_at: new Date().toISOString(),
      slot_index: slotIndex,
      source_index: slotIndex,
    })

    const multiStore = makeStore({ id: 'tb-wb-multi', name: 'TB Multi WB', platforms: ['taobao'] })
    const c1 = makeCand('cand-m1', 1, true)
    const c2 = makeCand('cand-m2', 2, true)
    const c3 = makeCand('cand-m3', 3, true)
    const supersededSquare: CandidateOut = { ...makeCand('cand-square-3', 3, true), target_aspect: '1:1' }
    const multiItem: Main34Item = {
      id: 'row-multi',
      store_id: 'tb-wb-multi',
      item_id: 'item-multi',
      title: '多格写回测试款',
      source_images: ['https://example.com/s1.jpg', 'https://example.com/s2.jpg', 'https://example.com/s3.jpg'],
      current_3_4_images: [],
      status: 'pending_writeback',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: c1,
      candidates: [c1, c2, c3, supersededSquare],
      latest_writeback: null,
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-wb-multi',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 1 },
      items: [multiItem],
    })
    const writebackSpy = vi.spyOn(main34Api, 'writeback').mockResolvedValue({
      gate_resolution: 'human_required',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      gate: {
        code: 'RISK_VERIFICATION',
        resolution: 'human_required',
        detail: '',
      },
      manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
      writeback: null,
      item: multiItem,
    })

    const { unmount } = render(wrap(<MainImageWorkbench store={multiStore} />))
    await waitFor(() => expect(screen.getByTestId('action-writeback-btn')).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('action-writeback-btn'))

    await waitFor(() => {
      expect(writebackSpy).toHaveBeenCalledTimes(1)
    })
    const multiBody = writebackSpy.mock.calls[0][2]
    expect(multiBody).toEqual({ candidate_ids: ['cand-m1', 'cand-m2', 'cand-m3'] })
    expect(Object.prototype.hasOwnProperty.call(multiBody, 'candidate_id')).toBe(false)

    const fallbackBanner = await screen.findByText('千牛要求人工验证，本次未写入，请处理后再点一次')
    const bannerDiv = fallbackBanner.closest('div')!
    expect(bannerDiv.className).toContain('bg-red-50')
    expect(bannerDiv.className).not.toContain('bg-indigo-50')

    unmount()
    vi.restoreAllMocks()

    // Single approved candidate (alongside a rejected one) sends only candidate_id of the approved slot
    const singleStore = makeStore({ id: 'tb-wb-single', name: 'TB Single WB', platforms: ['taobao'] })
    const s1Rejected = makeCand('cand-s1-rej', 1, false)
    const s2Approved = { ...makeCand('cand-s2-ok', 2, true), item_id: 'item-single' }
    const singleItem: Main34Item = {
      ...multiItem,
      id: 'row-single',
      store_id: 'tb-wb-single',
      item_id: 'item-single',
      title: '单格已批准测试款',
      latest_candidate: s1Rejected,
      candidates: [s1Rejected, s2Approved],
    }
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-wb-single',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 1 },
      items: [singleItem],
    })
    const singleWritebackSpy = vi.spyOn(main34Api, 'writeback').mockResolvedValue({
      gate_resolution: 'resolved',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
      writeback: null,
      item: singleItem,
    })

    render(wrap(<MainImageWorkbench store={singleStore} />))
    await waitFor(() => expect(screen.getByTestId('action-writeback-btn')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('action-writeback-btn'))

    await waitFor(() => {
      expect(singleWritebackSpy).toHaveBeenCalledTimes(1)
    })
    const singleBody = singleWritebackSpy.mock.calls[0][2]
    expect(singleBody).toEqual({ candidate_id: 'cand-s2-ok' })
    expect(Object.prototype.hasOwnProperty.call(singleBody, 'candidate_ids')).toBe(false)
  })

  it('approving all slots inside HumanReviewModal syncs reviewState.item so clicking modal writeback sends all approved candidate_ids', async () => {
    const store = makeStore({ id: 'tb-modal-wb', name: 'TB Modal WB', platforms: ['taobao'] })
    const makeCand = (id: string, slotIndex: number, approved: boolean): CandidateOut => ({
      candidate_id: id,
      item_id: 'item-modal-1',
      task_id: null,
      image_path: `/tasks/t/${id}.jpg`,
      prompt_version: 'v1',
      model: 'pillow',
      reference_images: [`https://example.com/src_${slotIndex}.jpg`],
      ai_review: { verdict: 'pass', reasons: [] },
      human_review: approved ? { decision: 'approve' } : null,
      download_url: `/api/stores/tb-modal-wb/main-3-4/candidates/${id}/download`,
      created_at: new Date().toISOString(),
      slot_index: slotIndex,
      source_index: slotIndex,
    })

    const c1Approved = makeCand('cand-1', 1, true)
    const c2Pending = makeCand('cand-2', 2, false)
    const c3Pending = makeCand('cand-3', 3, false)

    const initialItem: Main34Item = {
      id: 'row-modal-1',
      store_id: 'tb-modal-wb',
      item_id: 'item-modal-1',
      title: '弹窗全部确认后直接落位测试款',
      source_images: ['https://example.com/1.jpg', 'https://example.com/2.jpg', 'https://example.com/3.jpg'],
      current_3_4_images: [],
      status: 'pending_human_review',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: c1Approved,
      candidates: [c1Approved, c2Pending, c3Pending],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: c1Approved, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: c2Pending, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: c3Pending, state: 'candidate' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
      latest_writeback: null,
    }

    const c2Approved = makeCand('cand-2', 2, true)
    const c3Approved = makeCand('cand-3', 3, true)
    const updatedItem: Main34Item = {
      ...initialItem,
      status: 'pending_writeback',
      candidates: [c1Approved, c2Approved, c3Approved],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: c1Approved, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: c2Approved, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: c3Approved, state: 'candidate' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    }

    // Keep getItems returning initialItem so the test specifically proves
    // submitHumanDecision -> patchItemInList(updated) refreshes reviewState.item.
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-modal-wb',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_human_review: 1, pending_writeback: 0 },
      items: [initialItem],
    })
    const reviewSpy = vi.spyOn(main34Api, 'submitHumanReview').mockResolvedValue(updatedItem)
    const writebackSpy = vi.spyOn(main34Api, 'writeback').mockResolvedValue({
      gate_resolution: 'resolved',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
      writeback: null,
      item: updatedItem,
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('action-review-btn')).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('action-review-btn'))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByTestId('modal-writeback-btn')).toBeNull()

    fireEvent.click(within(dialog).getByTestId('approve-all-slots-btn'))

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenCalledWith(
        'tb-modal-wb',
        'item-modal-1',
        expect.objectContaining({
          decision: 'approve',
          candidate_ids: ['cand-2', 'cand-3'],
        }),
      )
      expect(within(dialog).getByTestId('modal-writeback-btn')).not.toBeDisabled()
    })

    fireEvent.click(within(dialog).getByTestId('modal-writeback-btn'))

    await waitFor(() => {
      expect(writebackSpy).toHaveBeenCalledTimes(1)
    })
    const sentBody = writebackSpy.mock.calls[0][2]
    expect(sentBody).toEqual({ candidate_ids: ['cand-1', 'cand-2', 'cand-3'] })
    expect(Object.prototype.hasOwnProperty.call(sentBody, 'candidate_id')).toBe(false)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it.each([[false, true], [true, true], [false, false]])('reviews visible 1:1 candidates (occupied %s, AI reviewed %s)', async (squareOccupied, reviewed) => {
    const store = makeStore({ id: 'tb-modal-sq', name: 'TB Modal SQ', platforms: ['taobao'] })
    const makeCand = (
      id: string, slotIndex: number, aspect: '1:1' | '3:4', approved: boolean,
    ): CandidateOut => ({
      candidate_id: id,
      item_id: 'item-modal-sq',
      task_id: null,
      image_path: `/tasks/t/${id}.jpg`,
      prompt_version: 'v1',
      model: 'pillow',
      reference_images: [`https://example.com/src_${slotIndex}.jpg`],
      ai_review: { verdict: 'pass', reasons: [] },
      human_review: approved ? { decision: 'approve' } : null,
      download_url: `/api/stores/tb-modal-sq/main-3-4/candidates/${id}/download`,
      created_at: new Date().toISOString(),
      slot_index: slotIndex,
      source_index: slotIndex,
      target_aspect: aspect,
    })
    const c34 = makeCand('cand-34-5', 5, '3:4', false)
    const c11 = makeCand('cand-11-5', 5, '1:1', false)
    c11.generation_method = 'ai'
    if (!reviewed) c11.ai_review = null
    const filled = (i: number) => ({
      slot_index: i, qianniu_image_url: `https://example.com/q${i}.jpg`,
      candidate: null, state: 'filled_on_qianniu' as const,
    })
    const initialItem: Main34Item = {
      id: 'row-modal-sq',
      store_id: 'tb-modal-sq',
      item_id: 'item-modal-sq',
      title: '双比例全部确认测试款',
      source_images: [
        'https://example.com/1.jpg', 'https://example.com/2.jpg',
        'https://example.com/3.jpg', 'https://example.com/4.jpg',
      ],
      current_3_4_images: [],
      status: 'pending_human_review',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: c34,
      candidates: [c34, c11],
      slot_states: [
        filled(1), filled(2), filled(3), filled(4),
        { slot_index: 5, qianniu_image_url: null, candidate: c34, square_candidate: c11, state: 'candidate' },
      ],
      latest_writeback: null,
    }
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-modal-sq',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_human_review: 1, pending_writeback: 0 },
      items: [initialItem],
    })
    if (squareOccupied) initialItem.source_images.push('https://example.com/existing-square-5.jpg')
    const reviewSpy = vi.spyOn(main34Api, 'submitHumanReview').mockResolvedValue({
      ...initialItem, status: 'pending_writeback',
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('action-review-btn')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('action-review-btn'))
    const dialog = await screen.findByRole('dialog')
    const preview = within(dialog).queryByRole('img', { name: '第 5 格 1:1 候选图' })
    if (squareOccupied) expect(preview).not.toBeInTheDocument()
    else expect(preview).toHaveAttribute('src', expect.stringContaining('cand-11-5'))
    fireEvent.click(within(dialog).getByTestId('approve-all-slots-btn'))

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenCalledWith(
        'tb-modal-sq',
        'item-modal-sq',
        expect.objectContaining({
          decision: 'approve',
          candidate_ids: squareOccupied || !reviewed ? ['cand-34-5'] : expect.arrayContaining(['cand-34-5', 'cand-11-5']),
        }),
      )
    })
  })

  it('the manual challenge button opens the challenge page and polls until it is cleared', async () => {
    const store = makeStore({ id: 'tb-9', name: 'TB Store 9', platforms: ['taobao'] })
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-9',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: null,
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 0,
        pending_writeback: 0,
        readback_failed: 0,
        done: 0,
      },
      items: [],
    })
    const openSpy = vi
      .spyOn(main34Api, 'openChallenge')
      .mockResolvedValue({ opened: true })
    const statusSpy = vi
      .spyOn(main34Api, 'challengeStatus')
      .mockResolvedValueOnce({ challenged: true, cleared: false })
      .mockResolvedValueOnce({ challenged: false, cleared: true })

    render(wrap(<MainImageWorkbench store={store} />))

    const button = await screen.findByRole('button', { name: '过验证' })

    vi.useFakeTimers()
    try {
      await act(async () => {
        fireEvent.click(button)
      })

      expect(openSpy).toHaveBeenCalledWith('tb-9')
      expect(
        screen.getByText('已打开验证页，请在浏览器里拖动滑块，我会自动检测结果'),
      ).toBeInTheDocument()
      expect(button).toBeDisabled()
      expect(button).toHaveTextContent('等待滑块…')
      expect(statusSpy).not.toHaveBeenCalled()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
      expect(statusSpy).toHaveBeenCalledTimes(1)
      expect(screen.queryByText('验证已通过，可以重试上传')).toBeNull()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
      expect(statusSpy).toHaveBeenCalledTimes(2)
      expect(screen.getByText('验证已通过，可以重试上传')).toBeInTheDocument()
      expect(button).toBeEnabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('reports when there is no challenge instead of starting a poll', async () => {
    const store = makeStore({ id: 'tb-9b', name: 'TB Store 9B', platforms: ['taobao'] })
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-9b',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: null,
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 0,
        pending_writeback: 0,
        readback_failed: 0,
        done: 0,
      },
      items: [],
    })
    const openSpy = vi
      .spyOn(main34Api, 'openChallenge')
      .mockResolvedValue({ opened: false, reason: null })
    const statusSpy = vi.spyOn(main34Api, 'challengeStatus')
    const browserPostSpy = vi.spyOn(api, 'post')

    render(wrap(<MainImageWorkbench store={store} />))

    const button = await screen.findByRole('button', { name: '过验证' })

    vi.useFakeTimers()
    try {
      await act(async () => {
        fireEvent.click(button)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })

      expect(openSpy).toHaveBeenCalledWith('tb-9b')
      expect(statusSpy).not.toHaveBeenCalled()
      expect(browserPostSpy).not.toHaveBeenCalled()
      expect(screen.getByText('当前页面没有验证挑战')).toBeInTheDocument()
      expect(button).toBeEnabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('gives up after about two minutes and invites another click', async () => {
    const store = makeStore({ id: 'tb-9c', name: 'TB Store 9C', platforms: ['taobao'] })
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-9c',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: null,
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 0,
        pending_writeback: 0,
        readback_failed: 0,
        done: 0,
      },
      items: [],
    })
    vi.spyOn(main34Api, 'openChallenge').mockResolvedValue({ opened: true })
    const statusSpy = vi
      .spyOn(main34Api, 'challengeStatus')
      .mockResolvedValue({ challenged: true, cleared: false })

    render(wrap(<MainImageWorkbench store={store} />))

    const button = await screen.findByRole('button', { name: '过验证' })

    vi.useFakeTimers()
    try {
      await act(async () => {
        fireEvent.click(button)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3 * 40 * 1000)
      })

      expect(statusSpy).toHaveBeenCalledTimes(40)
      expect(screen.getByText('还没检测到通过，可以再点一次')).toBeInTheDocument()
      expect(button).toBeEnabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('uses pure AI full-image generation without extend/template controls and refreshes models from gateways', async () => {
    const store = makeStore({ id: 'tb-10', name: 'TB Store 10', platforms: ['taobao'] })
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-10',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: null,
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human_review: 0,
        pending_writeback: 0,
        readback_failed: 0,
        done: 0,
      },
      items: [],
    })
    const getAiModelsSpy = vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: ['gptfree-pool/gpt-image-2.6'],
      default_generation_model: 'gptfree-pool/gpt-image-2.6',
      review_models: ['auto/gemini-4-hydrogen'],
      default_review_model: 'auto/gemini-4-hydrogen',
      model_labels: {
        'gptfree-pool/gpt-image-2.6': 'Magpie / GPT Image 2.6',
        'auto/gemini-4-hydrogen': 'Magpie / Gemini 4 Hydrogen',
      },
    })

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => expect(getAiModelsSpy).toHaveBeenCalledWith('tb-10', false))
    expect(screen.queryByTestId('generation-method-select')).toBeNull()
    expect(screen.queryByTestId('ai-mode-select')).toBeNull()
    expect(screen.queryByTestId('prompt-style-group')).toBeNull()
    expect(screen.queryByTestId('prompt-style-auto')).toBeNull()

    expect(await screen.findByRole('option', { name: 'Magpie / GPT Image 2.6' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'Magpie / Gemini 4 Hydrogen' })).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('refresh-models-btn'))
    await waitFor(() => expect(getAiModelsSpy).toHaveBeenCalledWith('tb-10', true))
  })

  it('automatically opens slider challenge and polls status when writeback hits security_check_required', async () => {
    const store = makeStore({ id: 'tb-auto-chal', name: 'TB Auto Challenge', platforms: ['taobao'] })
    const item: Main34Item = {
      id: 'm-auto-1',
      store_id: 'tb-auto-chal',
      item_id: 'item-auto-1',
      title: '自动过验证测试外套',
      source_images: ['https://example.com/coat.jpg'],
      current_3_4_images: [],
      status: 'pending_writeback',
      auto_retry_count: 0,
      max_auto_retries: 2,
      last_error: null,
      last_scanned_at: new Date().toISOString(),
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      latest_candidate: {
        candidate_id: 'cand-auto-1',
        item_id: 'item-auto-1',
        task_id: null,
        image_path: '/tasks/t/coat_3x4.png',
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: { verdict: 'pass', reasons: [] },
        human_review: { decision: 'approve' },
        download_url: '/api/stores/tb-auto-chal/main-3-4/candidates/cand-auto-1/download',
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-auto-chal',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 1 },
      items: [item],
    })
    vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: 'item-auto-1', slots: [] })
    const writebackSpy = vi.spyOn(main34Api, 'writeback').mockResolvedValue({
      gate_resolution: 'human_required',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      gate: {
        code: 'security_check_required',
        resolution: 'human_required',
        detail: '千牛触发滑块验证',
      },
      manual_upload_url: 'https://myseller.taobao.com',
      writeback: null,
      item,
    })
    const openSpy = vi.spyOn(main34Api, 'openChallenge').mockResolvedValue({ opened: true })
    const statusSpy = vi
      .spyOn(main34Api, 'challengeStatus')
      .mockResolvedValueOnce({ challenged: true, cleared: false })
      .mockResolvedValueOnce({ challenged: false, cleared: true })
    const browserPostSpy = vi.spyOn(api, 'post')

    render(wrap(<MainImageWorkbench store={store} />))
    const writebackBtn = await screen.findByTestId('action-writeback-btn')
    const captchaBtn = screen.getByRole('button', { name: '过验证' })

    vi.useFakeTimers()
    try {
      await act(async () => {
        fireEvent.click(writebackBtn)
      })

      expect(writebackSpy).toHaveBeenCalledWith('tb-auto-chal', 'item-auto-1', {
        candidate_id: 'cand-auto-1',
      })
      expect(openSpy).toHaveBeenCalledWith('tb-auto-chal')
      expect(browserPostSpy).not.toHaveBeenCalled()
      expect(
        screen.getByText('千牛触发滑块验证 · 已打开验证页，请在浏览器里拖动滑块，我会自动检测结果'),
      ).toBeInTheDocument()
      expect(captchaBtn).toBeDisabled()
      expect(captchaBtn).toHaveTextContent('等待滑块…')

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
      expect(statusSpy).toHaveBeenCalledTimes(1)
      expect(screen.queryByText('验证已通过，可以重试上传')).toBeNull()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000)
      })
      expect(statusSpy).toHaveBeenCalledTimes(2)
      expect(screen.getByText('验证已通过，可以重试上传')).toBeInTheDocument()
      expect(captchaBtn).toBeEnabled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('falls back to opening store browser without clobbering gate detail when openChallenge does not open or gate is session_unavailable', async () => {
    const makeItem = (storeId: string, itemId: string, candId: string): Main34Item => ({
      id: `row-${itemId}`,
      store_id: storeId,
      item_id: itemId,
      title: `回退测试-${itemId}`,
      source_images: ['https://example.com/a.jpg'],
      current_3_4_images: [],
      status: 'pending_writeback',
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
        image_path: '/tasks/t/a.png',
        prompt_version: 'v1',
        model: 'gemini-3.1',
        reference_images: [],
        ai_review: { verdict: 'pass', reasons: [] },
        human_review: { decision: 'approve' },
        download_url: `/api/stores/${storeId}/main-3-4/candidates/${candId}/download`,
        created_at: new Date().toISOString(),
      },
      latest_writeback: null,
    })

    // Case A: security_check_required but openChallenge returns { opened: false } -> falls back to browser/start
    const storeA = makeStore({ id: 'tb-fb-a', name: 'TB Fallback A', platforms: ['taobao'] })
    const itemA = makeItem('tb-fb-a', 'item-fb-a', 'cand-fb-a')
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-fb-a',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 1 },
      items: [itemA],
    })
    vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: 'item-fb-a', slots: [] })
    vi.spyOn(main34Api, 'writeback').mockResolvedValue({
      gate_resolution: 'human_required',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      gate: {
        code: 'security_check_required',
        resolution: 'human_required',
        detail: '千牛安全验证需要人工处理',
      },
      manual_upload_url: 'https://myseller.taobao.com',
      writeback: null,
      item: itemA,
    })
    const openSpyA = vi.spyOn(main34Api, 'openChallenge').mockResolvedValue({ opened: false, reason: null })
    const statusSpyA = vi.spyOn(main34Api, 'challengeStatus')
    const postSpyA = vi.spyOn(api, 'post').mockResolvedValue({ ok: true })

    const { unmount } = render(wrap(<MainImageWorkbench store={storeA} />))
    fireEvent.click(await screen.findByTestId('action-writeback-btn'))

    await waitFor(() => {
      expect(openSpyA).toHaveBeenCalledWith('tb-fb-a')
      expect(postSpyA).toHaveBeenCalledWith('/api/stores/tb-fb-a/browser/start?open_home=1')
    })
    expect(statusSpyA).not.toHaveBeenCalled()
    const bannerA = screen.getByText('千牛安全验证需要人工处理').closest('div')!
    expect(bannerA.className).toContain('bg-red-50')

    unmount()
    vi.restoreAllMocks()

    // Case B: session_unavailable login wall -> skips openChallenge and opens browser directly
    const storeB = makeStore({ id: 'tb-fb-b', name: 'TB Fallback B', platforms: ['taobao'] })
    const itemB = makeItem('tb-fb-b', 'item-fb-b', 'cand-fb-b')
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'tb-fb-b',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_writeback: 1 },
      items: [itemB],
    })
    vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: 'item-fb-b', slots: [] })
    vi.spyOn(main34Api, 'writeback').mockResolvedValue({
      gate_resolution: 'human_required',
      readback_status: 'not_run',
      auto_reupload_allowed: true,
      gate: {
        code: 'session_unavailable',
        resolution: 'human_required',
        detail: '千牛登录已失效，请重新扫码登录',
      },
      manual_upload_url: 'https://myseller.taobao.com',
      writeback: null,
      item: itemB,
    })
    const openSpyB = vi.spyOn(main34Api, 'openChallenge')
    const postSpyB = vi.spyOn(api, 'post').mockResolvedValue({ ok: true })

    render(wrap(<MainImageWorkbench store={storeB} />))
    fireEvent.click(await screen.findByTestId('action-writeback-btn'))

    await waitFor(() => {
      expect(postSpyB).toHaveBeenCalledWith('/api/stores/tb-fb-b/browser/start?open_home=1')
    })
    expect(openSpyB).not.toHaveBeenCalled()
    const bannerB = screen.getByText('千牛登录已失效，请重新扫码登录').closest('div')!
    expect(bannerB.className).toContain('bg-red-50')
  })
})
