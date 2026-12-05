import { useEffect, useRef, useState } from 'react'
import type { Main34AiModels, Main34BannerNotice, Main34ReviewLoopEntry } from '../../api'
import type { BatchJobOut, Main34Counts, Main34Item, ScanJobOut, Store, WritebackPlanResponse } from '../../types'

const INITIAL_COUNTS: Main34Counts = {
  missing_3_4: 0, generating: 0, ai_rejected: 0,
  pending_human_review: 0, pending_writeback: 0, readback_failed: 0, done: 0,
}
const DEFAULT_PAGE_SIZE = 50

export function useMainWorkbenchState(store: Store, initialItemId = '') {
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
  const [searchQuery, setSearchQuery] = useState(initialItemId)
  const [debouncedQuery, setDebouncedQuery] = useState(initialItemId)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const selectedItemsRef = useRef(new Map<string, Main34Item>())
  useEffect(() => {
    const selected = selectedItemsRef.current
    for (const id of selected.keys()) if (!selectedIds.has(id)) selected.delete(id)
    for (const item of items) if (selectedIds.has(item.id)) selected.set(item.id, item)
  }, [items, selectedIds])
  const [aiModel, setAiModel] = useState<string>('')
  const [reviewModel, setReviewModel] = useState<string>('')
  // Data-driven model catalogue from GET .../ai-models (gateway /v1/models).
  const [aiModels, setAiModels] = useState<Main34AiModels | null>(null)
  const [modelsLoading, setModelsLoading] = useState(false)

  const [bannerNotice, setBannerNotice] = useState<Main34BannerNotice | null>(null)
  const [captchaBusy, setCaptchaBusy] = useState(false)
  const [openingBrowser, setOpeningBrowser] = useState(false)
  const [batchProgress, setBatchProgress] = useState<{ submitted: number; total: number } | null>(null)
  const [activeBatchJob, setActiveBatchJob] = useState<BatchJobOut | null>(null)
  const [interruptedBatch, setInterruptedBatch] = useState<BatchJobOut | null>(null)
  const [cancellingBatch, setCancellingBatch] = useState(false)
  const [reviewLoops, setReviewLoops] = useState<Record<string, Main34ReviewLoopEntry>>({})
  const [writebackPlans, setWritebackPlans] = useState<Record<string, { updatedAt: string; plan: WritebackPlanResponse }>>({})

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
  const [reviewPicked, setReviewPicked] = useState(false)
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      batchWatchRef.current?.abort()
      batchWatchRef.current = null
      scanWatchRef.current?.abort()
      scanWatchRef.current = null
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

  return {
    items, setItems, totalItems, setTotalItems, counts, setCounts, shelfCounts, setShelfCounts,
    lastScannedAt, setLastScannedAt, lastBatchSupported, setLastBatchSupported,
    lastScanJobsSupported, setLastScanJobsSupported, loading, setLoading, scanning, setScanning,
    activeScanJob, setActiveScanJob, resumableScanJob, setResumableScanJob, cancellingScan,
    setCancellingScan, statusFilter, setStatusFilter, shelfStatusFilter, setShelfStatusFilter,
    page, setPage, pageSize, setPageSize, searchQuery, setSearchQuery, debouncedQuery,
    setDebouncedQuery, selectedIds, setSelectedIds, selectedItemsRef, aiModel, setAiModel, reviewModel,
    setReviewModel, aiModels, setAiModels, modelsLoading, setModelsLoading, bannerNotice,
    setBannerNotice, captchaBusy, setCaptchaBusy, openingBrowser, setOpeningBrowser,
    batchProgress, setBatchProgress, activeBatchJob, setActiveBatchJob, interruptedBatch,
    setInterruptedBatch, cancellingBatch, setCancellingBatch, reviewLoops, setReviewLoops,
    writebackPlans, setWritebackPlans, reviewState, setReviewState, lightboxState,
    setLightboxState, evidenceItem, setEvidenceItem, reasonItem, setReasonItem, actionLoading,
    setActionLoading, inFlightActionsRef, mountedRef, activeStoreIdRef, activeBatchJobRef,
    batchWatchRef, resumedStoreIdRef, activeScanJobRef, scanWatchRef, scanResumedStoreIdRef,
    captchaRunTokenRef, humanChecks, setHumanChecks, rejectNote, setRejectNote, submittingReview,
    setSubmittingReview, abortCtrlRef, requestIdRef, reviewPicked, setReviewPicked,
  }
}

export type MainWorkbenchState = ReturnType<typeof useMainWorkbenchState>
