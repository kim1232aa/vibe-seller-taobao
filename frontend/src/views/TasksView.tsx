import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../api'
import { sendEvent, ageBucket } from '../lib/telemetry'
import { FrontendEvent } from '../lib/telemetryEvents'
import { formatScheduleBadge } from '../lib/scheduleBadge'
import { awaitsPlanReview } from '../lib/taskBadge'
import { StatusBadge } from '../components/ui'
import { ConversationStream } from '../components/conversation/ConversationStream'
import { useChatUploads } from '../hooks/useChatUploads'
import { useTaskAction } from '../hooks/useTaskAction'
import { TaskComposer } from '../components/conversation/TaskComposer'
import type { DraftStore } from '../lib/draftStore'
import { isAwaitingUser } from '../handlers/composerGate'
import { ScheduleList } from '../components/ScheduleList'
import { ScheduleDetailView } from '../components/ScheduleDetailView'
import { EditScheduleModal } from '../components/EditScheduleModal'
import { SubtaskList } from '../components/SubtaskList'
import { MobileMenuButton } from '../components/MobileMenuButton'
import { TaskModelPicker, type TaskAISelection, type TaskModelPresets } from '../components/TaskModelPicker'
import { getUI, hasProgressingTask } from '../taskStates'
import type { Task, TaskStep, AgentMessage, TodoItem, AuthUser, Profile, Schedule, Store, ConversationItem, StagedAttachment } from '../types'
import { TaskUsageMeter } from '../components/TaskUsageMeter'
import { TaskOpenState, TranscriptLoading } from '../components/TaskOpenState'
import {
  TasksViewSubTabs,
  MainImageWorkbenchGuide,
  StoreMainImageWorkbenchPane,
} from '../components/mainImageWorkbenchGuide/MainImageWorkbenchGuide'
import { CollectItemPane } from '../components/collect/CollectItemPane'
import { TaobaoQuickActions } from '../components/tasks/TaobaoQuickActions'
import {
  formatTasksDate as formatDate,
  useTasksViewNavigation,
} from '../components/mainImageWorkbenchGuide/guideHelpers'
import { parseWaitCondition, waitBadgeKey } from '../lib/waitCondition'

export interface TasksViewProps {
  isMobile: boolean
  onOpenNav: () => void
  taskPanelActive: boolean
  taskPanelTitle: string
  tasks: Task[]
  tasksLoading: boolean
  selectedTask: Task | null
  /** The task being opened (error null) or that failed to open. */
  taskLoad?: { taskId: string; error: unknown } | null
  onRetryTaskLoad?: () => void
  /** Leave a task that is opening or failed to open (back to its list). */
  onLeaveTaskLoad?: () => void
  steps: TaskStep[]
  screenshots: Record<string, string>
  logs: string[]
  agentMessages: AgentMessage[]
  todoItems: TodoItem[]
  pendingQuestions: { request_id: string; questions: { header?: string; question: string; options?: { label: string; description?: string }[] }[] } | null
  conversationItems: ConversationItem[]
  selectedAnswers: Record<string, string>
  otherInputs: Record<string, string>
  showOtherInput: Record<string, boolean>
  /** The composer's draft. Only the composer subscribes to it, so
   *  typing does not re-render this view. */
  chatDraft: DraftStore
  chatAttachments: StagedAttachment[]
  setChatAttachments: React.Dispatch<React.SetStateAction<StagedAttachment[]>>
  debugMode: boolean; setDebugMode: React.Dispatch<React.SetStateAction<boolean>>
  profiles: Profile[]
  taskAI?: TaskAISelection; onTaskAIChange?: (selection: TaskAISelection) => void
  taskModelPresets?: TaskModelPresets
  currentUser: AuthUser; showAllTasks: boolean
  openCreateModal: (prefill?: string) => void; selectTask: (task: Task) => void
  stopAgent: () => Promise<void> | void; retryTask: (taskId: string) => Promise<void> | void
  continueTask: (taskId: string) => Promise<void> | void; deleteTask: (taskId: string) => void
  selectAnswer: (questionText: string, answer: string) => void
  setAnswer: (questionText: string, answer: string) => void
  toggleOtherInput: (questionText: string) => void
  setOtherAnswer: (questionText: string, text: string) => void
  submitAllAnswers: (overrideAnswers?: Record<string, string>) => void
  submitImageDecision: (requestId: string, action: 'confirm' | 'cancel', prompt: string, model: string, addedReferences: string[], aspectRatio?: string, provider?: string) => void
  sendChatMessage: () => Promise<void> | void
  setSelectedTask: React.Dispatch<React.SetStateAction<Task | null>>
  setTasks: React.Dispatch<React.SetStateAction<Task[]>>
  setEditingProfile: (p: Profile | undefined) => void; setShowProfileModal: (v: boolean) => void
  questionBannerRef: React.RefObject<HTMLDivElement | null>
  taskSubTab: 'onetime' | 'scheduled'; setTaskSubTab: (tab: 'onetime' | 'scheduled') => void
  schedules: Schedule[]; selectedSchedule: Schedule | null; scheduleTasks: Task[]
  showCreateSchedule: boolean; setShowCreateSchedule: (v: boolean) => void
  selectSchedule: (schedule: Schedule) => void; deleteSchedule: (id: string) => void
  toggleSchedulePause: (id: string, isActive: boolean) => void; triggerSchedule: (id: string) => void; replanSchedule: (id: string) => void
  setSelectedSchedule: React.Dispatch<React.SetStateAction<Schedule | null>>
  closeSchedule: () => void; onScheduleUpdated: (schedule: Schedule) => void
  selectedStore: Store | null; stores: Store[]
  onOpenVisionSetup?: () => void
}

export function TasksView({
  isMobile,
  onOpenNav,
  taskPanelActive,
  taskPanelTitle,
  tasks,
  tasksLoading,
  selectedTask,
  taskLoad = null,
  onRetryTaskLoad,
  onLeaveTaskLoad,
  steps,
  screenshots,
  logs,
  agentMessages,
  todoItems,
  pendingQuestions,
  conversationItems,
  selectedAnswers,
  otherInputs,
  showOtherInput,
  chatDraft,
  chatAttachments,
  setChatAttachments,
  debugMode,
  setDebugMode,
  profiles,
  taskAI,
  onTaskAIChange,
  taskModelPresets,
  currentUser,
  showAllTasks,
  openCreateModal,
  selectTask,
  stopAgent,
  retryTask,
  continueTask,
  deleteTask,
  selectAnswer,
  setAnswer,
  toggleOtherInput,
  setOtherAnswer,
  submitAllAnswers,
  submitImageDecision,
  sendChatMessage,
  setSelectedTask,
  setTasks,
  setEditingProfile,
  setShowProfileModal,
  questionBannerRef,
  taskSubTab,
  setTaskSubTab,
  schedules,
  selectedSchedule,
  scheduleTasks,
  setShowCreateSchedule,
  selectSchedule,
  deleteSchedule,
  toggleSchedulePause,
  triggerSchedule,
  replanSchedule,
  setSelectedSchedule,
  closeSchedule,
  onScheduleUpdated,
  selectedStore,
  stores,
  onOpenVisionSetup,
}: TasksViewProps) {

  const { t } = useTranslation()
  // Gating predicate for the schedule "Run Now" button: true
  // when ANY status is still progressing (pending / queued /
  // designing / planned / running — NOT just `running`). See
  // `taskStates.ts::PROGRESSING_STATUSES`; backend mirror is
  // `tests/unit/test_task_states.py`.
  const hasProgressingScheduleTask = useMemo(
    () => hasProgressingTask(scheduleTasks),
    [scheduleTasks],
  )
  const logsEndRef = useRef<HTMLDivElement>(null)
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const [debugCopied, setDebugCopied] = useState(false)
  const [descExpanded, setDescExpanded] = useState(false)
  const [editingSchedule, setEditingSchedule] = useState<Schedule | null>(null)
  const prevTaskIdRef = useRef(selectedTask?.id)
  if (prevTaskIdRef.current !== selectedTask?.id) {
    prevTaskIdRef.current = selectedTask?.id
    if (descExpanded) setDescExpanded(false)
  }
  const debugCopyTimer = useRef<number>(0)
  useEffect(() => () => window.clearTimeout(debugCopyTimer.current), [])
  const scrollContainerRef = useRef<HTMLDivElement>(null)
  const userNearBottom = useRef(true)

  // The composer's textarea (TaskComposer auto-grows it); "request
  // changes" on a plan focuses it.
  const chatInputRef = useRef<HTMLTextAreaElement>(null)

  const { chatFileInputRef, chatUploading, uploadChatFiles, removeAttachment } =
    useChatUploads(selectedTask?.id ?? null, setChatAttachments)

  // Phase helpers — driven by centralized UI config
  const taskCfg = selectedTask ? getUI(selectedTask.status) : null

  // Unified send bar state
  const canSend = taskCfg?.canSendMessage ?? false
  const isActive = taskCfg?.isActive ?? false

  // The agent is parked awaiting the user (live confirm card, or a
  // pending question) → a follow-up REDIRECTS it rather than queueing.
  // Both gates are interrupted server-side by POST /messages, so the
  // composer always sends normally: a follow-up is a chat message (shown
  // as a bubble), NOT a formal answer to the question card. Answering the
  // card is still done via the card itself (options / "type freely").
  const awaitingUser = isAwaitingUser(conversationItems, !!pendingQuestions)

  // Placeholder changes by state
  const getPlaceholder = () => {
    if (!selectedTask) return t('tasks.chatPlaceholder')
    if (awaitsPlanReview(selectedTask)) return t('tasks.planFeedbackPlaceholder')
    if (selectedTask.status === 'waiting') return t('tasks.wakeMessagePlaceholder')
    if (selectedTask.status === 'completed' || selectedTask.status === 'failed') return t('tasks.followupPlaceholder')
    return t('tasks.chatPlaceholder')
  }

  // Header / plan actions: pending while in flight, error when they fail.
  const taskAction = useTaskAction(selectedTask?.id ?? null)
  const busy = (key: string) => taskAction.pending === key
  const busyCls = (key: string) => (busy(key) ? ' opacity-60 cursor-wait animate-pulse' : '')

  const handleConfirmPlan = () => {
    if (!selectedTask) return
    const id = selectedTask.id
    void taskAction.run('confirmPlan', async () => {
      await api.post(`/api/tasks/${id}/execute-plan`)
      setSelectedTask(prev => prev && prev.id === id ? { ...prev, status: 'running' } : prev)
      setTasks(prev => prev.map(t2 => t2.id === id ? { ...t2, status: 'running' } : t2))
    })
  }

  const getScheduleBadge = (s: Schedule) => formatScheduleBadge(s, t)

  const onetimeTasks = tasks.filter(task => !task.schedule_id)

  const [selectedCollectRecordId, setSelectedCollectRecordId] = useState<string | null>(null)
  const [collectRefreshTick, setCollectRefreshTick] = useState(0)

  const {
    isTaobaoOrTmall,
    isMainImageTab,
    isCollectTab,
    setIsMainImageTabSelected,
    setIsCollectTabSelected,
    onSelectOnetime,
    onSelectScheduled,
    onSelectMainImage,
    onSelectCollect,
  } = useTasksViewNavigation({
    selectedStore,
    taskSubTab,
    setTaskSubTab,
    setSelectedTask,
    setSelectedSchedule,
  })

  // Mobile drill-down: the list and detail are separate full-screen
  // steps. Show detail (task or schedule) full-width and hide the list
  // once something is selected; otherwise the list fills the screen.
  // A task being opened (or that failed to open) takes the detail pane
  // over whatever was open before, so the click visibly did something.
  // A failure while its transcript loads replaces the half-loaded task.
  const openingTask = taskLoad && (selectedTask?.id !== taskLoad.taskId || taskLoad.error != null) ? taskLoad : null
  // The header is up; its transcript is still on the way.
  const loadingTranscript = !!taskLoad && !openingTask
  const mobileShowDetail = isMobile && (!!selectedTask || !!selectedSchedule || !!openingTask || (isMainImageTab && isTaobaoOrTmall) || (isCollectTab && isTaobaoOrTmall))
  const onMobileBack = () => {
    // The opening / failed-to-open pane is route state: leave the route.
    if (openingTask) onLeaveTaskLoad?.()
    else if (selectedTask) setSelectedTask(null)
    else if (isMainImageTab) setIsMainImageTabSelected(false)
    else if (isCollectTab) setIsCollectTabSelected(false)
    // A schedule detail is route state too: leave to ITS scope's list.
    else closeSchedule()
  }

  return (
    <>
      {/* Middle: Task list */}
      <div className={`${mobileShowDetail ? 'hidden ' : 'flex '}${isMobile ? 'w-full' : 'w-80'} bg-white border-r border-gray-200 flex-col`}>
        {taskPanelActive ? (
          <>
            <div className="p-4 pb-0 border-b border-gray-200">
              <div className="flex items-center justify-between mb-2">
                <div className="flex items-center gap-2 min-w-0">
                  {isMobile && (
                    <MobileMenuButton onClick={onOpenNav} label={t('common.menu', 'Menu')} className="-ml-1.5" />
                  )}
                  <h2 className="font-semibold truncate">{taskPanelTitle}</h2>
                </div>
                {!isMainImageTab && (
                  <button
                    onClick={() => (taskSubTab === 'onetime' ? openCreateModal() : setShowCreateSchedule(true))}
                    className="px-3 py-1.5 bg-indigo-600 text-white rounded-lg text-sm font-medium hover:bg-indigo-700 flex items-center gap-1"
                  >
                    <span className="text-base leading-none">+</span> {taskSubTab === 'onetime' ? t('tasks.newTask') : t('schedules.newSchedule')}
                  </button>
                )}
              </div>
              <TasksViewSubTabs
                taskSubTab={taskSubTab}
                isTaobaoOrTmall={isTaobaoOrTmall}
                isMainImageTab={isMainImageTab}
                onSelectOnetime={onSelectOnetime}
                onSelectScheduled={onSelectScheduled}
                onSelectMainImage={onSelectMainImage}
                onSelectCollect={onSelectCollect}
                isCollectTab={isCollectTab}
              />
            </div>
            {showAllTasks && !isMainImageTab && !isCollectTab && taskSubTab === 'onetime' && (
              <div className="px-3 py-2 bg-amber-50 border-b border-amber-200 text-[11px] leading-snug text-amber-900">
                {t('tasks.allStoresHint')}
              </div>
            )}
            <div className="flex-1 overflow-y-auto">
              {isCollectTab && isTaobaoOrTmall ? (
                <CollectItemPane
                  mode="sidebar"
                  stores={stores}
                  selectedStore={selectedStore}
                  selectedRecordId={selectedCollectRecordId}
                  onSelectRecordId={setSelectedCollectRecordId}
                  refreshTick={collectRefreshTick}
                  onCollected={(recordId) => {
                    setSelectedCollectRecordId(recordId)
                    setCollectRefreshTick(c => c + 1)
                  }}
                />
              ) : isMainImageTab && isTaobaoOrTmall && selectedStore ? (
                <MainImageWorkbenchGuide
                  store={selectedStore}
                  onOpenCollect={onSelectCollect}
                  onOpenTasks={onSelectOnetime}
                />
              ) : taskSubTab === 'onetime' ? (
                tasksLoading ? (
                  <div className="flex flex-col items-center justify-center py-12 px-4 text-center">
                    <div className="w-6 h-6 rounded-full border-2 border-indigo-500 border-t-transparent animate-spin mb-3" />
                    <p className="text-sm text-gray-400">{t('tasks.loading', 'Loading tasks...')}</p>
                  </div>
                ) : (
                <>
                  {onetimeTasks.map(task => (
                    <button
                      key={task.id}
                      onClick={() => {
                        sendEvent(FrontendEvent.TASK_OPENED, {
                          task_id: task.id,
                          task_status: task.status,
                          is_planned: !!task.plan_mode,
                          has_error: !!task.error,
                          age_bucket: ageBucket(task.created_at),
                        })
                        selectTask(task); setSelectedSchedule(null)
                      }}
                      className={`ph-sensitive w-full text-left px-4 py-3 hover:bg-gray-50 border-b border-gray-100 ${selectedTask?.id === task.id && !selectedSchedule ? 'bg-indigo-50' : ''} ${task.status === 'waiting' ? 'border-l-3 border-l-amber-400' : ''}`}
                    >
                      <div className="font-medium text-sm truncate">{task.title}</div>
                      {task.description && <div className="text-xs text-gray-400 truncate">{task.description}</div>}
                      <div className="flex items-center gap-2 mt-1 min-w-0">
                        <StatusBadge task={task} />
                        {task.status === 'waiting' && (() => {
                          const wait = parseWaitCondition(task.wait_condition)
                          if (!wait) return null
                          return (
                            <span className={`text-[10px] px-1 py-0.5 rounded whitespace-nowrap shrink-0 ${wait.kind === 'manual' ? 'bg-gray-100 text-gray-500' : 'bg-indigo-50 text-indigo-600'}`}>
                              {t(waitBadgeKey(wait.kind))}
                            </span>
                          )
                        })()}
                        <span className="text-xs text-gray-400 truncate min-w-0 flex-1">{task.created_by_name || 'admin'}</span>
                        <span className="text-xs text-gray-400 whitespace-nowrap shrink-0">{formatDate(task.created_at)}</span>
                      </div>
                    </button>
                  ))}
                  {onetimeTasks.length === 0 && (
                    <div className="flex flex-col items-center justify-center py-12 px-4 text-center">
                      <div className="text-gray-300 text-4xl mb-3">&#9998;</div>
                      <p className="text-sm text-gray-500 mb-3">{t('tasks.noTasks')}</p>
                      <button
                        onClick={() => openCreateModal()}
                        className="px-4 py-2 bg-indigo-600 text-white rounded-lg text-sm font-medium hover:bg-indigo-700"
                      >
                        + {t('tasks.createFirstTask')}
                      </button>
                    </div>
                  )}
                </>
                )
              ) : (
                /* ── Scheduled tab: store-specific + all-stores schedules ── */
                <ScheduleList
                  schedules={schedules}
                  selectedSchedule={selectedSchedule}
                  showAllTasks={showAllTasks}
                  selectedStore={selectedStore}
                  stores={stores}
                  selectSchedule={selectSchedule}
                  setShowCreateSchedule={setShowCreateSchedule}
                  getScheduleBadge={getScheduleBadge}
                />
              )}
            </div>
          </>
        ) : (
          <div className="flex items-center justify-center h-full text-gray-400 text-sm">
            {t('tasks.noStoreSelected')}
          </div>
        )}
      </div>

      {/* Right: Task detail or Schedule detail */}
      <div className={`${isMobile && !mobileShowDetail ? 'hidden ' : 'flex '}flex-1 min-w-0 flex-col bg-gray-50`}>
        {/* Mobile: a slim back bar returns to the list (or schedule). */}
        {isMobile && mobileShowDetail && (
          <button
            onClick={onMobileBack}
            className="flex items-center gap-1.5 px-3 py-2 border-b border-gray-200 bg-white text-sm text-gray-600 hover:bg-gray-50"
          >
            <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" /></svg>
            {t('common.back', 'Back')}
          </button>
        )}
        {openingTask ? (
          <TaskOpenState error={openingTask.error} onRetry={onRetryTaskLoad} />
        ) : isCollectTab && isTaobaoOrTmall ? (
          <CollectItemPane
            mode="detail"
            stores={stores}
            selectedStore={selectedStore}
            selectedRecordId={selectedCollectRecordId}
            onSelectRecordId={setSelectedCollectRecordId}
            refreshTick={collectRefreshTick}
            onCollected={(recordId) => {
              setSelectedCollectRecordId(recordId)
              setCollectRefreshTick(c => c + 1)
            }}
            onRecordUpdated={() => setCollectRefreshTick(c => c + 1)}
            onClose={() => setIsCollectTabSelected(false)}
          />
        ) : isMainImageTab && isTaobaoOrTmall && selectedStore ? (
          <StoreMainImageWorkbenchPane
            selectedStore={selectedStore}
            tasks={tasks}
            selectTask={selectTask}
            setTaskSubTab={setTaskSubTab}
            onClose={() => setIsMainImageTabSelected(false)}
          />
        ) : selectedSchedule && !selectedTask ? (
          <ScheduleDetailView
            schedule={selectedSchedule}
            scheduleTasks={scheduleTasks}
            stores={stores}
            selectedStore={selectedStore}
            showAllTasks={showAllTasks}
            hasProgressingScheduleTask={hasProgressingScheduleTask}
            selectTask={selectTask}
            toggleSchedulePause={toggleSchedulePause}
            triggerSchedule={triggerSchedule}
            replanSchedule={replanSchedule}
            onScheduleUpdated={onScheduleUpdated}
            setEditingSchedule={setEditingSchedule}
            deleteSchedule={deleteSchedule}
            getScheduleBadge={getScheduleBadge}
            formatDate={formatDate}
          />
        ) : selectedTask ? (
          <>
            {/* Fixed header */}
            <div className="bg-white border-b border-gray-200">
              <div className="p-4 pb-0">
                {selectedSchedule && (
                  <button
                    onClick={() => { setSelectedTask(null) }}
                    className="text-xs text-indigo-600 hover:text-indigo-800 mb-2 flex items-center gap-1"
                  >
                    <span>&larr;</span> {t('schedules.backToSchedule')}: {selectedSchedule.title}
                  </button>
                )}
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 min-w-0">
                  <StatusBadge task={selectedTask} />
                  {selectedTask.description ? (
                    <button
                      type="button"
                      aria-expanded={descExpanded}
                      className="flex items-center gap-1.5 hover:text-indigo-600 min-w-0 text-left"
                      onClick={() => setDescExpanded(e => !e)}
                    >
                      <span className={`text-[10px] text-gray-400 transition-transform ${descExpanded ? 'rotate-90' : ''}`}>▶</span>
                      <h2 className="font-semibold break-words min-w-0">{selectedTask.title}</h2>
                    </button>
                  ) : (
                    <h2 className="font-semibold break-words min-w-0">{selectedTask.title}</h2>
                  )}
                  {selectedTask.store_id && (
                    <span className="text-xs text-gray-500 bg-gray-100 px-1.5 py-0.5 rounded">{stores.find(s => s.id === selectedTask.store_id)?.name || selectedTask.store_id.slice(0, 8)}</span>
                  )}
                  <span className="text-xs text-gray-400">{selectedTask.created_by_name || 'admin'}</span>
                </div>
                {selectedTask.description && descExpanded && (
                  <p className="text-sm text-gray-500 mt-1">{selectedTask.description}</p>
                )}
                {/* Plan progress / view plan shortcut */}
                {todoItems.length > 0 ? (
                  <button
                    onClick={() => document.querySelector('[data-plan-card]')?.scrollIntoView({ behavior: 'smooth' })}
                    className="flex items-center gap-1.5 text-xs text-gray-500 hover:text-indigo-600 mt-1"
                  >
                    <span>{t('tasks.stepProgress', { completed: todoItems.filter(ti => ti.status === 'completed').length, total: todoItems.length })}</span>
                    <div className="flex gap-0.5">
                      {todoItems.map((ti, i) => (
                        <div key={i} className={`w-1.5 h-1.5 rounded-full ${
                          ti.status === 'completed' ? 'bg-green-500' :
                          ti.status === 'in_progress' ? 'bg-indigo-500 animate-pulse' :
                          'bg-gray-300'
                        }`} />
                      ))}
                    </div>
                  </button>
                ) : selectedTask.plan ? (
                  <button
                    onClick={() => document.querySelector('[data-plan-card]')?.scrollIntoView({ behavior: 'smooth' })}
                    className="text-xs text-indigo-500 hover:text-indigo-700 mt-1"
                  >
                    {t('tasks.viewPlan', 'View Plan')}
                  </button>
                ) : null}
                {!selectedTask.store_id && selectedTask.status === 'pending' && (
                  <div className="mt-2 text-sm text-amber-600 bg-amber-50 px-3 py-2 rounded">
                    {t('tasks.noStoreWarning')}
                  </div>
                )}
                {selectedTask.error && (
                  <div className="mt-2 text-sm text-red-600 bg-red-50 px-3 py-2 rounded whitespace-pre-line">
                    {selectedTask.error_category
                      ? t(`tasks.error_${selectedTask.error_category}`, selectedTask.error)
                      : selectedTask.error}
                    {selectedTask.error.includes('/api/ziniao/launcher') && (
                      <a href="/api/ziniao/launcher" download className="ml-2 inline-block px-2 py-0.5 bg-indigo-600 text-white rounded text-xs hover:bg-indigo-700">{t('settings.ziniaoDownloadLauncher')}</a>
                    )}
                  </div>
                )}
                <SubtaskList parentTaskId={selectedTask.id} parentStatus={selectedTask.status} onSelect={selectTask} stores={stores} />
                <div className="mt-2 flex gap-2 flex-wrap">
                  {getUI(selectedTask.status).isActive && (
                    <span className="text-xs text-indigo-600 animate-pulse self-center">
                      {selectedTask.status === 'designing' ? t('tasks.designing') : t('tasks.running')}
                    </span>
                  )}
                  {getUI(selectedTask.status).canStopHeader && (
                    <button
                      onClick={() => taskAction.run('stop', stopAgent)}
                      disabled={busy('stop')} aria-busy={busy('stop')}
                      className={`px-3 py-1 text-xs bg-red-600 text-white rounded hover:bg-red-700${busyCls('stop')}`}
                    >
                      {t('tasks.stopTask')}
                    </button>
                  )}
                  {getUI(selectedTask.status).canRetry && (
                    <>
                      {/* Continue: non-destructive resume — keeps context. */}
                      <button
                        onClick={() => taskAction.run('continue', () => continueTask(selectedTask.id))}
                        disabled={busy('continue')} aria-busy={busy('continue')}
                        className={`px-3 py-1 text-xs text-gray-600 border border-gray-300 rounded hover:bg-gray-100${busyCls('continue')}`}
                      >
                        {t('tasks.continue')}
                      </button>
                      {/* Retry: destructive fresh restart — confirm first. */}
                      <button
                        onClick={() => {
                          if (confirm(t('tasks.retryConfirm'))) {
                            void taskAction.run('retry', () => retryTask(selectedTask.id))
                          }
                        }}
                        disabled={busy('retry')} aria-busy={busy('retry')}
                        className={`px-3 py-1 text-xs text-gray-600 border border-gray-300 rounded hover:bg-gray-100${busyCls('retry')}`}
                      >
                        {selectedTask.status === 'completed'
                          ? t('tasks.rerun')
                          : t('tasks.retry')}
                      </button>
                    </>
                  )}
                  {!getUI(selectedTask.status).isActive && !selectedTask.is_plan_only && (
                    <button
                      onClick={() => deleteTask(selectedTask.id)}
                      className="px-3 py-1 text-xs text-red-600 border border-red-300 rounded hover:bg-red-50"
                    >
                      {t('common.delete')}
                    </button>
                  )}
                  {taskAction.error && (
                    <span role="alert" data-testid="task-action-error" className="text-xs text-red-600 self-center">
                      {taskAction.error}
                    </span>
                  )}
                </div>
              </div>
              <div className="border-b border-gray-200 mt-3" />
            </div>

            {/* Scrollable conversation stream */}
            <div
              ref={scrollContainerRef}
              data-testid="conversation-scroll"
              onScroll={() => {
                const el = scrollContainerRef.current
                if (el) userNearBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 100
              }}
              className="flex-1 overflow-y-auto px-4 sm:px-6 py-6"
            >
              <div className="w-full">
              {loadingTranscript && <TranscriptLoading />}
              {debugMode ? (
                /* Debug mode: raw messages */
                <div className="mb-4">
                  {agentMessages.length > 0 ? (
                    <div className="overflow-y-auto overflow-x-hidden bg-gray-900 rounded-lg border border-gray-700">
                      <div className="flex items-center justify-between px-3 py-1.5 border-b border-gray-700">
                        <span className="text-[10px] text-gray-500">{agentMessages.filter(m => m.role !== '_streaming').length} messages</span>
                        <button
                          onClick={() => {
                            const text = agentMessages.filter(m => m.role !== '_streaming').map(m => `[${m.role}] ${m.content}`).join('\n')
                            navigator.clipboard.writeText(text).then(() => {
                              setDebugCopied(true)
                              const tid = window.setTimeout(() => setDebugCopied(false), 1500)
                              debugCopyTimer.current = tid
                            }).catch(() => {})
                          }}
                          className="text-[10px] text-gray-400 hover:text-gray-200 px-1.5 py-0.5 rounded hover:bg-gray-700"
                        >{debugCopied ? t('tasks.copied') : t('tasks.copyAll')}</button>
                      </div>
                      <div className="p-3 space-y-1">
                      {agentMessages.filter(m => m.role !== '_streaming').map((msg, i) => (
                        <div key={i} className="text-xs font-mono min-w-0">
                          <span className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-bold mr-1.5 ${
                            msg.role === 'assistant' || msg.role === 'result' ? 'bg-green-900 text-green-300' :
                            msg.role === 'user' ? 'bg-indigo-900 text-indigo-300' :
                            msg.role === 'tool_use' ? 'bg-indigo-900 text-indigo-300' :
                            msg.role === 'system' ? 'bg-red-900 text-red-300' :
                            'bg-gray-700 text-gray-400'
                          }`}>{msg.role}</span>
                          <span className="text-gray-300 whitespace-pre-wrap break-all">{msg.content}</span>
                        </div>
                      ))}
                      <div ref={messagesEndRef} />
                      </div>
                    </div>
                  ) : isActive ? (
                    <div className="flex items-center gap-3 px-4 py-4 bg-indigo-50 rounded-lg border border-indigo-200">
                      <div className="w-5 h-5 rounded-full border-2 border-indigo-500 border-t-transparent animate-spin shrink-0" />
                      <div className="text-sm font-medium text-indigo-700">{t('tasks.agentStarting')}</div>
                    </div>
                  ) : null}
                </div>
              ) : (
                /* Normal mode: conversation stream */
                <ConversationStream
                  items={conversationItems}
                  todoItems={todoItems}
                  task={selectedTask}
                  steps={steps}
                  screenshots={screenshots}
                  pendingQuestions={pendingQuestions}
                  selectedAnswers={selectedAnswers}
                  otherInputs={otherInputs}
                  showOtherInput={showOtherInput}
                  onSelectAnswer={selectAnswer}
                  onSetAnswer={setAnswer}
                  onToggleOther={toggleOtherInput}
                  onSetOtherAnswer={setOtherAnswer}
                  onSubmitAll={submitAllAnswers}
                  onConfirmPlan={handleConfirmPlan} onImageDecision={submitImageDecision}
                  onRequestChanges={() => {
                    const input = chatInputRef.current
                    if (input) { input.focus(); input.placeholder = t('tasks.planFeedbackPlaceholder') }
                  }}
                  questionBannerRef={questionBannerRef}
                  isActive={isActive} userNearBottom={userNearBottom}
                  onOpenVisionSetup={onOpenVisionSetup}
                />
              )}

              {/* Logs */}
              {logs.length > 0 && (
                <div className="mt-6">
                  <h3 className="text-sm font-semibold text-gray-600 mb-2">Logs</h3>
                  <div className="bg-gray-900 text-green-400 rounded-lg p-3 text-xs font-mono max-h-48 overflow-y-auto">
                    {logs.map((log, i) => <div key={i}>{log}</div>)}
                    <div ref={logsEndRef} />
                  </div>
                </div>
              )}
              </div>
            </div>

            {/* Fixed footer */}
            <div className="bg-white border-t border-gray-200 px-4 sm:px-6 py-3">
              <div className="w-full space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                {taskAI && onTaskAIChange && (
                  <TaskModelPicker profiles={profiles} presets={taskModelPresets} selection={taskAI} onChange={onTaskAIChange} />
                )}
                {taskAI && (
                  taskAI.profileId !== (selectedTask.ai_profile_id || currentUser?.default_profile_id || 'default') ||
                  (taskAI.model?.trim() || null) !== (selectedTask.ai_model ?? null)
                ) && <span className="text-xs text-amber-600">{t('chat.taskAIChangeHint')}</span>}
                <button
                  onClick={() => { setEditingProfile(undefined); setShowProfileModal(true) }}
                  className="text-xs text-gray-400 hover:text-indigo-600"
                  title={t('chat.manageProfiles')}
                >
                  <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.066 2.573c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.573 1.066c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.066-2.573c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" /><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" /></svg>
                </button>
                {/* Mode picker: Auto vs. Review plan first */}
                {getUI(selectedTask.status).showModeToggle && (() => {
                  const planMode = selectedTask.plan_mode
                  const description = planMode
                    ? t('tasks.modePlanDesc')
                    : t('tasks.modeAutoDesc')
                  const setMode = (newVal: boolean) => {
                    if (newVal === planMode) return
                    const id = selectedTask.id
                    void taskAction.run('mode', async () => {
                      await api.patch(`/api/tasks/${id}/review-plan`, { plan_mode: newVal })
                      setSelectedTask(prev => prev && prev.id === id ? { ...prev, plan_mode: newVal } : prev)
                      setTasks(prev => prev.map(t2 => t2.id === id ? { ...t2, plan_mode: newVal } : t2))
                      // Only this task: the default lives in Settings → General.
                    })
                  }
                  return (
                    <div className="flex items-center gap-1.5 flex-shrink-0">
                      <div aria-busy={busy('mode')} className={`inline-flex items-center rounded-md border border-gray-200 bg-gray-50 p-0.5${busyCls('mode')}`}>
                        <button
                          type="button"
                          aria-pressed={!planMode}
                          onClick={() => setMode(false)}
                          className={`px-2 py-0.5 text-xs rounded transition-colors ${!planMode ? 'bg-white text-gray-800 shadow-sm' : 'text-gray-500 hover:text-gray-700'}`}
                        >
                          {t('tasks.modeAuto')}
                        </button>
                        <button
                          type="button"
                          aria-pressed={planMode}
                          onClick={() => setMode(true)}
                          className={`px-2 py-0.5 text-xs rounded transition-colors ${planMode ? 'bg-white text-gray-800 shadow-sm' : 'text-gray-500 hover:text-gray-700'}`}
                        >
                          {t('tasks.modePlan')}
                        </button>
                      </div>
                      <span className="text-[11px] text-gray-400 hidden md:inline">{description}</span>
                    </div>
                  )
                })()}
                <TaskUsageMeter usage={selectedTask} />
                <div className="flex-1" />
                <div
                  onClick={() => setDebugMode(d => !d)}
                  onKeyDown={e => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); e.currentTarget.click() } }}
                  tabIndex={0}
                  className="flex items-center gap-1.5 cursor-pointer select-none flex-shrink-0"
                  role="switch"
                  aria-checked={debugMode}
                >
                  <span className="text-xs text-gray-400">{t('tasks.debugMode')}</span>
                  <div className={`relative w-8 h-4 rounded-full transition-colors ${debugMode ? 'bg-indigo-500' : 'bg-gray-300'}`}>
                    <div className={`absolute top-0.5 left-0.5 w-3 h-3 bg-white rounded-full transition-transform pointer-events-none ${debugMode ? 'translate-x-4' : ''}`} />
                  </div>
                </div>
              </div>

              {/* Plan feedback hint */}
              {awaitsPlanReview(selectedTask) && (
                <div className="text-xs text-indigo-500 mb-1">
                  {t('tasks.planFeedbackHint', 'Send feedback to revise the plan, or confirm to execute')}
                </div>
              )}

              <TaskComposer
                key={selectedTask.id}
                draft={chatDraft} taskId={selectedTask.id}
                fileInputRef={chatFileInputRef} uploading={chatUploading}
                uploadFiles={uploadChatFiles} attachments={chatAttachments}
                setAttachments={setChatAttachments}
                onRemoveAttachment={removeAttachment} inputRef={chatInputRef}
                canSend={canSend} isActive={isActive} awaitingUser={awaitingUser}
                onSend={sendChatMessage} placeholder={getPlaceholder()}
              />
              </div>
            </div>
          </>
        ) : selectedStore && isTaobaoOrTmall && taskSubTab === 'onetime' ? (
          <TaobaoQuickActions
            store={selectedStore}
            onOpenMainImage={onSelectMainImage}
            onOpenCollect={onSelectCollect}
            onStartSkillTask={(prompt) => openCreateModal(prompt)}
          />
        ) : (
          <div className="flex items-center justify-center h-full text-gray-400">
            {taskPanelActive ? t('tasks.selectTaskHint') : t('tasks.selectStoreHint')}
          </div>
        )}
      </div>
      {editingSchedule && (
        <EditScheduleModal
          schedule={editingSchedule}
          onClose={() => setEditingSchedule(null)}
          onUpdated={(updated) => {
            onScheduleUpdated(updated)
            setEditingSchedule(null)
          }}
        />
      )}
    </>
  )
}
