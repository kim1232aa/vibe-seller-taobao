import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { TasksView, type TasksViewProps } from '../views/TasksView'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { createDraftStore } from '../lib/draftStore'
import { main34Api } from '../api'
import type { Main34Item, WorkbenchListResponse, WritebackActionResponse } from '../types'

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
  toggleOtherInput: vi.fn(),
  setOtherAnswer: vi.fn(),
  submitAllAnswers: vi.fn(),
  submitImageDecision: vi.fn(),
  profiles: [],
  selectedProfileId: 'default',
  setSelectedProfileId: vi.fn(),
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

describe('Main 3:4 Workbench Frontend (Aligned with M14)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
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

    // Click "确认使用这张图"
    const confirmBtn = screen.getByRole('button', { name: '确认使用这张图' })
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(submitHumanReviewSpy).toHaveBeenCalledWith('tb-1', 'item-888', {
        decision: 'approve',
        candidate_id: 'cand-123',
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
      // Visible banner appears from gate.detail
      expect(screen.getByText('Qianniu slider captcha requires manual intervention')).toBeInTheDocument()
    })

    // Must be rendered as "待补图" status badge
    expect(screen.getByTestId('item-status-badge')).toHaveTextContent('待补图')
    // Must be rendered with "需要人工补图" badge from persisted gate_resolution
    expect(screen.getByTestId('human-required-badge')).toHaveTextContent('需要人工补图')

    // Must NOT render as "已完成"
    expect(screen.getByTestId('item-status-badge')).not.toHaveTextContent('已完成')

    // Manual intervention links must be present
    expect(screen.getByText('下载图片')).toBeInTheDocument()
    expect(screen.getByText('打开千牛页面')).toBeInTheDocument()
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

    // 1. In table row, needs_human renders "AI：需要人工检查", NOT "AI：通过"
    expect(screen.getAllByText('AI：需要人工检查').length).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText('AI：通过')).toBeNull()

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
    expect(screen.queryByRole('button', { name: '确认使用这张图' })).toBeNull()
    expect(screen.queryByRole('button', { name: '退回重做' })).toBeNull()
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
      expect(generateSpy).toHaveBeenCalledWith('tb-5', 'item-miss-1')
      // Must NOT call /retry on missing_3_4
      expect(retrySpy).not.toHaveBeenCalled()
    })

    // Click "重新生成" on ai_rejected item
    const regenerateBtn = screen.getByRole('button', { name: '重新生成' })
    fireEvent.click(regenerateBtn)

    await waitFor(() => {
      // Must call /retry on ai_rejected
      expect(retrySpy).toHaveBeenCalledWith('tb-5', 'item-rej-1')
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
      expect(generateSpy).toHaveBeenCalledWith('tb-batch', 'id-m')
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
})
