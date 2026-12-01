import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import {
  api,
  buildMain34MethodBody,
  main34Api,
  runMain34GenerateAndReview,
  type Main34AiGenerationMode,
  type Main34AiModels,
  type Main34BannerNotice,
  type Main34MethodOptions,
  type Main34ReviewLoopEntry,
} from '../api'
import type {
  BatchJobOut,
  GenerationMethod,
  Main34Counts,
  Main34Item,
  ScanJobOut,
  Store,
  WritebackPlanSlot,
} from '../types'
import {
  activeBatchItemIds,
  applyJobItems,
  batchJobOutcome,
  batchJobSlotStats,
  canResumeBatch,
  isBatchEligibleStatus,
  isBatchJobActive,
} from '../components/mainImageWorkbench/batchJobHelpers'
import { isBatchSseConnected, watchBatchProgress } from '../components/mainImageWorkbench/batchLiveProgress'
import {
  canResumeScanJob,
  isScanJobActive,
  scanJobOutcomeNotice,
  scanJobResumeSummary,
} from '../components/mainImageWorkbench/scanJobHelpers'
import { isScanSseConnected, watchScanProgress } from '../components/mainImageWorkbench/scanLiveProgress'
import { HumanReviewModal } from '../components/mainImageWorkbench/HumanReviewModal'
import { ImageLightboxModal } from '../components/mainImageWorkbench/ImageLightboxModal'
import { ManualFallbackBanner } from '../components/mainImageWorkbench/ManualFallbackBanner'
import { QianniuMaterialEntries } from '../components/mainImageWorkbench/QianniuMaterialEntries'
import { ReasonModal, EvidenceModal } from '../components/mainImageWorkbench/WorkbenchModals'
import { WorkbenchTable } from '../components/mainImageWorkbench/WorkbenchTable'
import { WorkbenchToolbar } from '../components/mainImageWorkbench/WorkbenchToolbar'
import { REVIEW_MODEL_OPTIONS } from '../components/mainImageWorkbench/workbenchOptions'
import type { PromptStyleValue } from '../components/mainImageWorkbench/workbenchOptions'
import { countItemTargetSlots, resolveItemSlots } from '../components/mainImageWorkbench/statusConfig'
import { applyStatusDeltaToCounts } from '../components/mainImageWorkbench/slotUploadHelpers'

const INITIAL_COUNTS: Main34Counts = {
  missing_3_4: 0, generating: 0, ai_rejected: 0,
  pending_human_review: 0, pending_writeback: 0, readback_failed: 0, done: 0,
}

export const BATCH_CONCURRENCY = 5

// Manual captcha clearing: the human drags the slider in the opened
// challenge page, so the workbench can only watch for the result.
const CAPTCHA_POLL_INTERVAL_MS = 3000
const CAPTCHA_POLL_MAX_ATTEMPTS = 40
const DEFAULT_PAGE_SIZE = 50

const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms))


export interface MainImageWorkbenchProps {
  store: Store
  onOpenTask?: (taskId: string) => void
  className?: string
}

function formatDate(dateStr?: string | null): string {
  if (!dateStr) return '--'
  const d = new Date(dateStr)
  if (isNaN(d.getTime())) return '--'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}.${pad(d.getMonth() + 1)}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function MainImageWorkbench({
  store,
  onOpenTask,
  className = '',
}: MainImageWorkbenchProps) {
  const { t } = useTranslation()

  const [items, setItems] = useState<Main34Item[]>([])
  const [totalItems, setTotalItems] = useState(0)
  const [counts, setCounts] = useState<Main34Counts>(INITIAL_COUNTS)
  const [shelfCounts, setShelfCounts] = useState<Record<string, number>>({})
  const [lastScannedAt, setLastScannedAt] = useState<string | null>(null)
  const [lastBatchSupported, setLastBatchSupported] = useState(false)
  const [lastScanJobsSupported, setLastScanJobsSupported] = useState(false)
  const [loading, setLoading] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [activeScanJob, setActiveScanJob] = useState<ScanJobOut | null>(null)
  const [resumableScanJob, setResumableScanJob] = useState<ScanJobOut | null>(null)
  const [cancellingScan, setCancellingScan] = useState(false)
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [shelfStatusFilter, setShelfStatusFilter] = useState<string>('all')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const [searchQuery, setSearchQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [generationMethod, setGenerationMethod] = useState<GenerationMethod>('ai')
  const [aiMode, setAiMode] = useState<Main34AiGenerationMode>('outpaint')
  const [promptStyle, setPromptStyle] = useState<PromptStyleValue>('extend')
  const [aiModel, setAiModel] = useState<string>('')
  const [reviewModel, setReviewModel] = useState<string>(REVIEW_MODEL_OPTIONS[0].value)
  // The server owns the model catalogue; an empty list means "use the
  // toolbar's built-in fallback" so a failed fetch never blocks the UI.
  const [aiModels, setAiModels] = useState<Main34AiModels | null>(null)

  const [bannerNotice, setBannerNotice] = useState<Main34BannerNotice | null>(null)
  const [captchaBusy, setCaptchaBusy] = useState(false)
  const [openingBrowser, setOpeningBrowser] = useState(false)
  const [batchProgress, setBatchProgress] = useState<{ submitted: number; total: number } | null>(null)
  const [activeBatchJob, setActiveBatchJob] = useState<BatchJobOut | null>(null)
  const [interruptedBatch, setInterruptedBatch] = useState<BatchJobOut | null>(null)
  const [cancellingBatch, setCancellingBatch] = useState(false)
  const [reviewLoops, setReviewLoops] = useState<Record<string, Main34ReviewLoopEntry>>({})
  const [writebackPlans, setWritebackPlans] = useState<Record<string, WritebackPlanSlot[]>>({})

  const [reviewState, setReviewState] = useState<{ item: Main34Item; slotIndex?: number } | null>(null)
  const [lightboxState, setLightboxState] = useState<{ item: Main34Item; slotIndex: number } | null>(null)
  const [evidenceItem, setEvidenceItem] = useState<Main34Item | null>(null)
  const [reasonItem, setReasonItem] = useState<Main34Item | null>(null)
  const [actionLoading, setActionLoading] = useState<Record<string, boolean>>({})

  const inFlightActionsRef = useRef<Set<string>>(new Set())
  const mountedRef = useRef(true)
  const activeStoreIdRef = useRef(store.id)
  const activeBatchJobRef = useRef<BatchJobOut | null>(null)
  const batchWatchRef = useRef<AbortController | null>(null)
  const resumedStoreIdRef = useRef<string | null>(null)
  const activeScanJobRef = useRef<ScanJobOut | null>(null)
  const scanWatchRef = useRef<AbortController | null>(null)
  const scanResumedStoreIdRef = useRef<string | null>(null)
  // Bumped by every captcha run and on unmount / store switch, so a
  // poll loop that is no longer the current one stops instead of
  // calling setState on an unmounted component.
  const captchaRunTokenRef = useRef(0)

  const [humanChecks, setHumanChecks] = useState({ check1: false, check2: false, check3: false })
  const [rejectNote, setRejectNote] = useState('')
  const [submittingReview, setSubmittingReview] = useState(false)

  const abortCtrlRef = useRef<AbortController | null>(null)
  const requestIdRef = useRef(0)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      batchWatchRef.current?.abort()
      scanWatchRef.current?.abort()
    }
  }, [])

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(prev => {
        if (prev !== searchQuery) setPage(1)
        return searchQuery
      })
    }, 300)
    return () => clearTimeout(timer)
  }, [searchQuery])

  useEffect(() => {
    activeStoreIdRef.current = store.id
    abortCtrlRef.current?.abort()
    inFlightActionsRef.current.clear()
    captchaRunTokenRef.current++
    batchWatchRef.current?.abort()
    scanWatchRef.current?.abort()
    setInterruptedBatch(null)
    resumedStoreIdRef.current = null
    activeBatchJobRef.current = null
    setActiveScanJob(null)
    activeScanJobRef.current = null
    setResumableScanJob(null)
    scanResumedStoreIdRef.current = null
    setScanning(false)
    setCancellingScan(false)
    setCaptchaBusy(false)
    setOpeningBrowser(false)
    setItems([])
    setTotalItems(0)
    setShelfCounts({})
    setLastScannedAt(null)
    setLastBatchSupported(false)
    setLastScanJobsSupported(false)
    setSelectedIds(new Set())
    setStatusFilter('all')
    setShelfStatusFilter('all')
    setPage(1)
    setSearchQuery('')
    setDebouncedQuery('')
    setBannerNotice(null)
    setBatchProgress(null)
    setActiveBatchJob(null)
    setCancellingBatch(false)
    setReviewLoops({})
    setWritebackPlans({})
    setReviewState(null)
    setLightboxState(null)
    setEvidenceItem(null)
    setReasonItem(null)
    setActionLoading({})
  }, [store.id])

  const loadData = useCallback(async (
    filter?: string,
    query?: string,
    targetPage?: number,
    targetPageSize?: number,
    targetShelf?: string,
  ) => {
    if (abortCtrlRef.current) {
      abortCtrlRef.current.abort()
    }
    const ctrl = new AbortController()
    abortCtrlRef.current = ctrl
    const currentRequestId = ++requestIdRef.current

    try {
      setLoading(true)
      const targetFilter = filter !== undefined ? filter : statusFilter
      const targetQuery = query !== undefined ? query : debouncedQuery
      const resolvedPage = targetPage !== undefined ? targetPage : page
      const resolvedPageSize = targetPageSize !== undefined ? targetPageSize : pageSize
      const resolvedShelf = targetShelf !== undefined ? targetShelf : shelfStatusFilter
      const res = await main34Api.getItems(store.id, {
        status: targetFilter !== 'all' ? targetFilter : undefined,
        shelf_status: resolvedShelf !== 'all' ? resolvedShelf : undefined,
        q: targetQuery || undefined,
        limit: resolvedPageSize,
        offset: (resolvedPage - 1) * resolvedPageSize,
        signal: ctrl.signal,
      })
      if (currentRequestId === requestIdRef.current && !ctrl.signal.aborted && res) {
        if (Array.isArray(res.items)) {
          setItems(res.items)
        }
        if (res.counts) {
          setCounts(res.counts)
        }
        if (res.shelf_counts) {
          setShelfCounts(res.shelf_counts)
        }
        setTotalItems(typeof res.total === 'number' ? res.total : (res.items?.length ?? 0))
        setLastBatchSupported(res.batch_jobs_supported === true)
        setLastScanJobsSupported(res.scan_jobs_supported === true)
        if (res.last_scanned_at) {
          setLastScannedAt(res.last_scanned_at)
        }
      }
    } catch (err: unknown) {
      if (currentRequestId === requestIdRef.current && !ctrl.signal.aborted) {
        console.error('Failed to load 3:4 workbench data:', err)
        const msg = err instanceof Error ? err.message : String(err)
        setBannerNotice({ type: 'error', text: msg })
      }
    } finally {
      if (currentRequestId === requestIdRef.current && !ctrl.signal.aborted) {
        setLoading(false)
      }
    }
  }, [store.id, statusFilter, shelfStatusFilter, debouncedQuery, page, pageSize])

  useEffect(() => {
    loadData(statusFilter, debouncedQuery, page, pageSize, shelfStatusFilter)
    return () => {
      if (abortCtrlRef.current) {
        abortCtrlRef.current.abort()
      }
    }
  }, [loadData, statusFilter, debouncedQuery, page, pageSize, shelfStatusFilter])

  useEffect(() => {
    const targetStoreId = store.id
    let cancelled = false
    void main34Api
      .getAiModels(targetStoreId)
      .then(models => {
        if (!cancelled && mountedRef.current && activeStoreIdRef.current === targetStoreId) {
          setAiModels(models)
        }
      })
      .catch(() => {
        // The pickers fall back to their built-in list; nothing to report.
      })
    return () => { cancelled = true }
  }, [store.id])

  useEffect(() => {
    const pendingItems = items.filter(i => i.status === 'pending_writeback')
    if (pendingItems.length === 0) return
    const targetStoreId = store.id
    let cancelled = false

    Promise.all(
      pendingItems.map(async item => {
        try {
          const plan = await main34Api.getWritebackPlan(targetStoreId, item.item_id)
          if (!cancelled && mountedRef.current && activeStoreIdRef.current === targetStoreId && plan?.slots) {
            setWritebackPlans(prev => ({ ...prev, [item.item_id]: plan.slots }))
          }
        } catch {
          // Optional endpoint until M34/M35 merges; local fallback already lists 1_<itemId>_<n>.jpg
        }
      }),
    )

    return () => { cancelled = true }
  }, [items, store.id])

  const runScanPolling = useCallback(async (
    targetStoreId: string,
    initialJob: ScanJobOut,
    opts?: { waitForUpdate?: boolean },
  ) => {
    scanWatchRef.current?.abort()
    const ctrl = new AbortController()
    scanWatchRef.current = ctrl
    const watcher = watchScanProgress(initialJob.job_id, ctrl.signal)
    const isCurrent = () =>
      mountedRef.current &&
      activeStoreIdRef.current === targetStoreId &&
      !ctrl.signal.aborted

    setScanning(true)
    setActiveScanJob(initialJob)
    activeScanJobRef.current = initialJob
    setResumableScanJob(null)

    let waitNext = opts?.waitForUpdate ?? true
    let lastPersisted = initialJob.persisted_count
    let lastCompletedPage = initialJob.last_completed_page
    let consecutivePollErrors = 0

    try {
      while (isCurrent()) {
        if (waitNext) {
          await watcher.wait()
        }
        waitNext = true
        if (!isCurrent()) return
        let job: ScanJobOut
        try {
          job = await main34Api.getScanJob(targetStoreId, initialJob.job_id)
          consecutivePollErrors = 0
        } catch (err) {
          if (!isCurrent()) return
          consecutivePollErrors += 1
          if (consecutivePollErrors < 4) {
            await sleep(1500)
            continue
          }
          throw err
        }
        if (!isCurrent()) return
        setActiveScanJob(job)
        activeScanJobRef.current = job
        const progressed =
          job.persisted_count !== lastPersisted ||
          job.last_completed_page !== lastCompletedPage
        if (progressed) {
          lastPersisted = job.persisted_count
          lastCompletedPage = job.last_completed_page
          void loadData()
        }
        if (isScanJobActive(job)) continue

        setActiveScanJob(null)
        activeScanJobRef.current = null
        setScanning(false)
        setResumableScanJob(canResumeScanJob(job) ? job : null)
        const notice = scanJobOutcomeNotice(job, t)
        if (notice) setBannerNotice(notice)
        await loadData()
        return
      }
    } catch (err: unknown) {
      if (isCurrent()) {
        const msg = err instanceof Error ? err.message : String(err)
        setBannerNotice({
          type: 'error',
          text: t('mainImageWorkbench.scanJob.pollFailed', {
            detail: msg,
            defaultValue: `盘点状态查询暂时中断：${msg}。已保存的商品已保留，可稍后刷新页面或点击「继续盘点」。`,
          }),
        })
        await loadData()
      }
    } finally {
      watcher.stop()
      if (isCurrent()) {
        setActiveScanJob(null)
        activeScanJobRef.current = null
        setScanning(false)
      }
    }
  }, [loadData, t])

  useEffect(() => {
    if (!lastScanJobsSupported || scanResumedStoreIdRef.current === store.id) return
    scanResumedStoreIdRef.current = store.id
    const targetStoreId = store.id
    void main34Api.getLatestScanJob(targetStoreId)
      .then(latest => {
        if (
          !mountedRef.current ||
          activeStoreIdRef.current !== targetStoreId ||
          !latest ||
          activeScanJobRef.current !== null
        ) {
          return
        }
        if (isScanJobActive(latest)) {
          void runScanPolling(targetStoreId, latest, { waitForUpdate: !isScanSseConnected() })
        } else if (canResumeScanJob(latest)) {
          setResumableScanJob(latest)
        }
      })
      .catch(() => null)
  }, [lastScanJobsSupported, store.id, runScanPolling])

  const startScanJob = async (resume: boolean) => {
    if (scanning || activeScanJobRef.current !== null) return
    const targetStoreId = store.id
    if (lastScanJobsSupported) {
      try {
        setScanning(true)
        setBannerNotice(null)
        const job = await main34Api.createScanJob(targetStoreId, {
          mode: 'auto',
          resume,
        })
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        setResumableScanJob(null)
        if (isScanJobActive(job)) {
          await runScanPolling(targetStoreId, job, { waitForUpdate: true })
        } else {
          setScanning(false)
          setResumableScanJob(canResumeScanJob(job) ? job : null)
          const notice = scanJobOutcomeNotice(job, t)
          if (notice) setBannerNotice(notice)
          await loadData()
        }
      } catch (err: unknown) {
        console.error('Failed to start scan job:', err)
        if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
          const msg = err instanceof Error ? err.message : String(err)
          setBannerNotice({ type: 'error', text: msg })
          setScanning(false)
          await loadData()
        }
      }
      return
    }
    try {
      setScanning(true)
      setBannerNotice(null)
      const res = await main34Api.scan(targetStoreId, [], {
        mode: 'auto',
        ...(resume ? { resume: true } : {}),
      })
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'info',
          text: res.detail || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要滑块验证或人工确认，系统已为您准备好合规图片：'),
        })
      } else if (res && res.detail) {
        setBannerNotice({
          type: res.ok ? 'info' : 'error',
          text: res.detail,
        })
      }
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to scan store images:', err)
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        const msg = err instanceof Error ? err.message : String(err)
        setBannerNotice({ type: 'error', text: msg })
        await loadData()
      }
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setScanning(false)
      }
    }
  }

  const handleOpenBrowser = async () => {
    if (openingBrowser) return
    const targetStoreId = store.id
    setOpeningBrowser(true)
    setBannerNotice(null)
    try {
      await api.post(`/api/stores/${targetStoreId}/browser/start?open_home=1`)
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      setBannerNotice({
        type: 'info',
        text: t('taobaoQuick.browserStarted', '已启动该店铺浏览器，如未登录请在弹出的窗口中扫码或登录千牛。'),
      })
    } catch (err: unknown) {
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      setBannerNotice({
        type: 'error',
        text: err instanceof Error ? err.message : t('taobaoQuick.browserStartFailed', '启动店铺浏览器失败'),
      })
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setOpeningBrowser(false)
      }
    }
  }

  const handleScan = () => startScanJob(false)
  const handleResumeScan = () => startScanJob(true)

  const handleCancelScan = async () => {
    const currentJob = activeScanJobRef.current
    if (!currentJob || cancellingScan) return
    const targetStoreId = store.id
    setCancellingScan(true)
    try {
      const cancelled = await main34Api.cancelScanJob(targetStoreId, currentJob.job_id)
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      scanWatchRef.current?.abort()
      setActiveScanJob(null)
      activeScanJobRef.current = null
      setScanning(false)
      setResumableScanJob(canResumeScanJob(cancelled) ? cancelled : null)
      const notice = scanJobOutcomeNotice(cancelled, t)
      if (notice) setBannerNotice(notice)
      await loadData()
    } catch (err: unknown) {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
      }
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setCancellingScan(false)
      }
    }
  }

  const patchItemInList = useCallback((updated: Main34Item) => {
    const matches = (row: Main34Item) =>
      row.id === updated.id || (Boolean(updated.item_id) && row.item_id === updated.item_id)
    setItems(prev => {
      const old = prev.find(matches)
      if (old && old.status !== updated.status) {
        setCounts(c => applyStatusDeltaToCounts(c, old.status, updated.status))
      }
      return prev.map(row => (matches(row) ? updated : row))
    })
    setReviewState(prev => (prev && matches(prev.item) ? { ...prev, item: updated } : prev))
  }, [])

  // M39: slot upload / withdraw / per-slot confirm from a row updates the row
  // in place and refreshes the top stat cards without a full manual reload.
  const handleRowItemUpdated = useCallback((updated: Main34Item) => {
    patchItemInList(updated)
    void loadData()
  }, [patchItemInList, loadData])

  const updateReviewLoop = useCallback((itemId: string, entry: Main34ReviewLoopEntry | null) => {
    setReviewLoops(prev => {
      if (!entry) {
        if (!(itemId in prev)) return prev
        const next = { ...prev }
        delete next[itemId]
        return next
      }
      return { ...prev, [itemId]: entry }
    })
  }, [])

  const withRowAction = async (
    itemId: string,
    label: string,
    fn: (targetStoreId: string) => Promise<void>,
    refreshOnError = false,
  ) => {
    if (inFlightActionsRef.current.has(itemId)) return
    const targetStoreId = store.id
    inFlightActionsRef.current.add(itemId)
    try {
      setActionLoading(prev => ({ ...prev, [itemId]: true }))
      setBannerNotice(null)
      await fn(targetStoreId)
    } catch (err: unknown) {
      console.error(`Failed to ${label}:`, err)
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
        if (refreshOnError) await loadData()
      }
    } finally {
      inFlightActionsRef.current.delete(itemId)
      if (mountedRef.current) setActionLoading(prev => ({ ...prev, [itemId]: false }))
    }
  }

  // Always name the method the toolbar is showing. `undefined` here used to
  // mean "let the server keep each slot's previous method", which made 智能扩边
  // a no-op on any slot that had ever run as AI.
  const methodOptions: Main34MethodOptions = generationMethod === 'ai'
    ? { generationMethod, aiMode, promptStyle, aiModel: aiModel || undefined }
    : { generationMethod }
  // The reviewer model applies to every candidate, however it was produced.
  const reviewOptions = { reviewModel }

  const handleGenerateOrRetry = (item: Main34Item) =>
    withRowAction(
      item.id,
      'generate/retry item',
      async targetStoreId => {
        const outcome = await runMain34GenerateAndReview(
          targetStoreId,
          item,
          {
            isActive: () => mountedRef.current && activeStoreIdRef.current === targetStoreId,
            onItemUpdate: patchItemInList,
            onReviewLoopChange: updateReviewLoop,
          },
          { ...methodOptions, ...reviewOptions },
        )
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        if (outcome?.notice) setBannerNotice(outcome.notice)
        await loadData()
      },
      true,
    )

  const handleRetrySlot = (
    item: Main34Item,
    slotIndex: number,
    options?: {
      borrowSourceSlot?: number
      referenceSlots?: number[]
      targetAspect?: '3:4' | '1:1'
    },
  ) =>
    withRowAction(
      item.id,
      `retry slot ${slotIndex}`,
      async targetStoreId => {
        const outcome = await runMain34GenerateAndReview(
          targetStoreId,
          item,
          {
            isActive: () => mountedRef.current && activeStoreIdRef.current === targetStoreId,
            onItemUpdate: patchItemInList,
            onReviewLoopChange: updateReviewLoop,
          },
          {
            slotIndices: [slotIndex],
            ...(options?.borrowSourceSlot
              ? { borrowSourceSlot: options.borrowSourceSlot }
              : {}),
            ...(options?.referenceSlots?.length
              ? { referenceSlots: options.referenceSlots }
              : {}),
            ...(options?.targetAspect ? { targetAspect: options.targetAspect } : {}),
            ...methodOptions,
            ...reviewOptions,
          },
        )
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        if (outcome?.notice) setBannerNotice(outcome.notice)
        await loadData()
      },
      true,
    )

  const handleResetItem = (item: Main34Item) =>
    withRowAction(
      item.id,
      'reset stuck item',
      async targetStoreId => {
        const updated = await main34Api.resetStuck(targetStoreId, item.item_id)
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        setBannerNotice({
          type: 'success',
          text:
            updated.status === 'pending_human_review'
              ? t('mainImageWorkbench.actions.resetToHumanReview', '已重置：候选图已生成，已转为待人工看图')
              : t('mainImageWorkbench.actions.resetToMissing', '已重置：可以重新生成'),
        })
        await loadData()
      },
      true,
    )

  const clearBatchBusy = useCallback((ids: Iterable<string>) => {
    const idList = Array.from(ids)
    for (const id of idList) inFlightActionsRef.current.delete(id)
    if (!mountedRef.current) return
    setActionLoading(prev => {
      const next = { ...prev }
      for (const id of idList) next[id] = false
      return next
    })
  }, [])

  const syncBatchBusy = useCallback((job: BatchJobOut, trackedIds: Set<string>) => {
    const active = new Set(activeBatchItemIds(job))
    const finished = new Set(job.items.filter(row => !active.has(row.id)).map(row => row.id))
    for (const id of finished) inFlightActionsRef.current.delete(id)
    for (const id of active) inFlightActionsRef.current.add(id)
    if (!mountedRef.current) return
    setActionLoading(prev => {
      const next = { ...prev }
      for (const id of trackedIds) {
        if (finished.has(id)) next[id] = false
        else if (active.has(id)) next[id] = true
      }
      for (const id of active) next[id] = true
      for (const id of finished) next[id] = false
      return next
    })
  }, [])

  const runBatchPolling = useCallback(async (
    targetStoreId: string,
    initialJob: BatchJobOut,
    trackedIds: Iterable<string>,
    options?: { extraSkipped?: number; waitForUpdate?: boolean },
  ) => {
    batchWatchRef.current?.abort()
    const controller = new AbortController()
    batchWatchRef.current = controller
    const watcher = watchBatchProgress(initialJob.job_id, controller.signal)
    const isCurrent = () => !controller.signal.aborted && mountedRef.current && activeStoreIdRef.current === targetStoreId
    const busySet = new Set(trackedIds)
    const extraSkipped = options?.extraSkipped ?? 0
    for (const id of busySet) inFlightActionsRef.current.add(id)
    setActiveBatchJob(initialJob)
    activeBatchJobRef.current = initialJob
    const initStats = batchJobSlotStats(initialJob)
    setBatchProgress({ submitted: initStats.slotsCompleted, total: initStats.slotsTotal })
    syncBatchBusy(initialJob, busySet)

    let firstPoll = true
    try {
      for (;;) {
        if (!firstPoll || options?.waitForUpdate) await watcher.wait()
        if (!isCurrent()) return
        const job = firstPoll && !isBatchJobActive(initialJob)
          ? initialJob
          : await main34Api.getBatchJob(targetStoreId, initialJob.job_id)
        firstPoll = false
        if (!isCurrent()) return
        for (const row of job.items) busySet.add(row.id)
        setItems(prev => applyJobItems(prev, job))
        setActiveBatchJob(job)
        activeBatchJobRef.current = job
        const stats = batchJobSlotStats(job)
        setBatchProgress({ submitted: stats.slotsCompleted, total: stats.slotsTotal })
        syncBatchBusy(job, busySet)
        if (isBatchJobActive(job)) continue
        setInterruptedBatch(canResumeBatch(job) ? job : null)
        const finalSummary = extraSkipped > 0
          ? { ...job, skipped: job.skipped + extraSkipped }
          : job
        setBannerNotice(batchJobOutcome(finalSummary, t))
        clearBatchBusy(busySet)
        setActiveBatchJob(null)
        activeBatchJobRef.current = null
        setBatchProgress(null)
        setLoading(false)
        await loadData()
        return
      }
    } catch (err) {
      // A rejected poll (backend restart, batch evicted from memory, network
      // blip) used to die silently: rows stayed stuck on 生成中 with no
      // explanation. Say so, and let the operator retry the item.
      if (isCurrent()) {
        setBannerNotice({
          type: 'error',
          text: t('mainImageWorkbench.batchNotice.pollFailed', {
            detail: err instanceof Error ? err.message : String(err),
            defaultValue: `批次进度中断：${err instanceof Error ? err.message : String(err)}。已完成的部分保留，可重新提交这些商品。`,
          }),
        })
      }
    } finally {
      watcher.stop()
      if (isCurrent()) {
        clearBatchBusy(busySet)
        setActiveBatchJob(null)
        activeBatchJobRef.current = null
        setBatchProgress(null)
        setLoading(false)
      }
    }
  }, [clearBatchBusy, loadData, syncBatchBusy, t])

  useEffect(() => {
    if (!lastBatchSupported || resumedStoreIdRef.current === store.id) return
    resumedStoreIdRef.current = store.id
    const targetStoreId = store.id
    void main34Api.getLatestBatchJob(targetStoreId)
      .then(latest => {
        if (
          !mountedRef.current ||
          activeStoreIdRef.current !== targetStoreId ||
          !latest ||
          activeBatchJobRef.current !== null
        ) {
          return
        }
        if (isBatchJobActive(latest)) {
          void runBatchPolling(targetStoreId, latest, activeBatchItemIds(latest), { waitForUpdate: !isBatchSseConnected() })
        } else if (canResumeBatch(latest)) {
          setInterruptedBatch(latest)
        }
      })
      .catch(() => null)
  }, [lastBatchSupported, store.id, runBatchPolling])

  const handleCancelBatch = async () => {
    const currentJob = activeBatchJobRef.current
    if (!currentJob || cancellingBatch) return
    const targetStoreId = store.id
    setCancellingBatch(true)
    try {
      const cancelled = await main34Api.cancelBatchJob(targetStoreId, currentJob.job_id)
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      batchWatchRef.current?.abort()
      clearBatchBusy([
        ...currentJob.items.map(row => row.id),
        ...cancelled.items.map(row => row.id),
      ])
      setActiveBatchJob(null)
      activeBatchJobRef.current = null
      setBatchProgress(null)
      setLoading(false)
      setBannerNotice(batchJobOutcome(cancelled, t))
      await loadData()
    } catch (err: unknown) {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
      }
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setCancellingBatch(false)
      }
    }
  }

  const handleResumeBatch = async () => {
    if (!interruptedBatch || loading || activeBatchJobRef.current) return
    const targetStoreId = store.id
    setLoading(true)
    try {
      const job = await main34Api.resumeBatchJob(targetStoreId, interruptedBatch.job_id)
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      setInterruptedBatch(null)
      await runBatchPolling(targetStoreId, job, activeBatchItemIds(job))
    } catch (err) {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
      }
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) setLoading(false)
    }
  }

  const handleBatchGenerate = async () => {
    if (selectedIds.size === 0 || batchProgress !== null || activeBatchJobRef.current !== null) return
    const targetStoreId = store.id
    const loadedById = new Map(items.map(i => [i.id, i]))
    const selectedIdList = Array.from(selectedIds)

    if (lastBatchSupported) {
      const idsToSubmit: string[] = []
      let skippedLoadedCount = 0
      for (const id of selectedIdList) {
        const loaded = loadedById.get(id)
        if (!loaded || isBatchEligibleStatus(loaded.status)) {
          idsToSubmit.push(id)
        } else {
          skippedLoadedCount++
        }
      }
      if (idsToSubmit.length === 0) {
        if (skippedLoadedCount > 0) {
          setBannerNotice({
            type: 'info',
            text: t('mainImageWorkbench.batchNotice.allSkipped', {
              count: skippedLoadedCount,
              defaultValue: `所选 ${skippedLoadedCount} 件商品当前状态均不支持生成操作`,
            }),
          })
        }
        setSelectedIds(new Set())
        return
      }
      const busyPatch: Record<string, boolean> = {}
      for (const id of idsToSubmit) {
        busyPatch[id] = true
        inFlightActionsRef.current.add(id)
      }
      try {
        setLoading(true)
        setBannerNotice(null)
        setActionLoading(prev => ({ ...prev, ...busyPatch }))
        const job = await main34Api.createBatchJob(targetStoreId, {
          item_ids: idsToSubmit,
          ...(buildMain34MethodBody(methodOptions) || {}),
          review_model: reviewModel || undefined,
        })
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        setSelectedIds(new Set())
        setInterruptedBatch(null)
        await runBatchPolling(targetStoreId, job, idsToSubmit, {
          extraSkipped: skippedLoadedCount,
        })
      } catch (err: unknown) {
        console.error('Failed to batch generate:', err)
        if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
          setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
        }
      } finally {
        clearBatchBusy(idsToSubmit)
        if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
          setBatchProgress(null)
          setLoading(false)
        }
      }
      return
    }

    const selectedItems = items.filter(i => selectedIds.has(i.id))
    const eligibleItems = selectedItems.filter(i => isBatchEligibleStatus(i.status))
    const skippedCount = selectedItems.length - eligibleItems.length

    if (eligibleItems.length === 0) {
      if (skippedCount > 0) {
        setBannerNotice({
          type: 'info',
          text: t('mainImageWorkbench.batchNotice.allSkipped', {
            count: skippedCount,
            defaultValue: `所选 ${skippedCount} 件商品当前状态均不支持生成操作`,
          }),
        })
      }
      setSelectedIds(new Set())
      return
    }

    const totalSlots = eligibleItems.reduce((sum, item) => sum + countItemTargetSlots(item), 0)
    const batchBusyPatch: Record<string, boolean> = {}
    for (const item of eligibleItems) {
      batchBusyPatch[item.id] = true
      inFlightActionsRef.current.add(item.id)
    }

    try {
      setLoading(true)
      setBannerNotice(null)
      setBatchProgress({ submitted: 0, total: totalSlots })
      setActionLoading(prev => ({ ...prev, ...batchBusyPatch }))

      const errors: string[] = []
      const loopNotices: Main34BannerNotice[] = []
      let submittedItems = 0

      // Legacy servers have no durable batch API; cap their client-side queue.
      const queue = [...eligibleItems]
      const processNext = async (): Promise<void> => {
        for (let item = queue.shift(); item; item = queue.shift()) {
          const expectedSlots = countItemTargetSlots(item)
          try {
            const outcome = await runMain34GenerateAndReview(
              targetStoreId,
              item,
              {
                isActive: () => mountedRef.current && activeStoreIdRef.current === targetStoreId,
                onItemUpdate: patchItemInList,
                onDispatched: (slotCount = expectedSlots) => {
                  submittedItems++
                  setBatchProgress(prev => {
                    if (!prev) return null
                    const nextSubmitted = prev.submitted + slotCount
                    const nextTotal = Math.max(prev.total + (slotCount - expectedSlots), nextSubmitted)
                    return { submitted: nextSubmitted, total: nextTotal }
                  })
                },
                onReviewLoopChange: updateReviewLoop,
              },
              { ...methodOptions, ...reviewOptions },
            )
            if (outcome?.notice) {
              if (outcome.notice.type === 'error') errors.push(`${item.item_id}: ${outcome.notice.text}`)
              else loopNotices.push(outcome.notice)
            }
          } catch (e: unknown) {
            errors.push(`${item.item_id}: ${e instanceof Error ? e.message : String(e)}`)
          } finally {
            inFlightActionsRef.current.delete(item.id)
            if (mountedRef.current) setActionLoading(prev => ({ ...prev, [item.id]: false }))
          }
          if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        }
      }
      await Promise.all(
        Array.from(
          { length: Math.min(BATCH_CONCURRENCY, eligibleItems.length) },
          () => processNext(),
        ),
      )

      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      const partialText = skippedCount > 0
        ? t('mainImageWorkbench.batchNotice.partial', {
            submitted: submittedItems,
            skipped: skippedCount,
            defaultValue: `已提交 ${submittedItems} 件，跳过 ${skippedCount} 件（状态不允许）`,
          })
        : ''
      if (errors.length > 0) {
        setBannerNotice({
          type: 'error',
          text: errors.slice(0, 3).join('; ') + (partialText ? ` · ${partialText}` : ''),
        })
      } else if (submittedItems > 0 && skippedCount > 0) {
        setBannerNotice({ type: 'info', text: partialText })
      } else if (loopNotices.length === 1 && submittedItems === 1) {
        setBannerNotice(loopNotices[0])
      } else if (submittedItems > 0) {
        setBannerNotice({
          type: 'success',
          text: t('mainImageWorkbench.batchNotice.success', {
            submitted: submittedItems,
            defaultValue: `已成功提交 ${submittedItems} 件商品处理`,
          }),
        })
      }

      setSelectedIds(new Set())
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to batch generate:', err)
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
      }
    } finally {
      clearBatchBusy(eligibleItems.map(item => item.id))
      if (mountedRef.current) {
        setBatchProgress(null)
        setLoading(false)
      }
    }
  }

  const handleBatchClearCandidates = async () => {
    if (selectedIds.size === 0 || isBatchRunning) return
    if (!window.confirm(t(
      'mainImageWorkbench.actions.batchClearCandidatesConfirm',
      {
        count: selectedIds.size,
        defaultValue: `确定清空已选 ${selectedIds.size} 件商品的全部候选图吗？清空后可重新生成。`,
      },
    ))) return
    const targetStoreId = store.id
    const idList = Array.from(selectedIds)
    const errors: string[] = []
    setLoading(true)
    setBannerNotice(null)
    try {
      for (const id of idList) {
        const item = items.find(i => i.id === id)
        if (!item) continue
        try {
          const updated = await main34Api.clearItemCandidates(targetStoreId, item.item_id)
          patchItemInList(updated)
        } catch (err) {
          errors.push(`${item.item_id}: ${err instanceof Error ? err.message : String(err)}`)
        }
      }
      if (errors.length > 0) {
        setBannerNotice({ type: 'error', text: errors.slice(0, 3).join('; ') })
      } else {
        setBannerNotice({
          type: 'success',
          text: t('mainImageWorkbench.actions.batchClearCandidatesDone', {
            count: idList.length,
            defaultValue: `已清空 ${idList.length} 件商品的候选图，可重新生成`,
          }),
        })
      }
      setSelectedIds(new Set())
      await loadData()
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setLoading(false)
      }
    }
  }

  const handleWriteback = (item: Main34Item) => {
    // Send every approved candidate via candidate_ids when multiple slots are
    // approved, and omit candidate_id because the backend gives candidate_id
    // priority over candidate_ids and would silently downgrade to 1 slot.
    // Only send candidate_id when 0 (fallback to primary) or 1 slot is approved.
    const occupiedSquare = new Set(resolveItemSlots(item).flatMap(slot =>
      slot.sourceUrl && slot.squareCandidate ? [slot.squareCandidate.candidate_id] : [],
    ))
    const available = (item.candidates ?? []).filter(c => !occupiedSquare.has(c.candidate_id))
    const ids = available
      .filter(c => c.human_review?.decision === 'approve')
      .map(c => c.candidate_id || c.id)
      .filter((id): id is string => Boolean(id))
    const primary = [item.latest_candidate, item.current_candidate, ...available]
      .find(c => c && !occupiedSquare.has(c.candidate_id))
    const body =
      ids.length > 1
        ? { candidate_ids: ids }
        : { candidate_id: ids[0] || primary?.candidate_id || primary?.id }
    return withRowAction(item.id, 'write back to Qianniu', async targetStoreId => {
      const res = await main34Api.writeback(targetStoreId, item.item_id, body)
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'error',
          text:
            res.gate?.detail ||
            t(
              'mainImageWorkbench.honest.writebackHumanRequired',
              '千牛要求人工验证，本次未写入，请处理后再点一次',
            ),
        })
      }
      await loadData()
    })
  }

  const handleReadback = (item: Main34Item) => {
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    return withRowAction(item.id, 'readback from Qianniu', async targetStoreId => {
      const res = await main34Api.readback(targetStoreId, item.item_id, {
        candidate_id: candidate?.candidate_id || candidate?.id,
      })
      if (res) {
        if (res.gate_resolution === 'human_required' || res.readback_status === 'not_run') {
          setBannerNotice({
            type: 'info',
            text: res.gate?.detail || res.writeback?.error || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要人工确认或千牛接口未接入，请手动核对或下载图片处理。'),
          })
        } else if (res.readback_status === 'mismatch') {
          setBannerNotice({
            type: 'error',
            text: res.writeback?.error || t('mainImageWorkbench.honest.readbackFailedDesc', '千牛页面读取到的图片与上传候选图不一致或未生效，已保留现场证据，禁止自动重复上传以防损坏商品数据。'),
          })
        } else if (res.readback_status === 'matched') {
          setBannerNotice({
            type: 'success',
            text: t('mainImageWorkbench.status.done', '已完成'),
          })
        }
      }
      await loadData()
    })
  }

  const handleUnlockReadback = (item: Main34Item) => {
    if (!window.confirm(t(
      'mainImageWorkbench.actions.unlockReadbackConfirm',
      '请先在千牛核对该商品实际保存的主图。解锁后必须重新人工审核，才可以再次补图。确认已核对？',
    ))) return
    return withRowAction(item.id, 'unlock readback', async targetStoreId => {
      await main34Api.unlockReadback(targetStoreId, item.item_id)
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        await loadData()
      }
    }, true)
  }

  const openReviewPanel = (item: Main34Item, slotIndex?: number) => {
    setReviewState({ item, slotIndex })
    setHumanChecks({ check1: false, check2: false, check3: false })
    setRejectNote('')
  }

  const submitHumanDecision = async (decision: 'approve' | 'reject', candidateIds: string[]) => {
    if (!reviewState || candidateIds.length === 0) return
    const targetItem = reviewState.item
    try {
      setSubmittingReview(true)
      setBannerNotice(null)
      const updated = await main34Api.submitHumanReview(store.id, targetItem.item_id, {
        decision,
        note: rejectNote || undefined,
        candidate_id: candidateIds.length === 1 ? candidateIds[0] : undefined,
        candidate_ids: candidateIds,
        checklist: humanChecks,
      })
      if (updated) {
        patchItemInList(updated)
      }
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to submit human review:', err)
      setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
    } finally {
      setSubmittingReview(false)
    }
  }

  const toggleSelectAll = () => {
    if (items.length === 0) return
    const allCurrentSelected = items.every(item => selectedIds.has(item.id))
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (allCurrentSelected) {
        for (const item of items) next.delete(item.id)
      } else {
        for (const item of items) next.add(item.id)
      }
      return next
    })
  }

  const toggleSelectItem = (id: string) =>
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  // Changing what is visible invalidates a cross-page selection: the seller
  // can no longer see (or verify) every row they picked, so the selection is
  // cleared instead of silently carrying rows they may have forgotten.
  const handleStatusFilterChange = (next: string) => {
    setStatusFilter(next)
    setPage(1)
    setSelectedIds(new Set())
  }

  const handleShelfFilterChange = (next: string) => {
    setShelfStatusFilter(next)
    setPage(1)
    setSelectedIds(new Set())
  }

  const handleCommitSearch = (q: string) => {
    setDebouncedQuery(q)
    setPage(1)
    setSelectedIds(new Set())
  }

  const handlePageSizeChange = (nextSize: number) => {
    setPageSize(nextSize)
    setPage(1)
    setSelectedIds(new Set())
  }

  const lastScannedText = useMemo(() => {
    if (lastScannedAt) return formatDate(lastScannedAt)
    return t('mainImageWorkbench.lastScannedNever', '未盘点')
  }, [lastScannedAt, t])

  const isBatchRunning = batchProgress !== null || activeBatchJob !== null
  const batchSubmittingText = activeBatchJob
    ? (() => {
        const stats = batchJobSlotStats(activeBatchJob)
        return t('mainImageWorkbench.actions.batchSlotsSubmitting', {
          completed: stats.slotsCompleted,
          total: stats.slotsTotal,
          defaultValue: `已处理 ${stats.slotsCompleted}/${stats.slotsTotal} 格`,
        })
      })()
    : batchProgress
      ? t('mainImageWorkbench.actions.batchSubmitting', {
          submitted: batchProgress.submitted,
          total: batchProgress.total,
          defaultValue: `已提交 ${batchProgress.submitted} / 共 ${batchProgress.total} 格`,
        })
      : ''

  const solveCaptchaNow = async () => {
    // Token identity, not a boolean: a stale loop from an earlier click
    // (or the previous store) must not be revived by a new run resetting
    // a shared flag.
    const token = ++captchaRunTokenRef.current
    const cancelled = () => !mountedRef.current || captchaRunTokenRef.current !== token

    setCaptchaBusy(true)
    try {
      const opened = await main34Api.openChallenge(store.id)
      if (cancelled()) return
      if (!opened?.opened) {
        setBannerNotice({
          type: 'info',
          text: opened?.reason || t('mainImageWorkbench.captchaNone', '当前页面没有验证挑战'),
        })
        return
      }

      setBannerNotice({
        type: 'info',
        text: t(
          'mainImageWorkbench.captchaManualHint',
          '已打开验证页，请在浏览器里拖动滑块，我会自动检测结果',
        ),
      })

      for (let attempt = 0; attempt < CAPTCHA_POLL_MAX_ATTEMPTS; attempt++) {
        await sleep(CAPTCHA_POLL_INTERVAL_MS)
        if (cancelled()) return

        const status = await main34Api.challengeStatus(store.id)
        if (cancelled()) return

        if (status?.cleared) {
          setBannerNotice({
            type: 'success',
            text: t('mainImageWorkbench.captchaCleared', '验证已通过，可以重试上传'),
          })
          return
        }
      }

      if (cancelled()) return
      setBannerNotice({
        type: 'info',
        text: t('mainImageWorkbench.captchaTimeout', '还没检测到通过，可以再点一次'),
      })
    } catch (e) {
      if (cancelled()) return
      setBannerNotice({ type: 'error', text: (e as Error)?.message || '过验证失败' })
    } finally {
      if (!cancelled()) setCaptchaBusy(false)
    }
  }

  return (    <div className={`flex flex-col h-full min-h-0 bg-gray-50 overflow-y-auto ${className}`}>
      <WorkbenchToolbar
        storeName={store.name}
        lastScannedText={lastScannedText}
        scanning={scanning}
        loading={loading}
        counts={counts}
        statusFilter={statusFilter}
        setStatusFilter={handleStatusFilterChange}
        shelfStatusFilter={shelfStatusFilter}
        setShelfStatusFilter={handleShelfFilterChange}
        shelfCounts={shelfCounts}
        searchQuery={searchQuery}
        setSearchQuery={setSearchQuery}
        onCommitSearch={handleCommitSearch}
        selectedCount={selectedIds.size}
        onClearSelection={() => setSelectedIds(new Set())}
        isBatchRunning={isBatchRunning}
        batchProgress={batchProgress}
        activeBatchJob={activeBatchJob}
        cancellingBatch={cancellingBatch}
        onCancelBatch={handleCancelBatch}
        batchSubmittingText={batchSubmittingText}
        generationMethod={generationMethod}
        setGenerationMethod={setGenerationMethod}
        aiMode={aiMode}
        setAiMode={setAiMode}
        promptStyle={promptStyle}
        setPromptStyle={setPromptStyle}
        aiModel={aiModel}
        setAiModel={setAiModel}
        generationModelIds={aiModels?.generation_models}
        defaultGenerationModel={aiModels?.default_generation_model}
        reviewModel={reviewModel}
        setReviewModel={setReviewModel}
        bannerNotice={bannerNotice}
        onDismissBanner={() => setBannerNotice(null)}
        reviewLoops={Object.values(reviewLoops)}
        activeScanJob={activeScanJob}
        cancellingScan={cancellingScan}
        onCancelScan={handleCancelScan}
        openingBrowser={openingBrowser}
        onOpenBrowser={handleOpenBrowser}
        captchaBusy={captchaBusy}
        onSolveCaptcha={solveCaptchaNow}
        onScan={handleScan}
        onBatchGenerate={handleBatchGenerate}
        onBatchClearCandidates={handleBatchClearCandidates}
      />

      {resumableScanJob && !activeScanJob && (
        <div
          data-testid="scan-resume-banner"
          className="mx-3 mt-3 px-3 py-2 rounded-lg border border-amber-200 bg-amber-50 text-xs text-amber-900 flex items-center gap-3 flex-wrap shrink-0"
        >
          <span>{scanJobResumeSummary(resumableScanJob, t)}</span>
          <div className="ml-auto flex items-center gap-2 shrink-0">
            {(resumableScanJob.status === 'login_required' || resumableScanJob.error_code === 'SCANNER_UNAVAILABLE') && (
              <button
                type="button"
                data-testid="resume-open-browser-btn"
                onClick={handleOpenBrowser}
                disabled={openingBrowser}
                className="rounded border border-indigo-300 bg-white px-2.5 py-1 font-medium text-indigo-700 hover:bg-indigo-50 disabled:opacity-50"
              >
                {openingBrowser
                  ? t('taobaoQuick.launchingBrowser', '正在启动浏览器…')
                  : t('taobaoQuick.openBrowserLogin', '打开浏览器登录')}
              </button>
            )}
            <button
              type="button"
              data-testid="resume-scan-job-btn"
              onClick={handleResumeScan}
              disabled={scanning}
              className="rounded border border-amber-400 bg-white px-2.5 py-1 font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50"
            >
              {t('mainImageWorkbench.scanJob.resume', '继续盘点')}
            </button>
          </div>
        </div>
      )}

      {interruptedBatch && (
        <div className="mx-3 mt-3 px-3 py-2 rounded border border-amber-200 bg-amber-50 text-sm text-amber-900 flex items-center gap-3">
          <span>{t('mainImageWorkbench.batchNotice.interrupted', '后台批次被服务端中断')}</span>
          <button type="button" onClick={handleResumeBatch} disabled={loading || isBatchRunning} className="rounded border border-amber-300 px-2 py-1 disabled:opacity-50">
            {t('mainImageWorkbench.batchResume', '继续未完成')}
          </button>
        </div>
      )}
      {!lastBatchSupported && !loading && items.length > 0 && (
        <p className="mx-3 mt-2 text-xs text-amber-800">
          {t('mainImageWorkbench.batchLegacy', '当前服务使用兼容批量生成（五路并发），进度不会保存。')}
        </p>
      )}

      <div
        data-testid="qianniu-publish-reminder"
        className="mx-3 mt-3 px-3 py-2 rounded-lg bg-blue-50/80 border border-blue-200 text-blue-900 text-xs flex items-center gap-2 shrink-0"
      >
        <span aria-hidden="true" className="text-blue-600 shrink-0">ℹ</span>
        <span>{t('mainImageWorkbench.publishReminder', '请注意：更改主图后，您必须点击“发布”按钮才可生效')}</span>
      </div>

      <QianniuMaterialEntries key={store.id} storeId={store.id} />

      <ManualFallbackBanner
        storeId={store.id}
        items={items}
        writebackPlans={writebackPlans}
      />

      <WorkbenchTable
        storeId={store.id}
        items={items}
        loading={loading}
        selectedIds={selectedIds}
        writebackPlans={writebackPlans}
        actionLoading={actionLoading}
        activeBatchJob={activeBatchJob}
        pagination={{
          total: totalItems,
          page,
          pageSize,
          loading,
          onPageChange: setPage,
          onPageSizeChange: handlePageSizeChange,
        }}
        onToggleSelectAll={toggleSelectAll}
        onToggleSelectItem={toggleSelectItem}
        onGenerateOrRetry={handleGenerateOrRetry}
        onRetrySlot={handleRetrySlot}
        onResetItem={handleResetItem}
        onOpenTask={onOpenTask}
        onViewReason={setReasonItem}
        onOpenReview={openReviewPanel}
        onItemUpdated={handleRowItemUpdated}
        onOpenLightbox={(targetItem, slotIdx) => setLightboxState({ item: targetItem, slotIndex: slotIdx })}
        onWriteback={handleWriteback}
        onReadback={handleReadback}
        onUnlockReadback={handleUnlockReadback}
        onViewEvidence={setEvidenceItem}
      />

      {reviewState && (
        <HumanReviewModal
          key={`${reviewState.item.id}-${reviewState.slotIndex ?? 'auto'}`}
          reviewItem={reviewState.item}
          initialSlotIndex={reviewState.slotIndex}
          onClose={() => setReviewState(null)}
          onSubmit={submitHumanDecision}
          onWriteback={handleWriteback}
          onRetrySlot={handleRetrySlot}
          onOpenLightbox={(targetItem, slotIdx) => setLightboxState({ item: targetItem, slotIndex: slotIdx })}
          humanChecks={humanChecks}
          setHumanChecks={setHumanChecks}
          rejectNote={rejectNote}
          setRejectNote={setRejectNote}
          submittingReview={submittingReview}
        />
      )}

      {lightboxState && (
        <ImageLightboxModal
          key={`${lightboxState.item.id}-${lightboxState.slotIndex}`}
          item={lightboxState.item}
          initialSlotIndex={lightboxState.slotIndex}
          onClose={() => setLightboxState(null)}
          onOpenReview={reviewState ? undefined : (targetItem, slotIdx) => openReviewPanel(targetItem, slotIdx)}
        />
      )}

      {reasonItem && (
        <ReasonModal
          reasonItem={reasonItem}
          onClose={() => setReasonItem(null)}
        />
      )}

      {evidenceItem && (
        <EvidenceModal
          evidenceItem={evidenceItem}
          onClose={() => setEvidenceItem(null)}
          onReadback={handleReadback}
        />
      )}
    </div>
  )
}
