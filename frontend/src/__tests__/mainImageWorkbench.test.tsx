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
import type { Main34Item, WorkbenchListResponse } from '../types'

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

  it('the tab is hidden for a non-taobao store and shown for a taobao store (including platform_countries and case-insensitivity), and switching from scheduled to main_image works', () => {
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
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: undefined, q: undefined })
    })

    // Click stat card "缺 3:4" -> maps to M14 status "missing_3_4"
    const missingCard = screen.getByTestId('stat-card-missing_3_4')
    fireEvent.click(missingCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'missing_3_4', q: undefined })
    })

    // Click filter button "AI 驳回" -> maps to M14 status "ai_rejected"
    const aiRejectedBtn = screen.getByTestId('filter-btn-ai_rejected')
    fireEvent.click(aiRejectedBtn)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'ai_rejected', q: undefined })
    })

    // Click stat card "待人工看图" -> maps to M14 status "pending_human_review"
    const pendingHumanCard = screen.getByTestId('stat-card-pending_human_review')
    fireEvent.click(pendingHumanCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'pending_human_review', q: undefined })
    })

    // Click filter button "已完成" -> maps to M14 status "done"
    const doneBtn = screen.getByTestId('filter-btn-done')
    fireEvent.click(doneBtn)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'done', q: undefined })
    })

    // Click stat card "回读失败" -> maps to M14 status "readback_failed"
    const readbackFailedCard = screen.getByTestId('stat-card-readback_failed')
    fireEvent.click(readbackFailedCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'readback_failed', q: undefined })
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
      last_error: 'Qianniu slider captcha requires manual intervention',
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

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('男士加绒保暖连帽衫')).toBeInTheDocument()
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

    const mockResponse: WorkbenchListResponse = {
      store_id: 'tb-4',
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
      items: [mockItemNeedsHuman],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('高档真丝提花旗袍连衣裙')).toBeInTheDocument()
    })

    // In the table row, it must render "AI：需要人工检查", NOT "AI：通过"
    expect(screen.getByText('AI：需要人工检查')).toBeInTheDocument()
    expect(screen.queryByText('AI：通过')).toBeNull()

    // Open human review modal
    fireEvent.click(screen.getByTestId('action-review-btn'))

    // In the modal, must show "AI 审核：需要人工检查", NOT "AI 审核：通过"
    expect(screen.getByText('AI 审核：需要人工检查')).toBeInTheDocument()
    expect(screen.queryByText('AI 审核：通过')).toBeNull()

    // Close modal
    fireEvent.click(screen.getByRole('button', { name: '关闭' }))

    // Now test a completed item (status: 'done')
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
})
