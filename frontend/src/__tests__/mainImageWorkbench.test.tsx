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
import type { Main34Item, Main34ItemsResponse } from '../types'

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

describe('Main 3:4 Workbench Frontend', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('the tab is hidden for a non-taobao store and shown for a taobao store', () => {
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

    // 2. Taobao store
    const taobaoStore = makeStore({
      id: 'store-tb',
      name: 'Taobao Flagship Store',
      platforms: ['taobao'],
    })

    rerender(
      wrap(
        <TasksView
          {...BASE_TASKSVIEW_PROPS}
          selectedStore={taobaoStore}
          stores={[taobaoStore]}
        />,
      ),
    )

    // The "主图补齐" tab MUST be visible
    expect(screen.getByRole('button', { name: '主图补齐' })).toBeInTheDocument()

    // 3. Tmall store also shows tab
    const tmallStore = makeStore({
      id: 'store-tmall',
      name: 'Tmall Store',
      platforms: ['tmall'],
    })

    rerender(
      wrap(
        <TasksView
          {...BASE_TASKSVIEW_PROPS}
          selectedStore={tmallStore}
          stores={[tmallStore]}
        />,
      ),
    )

    expect(screen.getByRole('button', { name: '主图补齐' })).toBeInTheDocument()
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
      status: 'pending_human',
      current_candidate: {
        id: 'cand-123',
        item_id: 'item-888',
        image_url: 'https://example.com/3x4.png',
        ai_review: {
          passed: true,
          reasons: ['商品主体完整', '未出现价格、联系方式、二维码', '未出现额外商品'],
        },
        created_at: new Date().toISOString(),
      },
    }

    const mockResponse: Main34ItemsResponse = {
      items: [mockItem],
      counts: {
        missing: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human: 1,
        pending_writeback: 0,
        readback_failed: 0,
      },
      total: 1,
      limit: 20,
      offset: 0,
    }

    const getItemsSpy = vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)
    const submitHumanReviewSpy = vi.spyOn(main34Api, 'submitHumanReview').mockResolvedValue({
      ok: true,
      candidate_id: 'cand-123',
      item_id: 'item-888',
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
      expect(submitHumanReviewSpy).toHaveBeenCalledWith('tb-1', 'cand-123', {
        action: 'approve',
        note: undefined,
      })
    })

    // CRITICAL: confirming a candidate must ONLY move state, MUST NOT call writeback!
    expect(writebackSpy).not.toHaveBeenCalled()
  })

  it('the stat cards/tab filter map to the right status query', async () => {
    const store = makeStore({ id: 'tb-2', name: 'TB Store 2', platforms: ['taobao'] })

    const mockResponse: Main34ItemsResponse = {
      items: [],
      counts: {
        missing: 10,
        generating: 2,
        ai_rejected: 5,
        pending_human: 8,
        pending_writeback: 3,
        readback_failed: 1,
      },
      total: 0,
      limit: 20,
      offset: 0,
    }

    const getItemsSpy = vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: undefined, q: undefined })
    })

    // Click stat card "缺 3:4"
    const missingCard = screen.getByTestId('stat-card-missing')
    fireEvent.click(missingCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'missing', q: undefined })
    })

    // Click filter button "AI 驳回"
    const aiRejectedBtn = screen.getByTestId('filter-btn-ai_rejected')
    fireEvent.click(aiRejectedBtn)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'ai_rejected', q: undefined })
    })

    // Click stat card "待人工看图"
    const pendingHumanCard = screen.getByTestId('stat-card-pending_human')
    fireEvent.click(pendingHumanCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'pending_human', q: undefined })
    })

    // Click stat card "回读失败"
    const readbackFailedCard = screen.getByTestId('stat-card-readback_failed')
    fireEvent.click(readbackFailedCard)

    await waitFor(() => {
      expect(getItemsSpy).toHaveBeenCalledWith('tb-2', { status: 'readback_failed', q: undefined })
    })
  })

  it('a HUMAN_REQUIRED writeback renders as pending rather than done', async () => {
    const store = makeStore({ id: 'tb-3', name: 'TB Store 3', platforms: ['taobao'] })

    const mockItem: Main34Item = {
      id: 'm-hr',
      store_id: 'tb-3',
      item_id: 'item-999',
      title: '男士加绒保暖连帽衫',
      source_images: ['https://example.com/hoodie1.jpg'],
      current_3_4_images: [],
      status: 'pending_writeback',
      current_candidate: {
        id: 'cand-999',
        item_id: 'item-999',
        image_url: 'https://example.com/hoodie_3x4.png',
        created_at: new Date().toISOString(),
      },
      latest_writeback: {
        id: 'wb-999',
        candidate_id: 'cand-999',
        item_id: 'item-999',
        status: 'HUMAN_REQUIRED',
        error: 'Qianniu slider captcha requires manual intervention',
        created_at: new Date().toISOString(),
      },
    }

    const mockResponse: Main34ItemsResponse = {
      items: [mockItem],
      counts: {
        missing: 0,
        generating: 0,
        ai_rejected: 0,
        pending_human: 0,
        pending_writeback: 1,
        readback_failed: 0,
      },
      total: 1,
      limit: 20,
      offset: 0,
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(mockResponse)

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('男士加绒保暖连帽衫')).toBeInTheDocument()
    })

    // Must be rendered as "待补图" status badge
    expect(screen.getByTestId('item-status-badge')).toHaveTextContent('待补图')
    // Must be rendered with "需要人工补图" badge
    expect(screen.getByTestId('human-required-badge')).toHaveTextContent('需要人工补图')

    // Must NOT render as "已完成" in status badge
    expect(screen.getByTestId('item-status-badge')).not.toHaveTextContent('已完成')

    // Manual intervention links must be present
    expect(screen.getByText('下载图片')).toBeInTheDocument()
    expect(screen.getByText('打开千牛页面')).toBeInTheDocument()
  })
})
