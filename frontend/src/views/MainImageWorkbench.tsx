import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import {
  main34Api,
  runMain34GenerateAndReview,
  type Main34BannerNotice,
  type Main34ReviewLoopEntry,
} from '../api'
import type {
  AiGenerationMode,
  GenerationMethod,
  Main34Counts,
  Main34Item,
  Store,
  WritebackPlanSlot,
} from '../types'
import { HumanReviewModal } from '../components/mainImageWorkbench/HumanReviewModal'
import { ImageLightboxModal } from '../components/mainImageWorkbench/ImageLightboxModal'
import { ManualFallbackBanner } from '../components/mainImageWorkbench/ManualFallbackBanner'
import { ReasonModal, EvidenceModal } from '../components/mainImageWorkbench/WorkbenchModals'
import { WorkbenchTable } from '../components/mainImageWorkbench/WorkbenchTable'
import { WorkbenchToolbar } from '../components/mainImageWorkbench/WorkbenchToolbar'
import { countItemTargetSlots } from '../components/mainImageWorkbench/statusConfig'
import { applyStatusDeltaToCounts } from '../components/mainImageWorkbench/slotUploadHelpers'

const INITIAL_COUNTS: Main34Counts = {
  missing_3_4: 0, generating: 0, ai_rejected: 0,
  pending_human_review: 0, pending_writeback: 0, readback_failed: 0, done: 0,
}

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
  const [counts, setCounts] = useState<Main34Counts>(INITIAL_COUNTS)
  const [lastScannedAt, setLastScannedAt] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [generationMethod, setGenerationMethod] = useState<GenerationMethod>('extend')
  const [aiMode, setAiMode] = useState<AiGenerationMode>('crop_recomposite')

  const [bannerNotice, setBannerNotice] = useState<Main34BannerNotice | null>(null)
  const [batchProgress, setBatchProgress] = useState<{ submitted: number; total: number } | null>(null)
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

  const [humanChecks, setHumanChecks] = useState({ check1: false, check2: false, check3: false })
  const [rejectNote, setRejectNote] = useState('')
  const [submittingReview, setSubmittingReview] = useState(false)

  const abortCtrlRef = useRef<AbortController | null>(null)
  const requestIdRef = useRef(0)

  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(searchQuery), 300)
    return () => clearTimeout(timer)
  }, [searchQuery])

  useEffect(() => {
    activeStoreIdRef.current = store.id
    abortCtrlRef.current?.abort()
    inFlightActionsRef.current.clear()
    setItems([])
    setLastScannedAt(null)
    setSelectedIds(new Set())
    setStatusFilter('all')
    setSearchQuery('')
    setDebouncedQuery('')
    setBannerNotice(null)
    setBatchProgress(null)
    setReviewLoops({})
    setWritebackPlans({})
    setReviewState(null)
    setLightboxState(null)
    setEvidenceItem(null)
    setReasonItem(null)
    setActionLoading({})
  }, [store.id])

  const loadData = useCallback(async (filter?: string, query?: string) => {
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
      const res = await main34Api.getItems(store.id, {
        status: targetFilter !== 'all' ? targetFilter : undefined,
        q: targetQuery || undefined,
        signal: ctrl.signal,
      })
      if (currentRequestId === requestIdRef.current && !ctrl.signal.aborted && res) {
        if (Array.isArray(res.items)) {
          setItems(res.items)
        }
        if (res.counts) {
          setCounts(res.counts)
        }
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
  }, [store.id, statusFilter, debouncedQuery])

  useEffect(() => {
    loadData(statusFilter, debouncedQuery)
    return () => {
      if (abortCtrlRef.current) {
        abortCtrlRef.current.abort()
      }
    }
  }, [loadData, statusFilter, debouncedQuery])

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

  const handleScan = async () => {
    try {
      setScanning(true)
      setBannerNotice(null)
      const res = await main34Api.scan(store.id)
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'info',
          text: res.detail || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要滑块验证或人工确认，系统已为您准备好合规图片：'),
        })
      }
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to scan store images:', err)
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
    } finally {
      setScanning(false)
    }
  }

  const patchItemInList = useCallback((updated: Main34Item) => {
    setItems(prev => {
      const old = prev.find(row => row.id === updated.id)
      if (old && old.status !== updated.status) {
        setCounts(c => applyStatusDeltaToCounts(c, old.status, updated.status))
      }
      return prev.map(row => (row.id === updated.id ? updated : row))
    })
    setReviewState(prev => (prev && prev.item.id === updated.id ? { ...prev, item: updated } : prev))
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

  const methodOptions = generationMethod === 'ai'
    ? { generationMethod, aiMode }
    : undefined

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
          methodOptions,
        )
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        if (outcome?.notice) setBannerNotice(outcome.notice)
        await loadData()
      },
      true,
    )

  const handleRetrySlot = (item: Main34Item, slotIndex: number) =>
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
          { slotIndices: [slotIndex], ...(methodOptions || {}) },
        )
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        if (outcome?.notice) setBannerNotice(outcome.notice)
        await loadData()
      },
      true,
    )

  const handleBatchGenerate = async () => {
    if (selectedIds.size === 0 || batchProgress !== null) return
    const targetStoreId = store.id
    const selectedItems = items.filter(i => selectedIds.has(i.id))
    const eligibleItems = selectedItems.filter(
      i =>
        i.status === 'missing_3_4' ||
        i.status === 'unscanned' ||
        i.status === 'ai_rejected' ||
        i.status === 'human_rejected' ||
        i.status === 'skipped',
    )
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

      await Promise.all(
        eligibleItems.map(async item => {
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
              methodOptions,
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
        }),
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
      for (const item of eligibleItems) inFlightActionsRef.current.delete(item.id)
      if (mountedRef.current) {
        setBatchProgress(null)
        setLoading(false)
      }
    }
  }

  const handleWriteback = (item: Main34Item) => {
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    return withRowAction(item.id, 'write back to Qianniu', async targetStoreId => {
      const res = await main34Api.writeback(targetStoreId, item.item_id, {
        candidate_id: candidate?.candidate_id || candidate?.id,
      })
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'info',
          text: res.gate?.detail || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要滑块验证或人工确认，系统已为您准备好合规图片：'),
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
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
    } finally {
      setSubmittingReview(false)
    }
  }

  const toggleSelectAll = () =>
    setSelectedIds(selectedIds.size === items.length && items.length > 0 ? new Set() : new Set(items.map(i => i.id)))

  const toggleSelectItem = (id: string) =>
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const lastScannedText = useMemo(() => {
    if (lastScannedAt) return formatDate(lastScannedAt)
    return t('mainImageWorkbench.lastScannedNever', '未盘点')
  }, [lastScannedAt, t])

  const isBatchRunning = batchProgress !== null
  const batchSubmittingText = batchProgress
    ? t('mainImageWorkbench.actions.batchSubmitting', {
        submitted: batchProgress.submitted,
        total: batchProgress.total,
        defaultValue: `已提交 ${batchProgress.submitted} / 共 ${batchProgress.total} 格`,
      })
    : ''

  return (
    <div className={`flex flex-col h-full min-h-0 bg-gray-50 overflow-y-auto ${className}`}>
      <WorkbenchToolbar
        storeName={store.name}
        lastScannedText={lastScannedText}
        scanning={scanning}
        loading={loading}
        counts={counts}
        statusFilter={statusFilter}
        setStatusFilter={setStatusFilter}
        searchQuery={searchQuery}
        setSearchQuery={setSearchQuery}
        onCommitSearch={setDebouncedQuery}
        selectedCount={selectedIds.size}
        isBatchRunning={isBatchRunning}
        batchProgress={batchProgress}
        batchSubmittingText={batchSubmittingText}
        generationMethod={generationMethod}
        setGenerationMethod={setGenerationMethod}
        aiMode={aiMode}
        setAiMode={setAiMode}
        bannerNotice={bannerNotice}
        onDismissBanner={() => setBannerNotice(null)}
        reviewLoops={Object.values(reviewLoops)}
        onScan={handleScan}
        onBatchGenerate={handleBatchGenerate}
      />

      <div
        data-testid="qianniu-publish-reminder"
        className="mx-3 mt-3 px-3 py-2 rounded-lg bg-blue-50/80 border border-blue-200 text-blue-900 text-xs flex items-center gap-2 shrink-0"
      >
        <span aria-hidden="true" className="text-blue-600 shrink-0">ℹ</span>
        <span>{t('mainImageWorkbench.publishReminder', '请注意：更改主图后，您必须点击“发布”按钮才可生效')}</span>
      </div>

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
        onToggleSelectAll={toggleSelectAll}
        onToggleSelectItem={toggleSelectItem}
        onGenerateOrRetry={handleGenerateOrRetry}
        onRetrySlot={handleRetrySlot}
        onOpenTask={onOpenTask}
        onViewReason={setReasonItem}
        onOpenReview={openReviewPanel}
        onItemUpdated={handleRowItemUpdated}
        onOpenLightbox={(targetItem, slotIdx) => setLightboxState({ item: targetItem, slotIndex: slotIdx })}
        onWriteback={handleWriteback}
        onReadback={handleReadback}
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
