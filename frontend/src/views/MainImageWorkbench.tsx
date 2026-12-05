import { useEffect, useCallback, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { main34Api, runMain34GenerateAndReview, type Main34MethodOptions, type Main34ReviewLoopEntry } from '../api'
import type { AuthUser, Main34Item, Store } from '../types'
import { batchJobSlotStats } from '../components/mainImageWorkbench/batchJobHelpers'
import { scanJobResumeSummary } from '../components/mainImageWorkbench/scanJobHelpers'
import { HumanReviewModal } from '../components/mainImageWorkbench/HumanReviewModal'
import { ImageLightboxModal } from '../components/mainImageWorkbench/ImageLightboxModal'
import { ManualFallbackBanner } from '../components/mainImageWorkbench/ManualFallbackBanner'
import { QianniuMaterialEntries } from '../components/mainImageWorkbench/QianniuMaterialEntries'
import { ReasonModal, EvidenceModal } from '../components/mainImageWorkbench/WorkbenchModals'
import { WorkbenchTable } from '../components/mainImageWorkbench/WorkbenchTable'
import { WorkbenchToolbar } from '../components/mainImageWorkbench/WorkbenchToolbar'
import { applyStatusDeltaToCounts } from '../components/mainImageWorkbench/slotUploadHelpers'
import { modelAspectFeedback } from '../components/mainImageWorkbench/modelAspectFeedback'
import { checkImageModelAspect } from '../constants/modelImageSizes'
import { useDirectWriteback } from '../components/mainImageWorkbench/useDirectWriteback'
import { useMainWorkbenchState } from '../components/mainImageWorkbench/useMainWorkbenchState'
import { useWorkbenchScanning } from '../components/mainImageWorkbench/useWorkbenchScanning'
import { useWorkbenchBatches } from '../components/mainImageWorkbench/useWorkbenchBatches'
import { workbenchReviewActions } from '../components/mainImageWorkbench/workbenchReviewActions'
import { statusLabel, writebackPlanBlocker } from '../components/mainImageWorkbench/workbenchGuidance'
import { videoStudioApi } from '../videoStudioApi'

export { BATCH_CONCURRENCY } from '../components/mainImageWorkbench/useWorkbenchBatches'

export interface MainImageWorkbenchProps {
  store: Store
  currentUser?: Pick<AuthUser, 'id' | 'role'>
  onOpenTask?: (taskId: string) => void
  onOpenVideoStudio?: (itemId: string, projectId?: string) => void
  initialItemId?: string
  className?: string
}

function formatDate(dateStr?: string | null): string {
  if (!dateStr) return '--'
  const d = new Date(dateStr)
  if (isNaN(d.getTime())) return '--'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}.${pad(d.getMonth() + 1)}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function MainImageWorkbench(props: MainImageWorkbenchProps) {
  return <StoreImageWorkbench key={`${props.store.id}/${props.initialItemId || ''}/${props.currentUser?.id || ''}`} {...props} />
}

function StoreImageWorkbench({
  store,
  currentUser,
  onOpenTask,
  onOpenVideoStudio,
  initialItemId = '',
  className = '',
}: MainImageWorkbenchProps) {
  const { t } = useTranslation()

  const state = useMainWorkbenchState(store, initialItemId)
  const {
    items, setItems, totalItems, setTotalItems, counts, setCounts, shelfCounts, setShelfCounts,
    lastScannedAt, setLastScannedAt, lastBatchSupported, setLastBatchSupported, setLastScanJobsSupported,
    loading, setLoading, scanning, activeScanJob, resumableScanJob, cancellingScan, statusFilter,
    setStatusFilter, shelfStatusFilter, setShelfStatusFilter, page, setPage, pageSize, setPageSize,
    searchQuery, setSearchQuery, debouncedQuery, setDebouncedQuery, selectedIds, setSelectedIds,
    aiModel, setAiModel, reviewModel, setReviewModel, aiModels, setAiModels, modelsLoading,
    setModelsLoading, bannerNotice, setBannerNotice, captchaBusy, openingBrowser, batchProgress,
    activeBatchJob, interruptedBatch, cancellingBatch, reviewLoops, setReviewLoops, writebackPlans,
    setWritebackPlans, reviewState, setReviewState, lightboxState, setLightboxState, evidenceItem,
    setEvidenceItem, reasonItem, setReasonItem, actionLoading, setActionLoading, inFlightActionsRef,
    mountedRef, activeStoreIdRef, humanChecks, setHumanChecks, rejectNote, setRejectNote,
    submittingReview, setSubmittingReview, abortCtrlRef, requestIdRef, reviewPicked, setReviewPicked,
  } = state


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
  }, [abortCtrlRef, requestIdRef, setLoading, statusFilter, debouncedQuery, page, pageSize, shelfStatusFilter, store.id, setTotalItems, setLastBatchSupported, setLastScanJobsSupported, setItems, setCounts, setShelfCounts, setLastScannedAt, setBannerNotice])

  useEffect(() => {
    loadData(statusFilter, debouncedQuery, page, pageSize, shelfStatusFilter)
    return () => {
      if (abortCtrlRef.current) {
        abortCtrlRef.current.abort()
      }
    }
  }, [loadData, statusFilter, debouncedQuery, page, pageSize, shelfStatusFilter, abortCtrlRef])

  const fetchAiModels = useCallback(async (targetStoreId: string, forceRefresh = false) => {
    if (forceRefresh) setModelsLoading(true)
    try {
      const models = await main34Api.getAiModels(targetStoreId, forceRefresh)
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setAiModels(models)
      }
    } catch {
      // Server-side defaults still apply if the model catalogue cannot load.
    } finally {
      if (forceRefresh && mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setModelsLoading(false)
      }
    }
  }, [activeStoreIdRef, mountedRef, setAiModels, setModelsLoading])

  // Re-read on focus too: the lists are edited in Settings, usually in
  // another tab, and a picker offering a removed id would only earn a 400.
  useEffect(() => {
    const targetStoreId = store.id
    void fetchAiModels(targetStoreId, false)
    const onFocus = () => {
      void fetchAiModels(targetStoreId, false)
    }
    window.addEventListener('focus', onFocus)
    return () => {
      window.removeEventListener('focus', onFocus)
    }
  }, [store.id, fetchAiModels])

  // Follow the server's default until the seller picks a reviewer, and
  // drop a pick that was removed from the list in Settings.
  const pickReviewModel = useCallback((value: string) => {
    setReviewPicked(true)
    setReviewModel(value)
  }, [setReviewModel, setReviewPicked])
  const effectiveAiModel =
    aiModel && (!aiModels || aiModels.generation_models.includes(aiModel)) ? aiModel : ''
  const effectiveReviewModel = useMemo(() => {
    const ids = aiModels?.review_models ?? []
    if (ids.length === 0) return ''
    const fallback = aiModels?.default_review_model || ids[0]
    if (reviewPicked && reviewModel && ids.includes(reviewModel)) return reviewModel
    return fallback
  }, [aiModels, reviewModel, reviewPicked])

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
            setWritebackPlans(prev => ({ ...prev, [item.item_id]: { updatedAt: item.updated_at, plan } }))
          }
        } catch {
          // Optional endpoint until M34/M35 merges; local fallback already lists 1_<itemId>_<n>.jpg
        }
      }),
    )

    return () => { cancelled = true }
  }, [activeStoreIdRef, items, mountedRef, setWritebackPlans, store.id])

  const activePlans = Object.fromEntries(items.flatMap(item => {
    const entry = writebackPlans[item.item_id]
    return entry?.updatedAt === item.updated_at ? [[item.item_id, entry.plan] as const] : []
  }))
  const planSlots = Object.fromEntries(Object.entries(activePlans).map(([id, plan]) => [id, plan.slots]))
  const planBlockers = Object.fromEntries(Object.entries(activePlans).map(([id, plan]) => [id, writebackPlanBlocker(plan, t)]))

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
  }, [setCounts, setItems, setReviewState])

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
  }, [setReviewLoops])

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

  const handleOpenVideoStudio = (item: Main34Item) =>
    withRowAction(item.id, 'open product video', async targetStoreId => {
      const project = await videoStudioApi.createProjectFromItem({
        store_id: targetStoreId, item_id: item.item_id, reuse_existing: true,
      })
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        onOpenVideoStudio?.(item.item_id, project.id)
      }
    })

  // Pure AI full-image generation with AI-written briefs is always used;
  // only the chosen generation/review model ids vary.
  const defaultModel = aiModels?.default_generation_model
  // A retry without ai_model can inherit a different model from an old candidate.
  const checkedModel = effectiveAiModel || (checkImageModelAspect(defaultModel, '3:4').state !== 'unknown' ? defaultModel : undefined)
  const methodOptions: Main34MethodOptions = checkedModel ? { aiModel: checkedModel } : {}
  const reviewOptions = effectiveReviewModel ? { reviewModel: effectiveReviewModel } : {}

  const generationAllowed = (aspect = '3:4') => {
    const check = modelAspectFeedback(t, effectiveAiModel || aiModels?.default_generation_model, aspect)
    if (check.blocked) setBannerNotice({ type: 'error', text: check.text })
    return !check.blocked
  }

  const handleGenerateOrRetry = (item: Main34Item) =>
    withRowAction(
      item.id,
      'generate/retry item',
      async targetStoreId => {
        if (!generationAllowed()) return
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
      feedback?: string
    },
  ) =>
    withRowAction(
      item.id,
      `retry slot ${slotIndex}`,
      async targetStoreId => {
        if (!generationAllowed(options?.targetAspect)) return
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
            ...(options?.feedback?.trim() ? { feedback: options.feedback.trim() } : {}),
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
        patchItemInList(updated)
        const message = updated.status === 'pending_human_review' ? 'mainImageWorkbench.actions.resetToHumanReview'
          : updated.status === 'ai_reviewing' ? 'mainImageWorkbench.guidance.resetToReviewing'
            : updated.status === 'ai_rejected' ? 'mainImageWorkbench.guidance.resetToRejected'
              : 'mainImageWorkbench.actions.resetToMissing'
        setBannerNotice({ type: 'success', text: t(message) })
        await loadData()
      },
      true,
    )

  const handleResumeAiReview = (item: Main34Item, candidateId: string) =>
    withRowAction(item.id, 'resume AI review', async targetStoreId => {
      setSubmittingReview(true)
      try {
        const updated = await main34Api.resumeAiReview(targetStoreId, item.item_id, candidateId)
        if (mountedRef.current && activeStoreIdRef.current === targetStoreId) patchItemInList(updated)
        await loadData()
      } catch (err: unknown) {
        const detail = err instanceof Error ? err.message : String(err)
        throw new Error(t('mainImageWorkbench.guidance.resumeFailed', { detail }), { cause: err })
      } finally {
        if (mountedRef.current) setSubmittingReview(false)
      }
    }, true)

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

  const clearFilters = () => {
    setStatusFilter('all')
    setShelfStatusFilter('all')
    setSearchQuery('')
    handleCommitSearch('')
  }

  const locateBlocked = (item: Main34Item) => {
    setStatusFilter('all')
    setShelfStatusFilter('all')
    setSearchQuery(item.item_id)
    handleCommitSearch(item.item_id)
    setBannerNotice(null)
  }

  const filterParts = [
    statusFilter !== 'all' ? statusLabel(statusFilter, t) : '',
    shelfStatusFilter !== 'all' ? t(`mainImageWorkbench.shelfFilters.${shelfStatusFilter}`, shelfStatusFilter) : '',
    debouncedQuery,
  ].filter(Boolean)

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

  const {
    handleOpenBrowser, handleScan, handleResumeScan, handleCancelScan, solveCaptchaNow, openBrowserForChallenge,
  } = useWorkbenchScanning(store, state, loadData, t)
  const { handleBatchGenerate, handleResumeBatch, handleCancelBatch } = useWorkbenchBatches(
    store, state, loadData, patchItemInList, updateReviewLoop, methodOptions, effectiveReviewModel, t, generationAllowed,
  )
  const {
    handleBatchClearCandidates, handleWriteback, handleBatchApprove, handleBatchWriteback,
    handleReadback, handleUnlockReadback, openReviewPanel, submitHumanDecision, submitOverrideAiReject,
  } = workbenchReviewActions(store, state, loadData, patchItemInList, withRowAction, openBrowserForChallenge, isBatchRunning, t)
  const directWriteback = useDirectWriteback(store, currentUser, state, loadData, patchItemInList, withRowAction, isBatchRunning, t)

  return (
    <div className={`flex flex-col h-full min-h-0 bg-gray-50 overflow-y-auto ${className}`}>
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
        aiModel={effectiveAiModel}
        setAiModel={setAiModel}
        generationModelIds={aiModels?.generation_models}
        providerNames={aiModels?.provider_names}
        modelLabels={aiModels?.model_labels}
        defaultGenerationModel={aiModels?.default_generation_model}
        reviewModelIds={aiModels?.review_models}
        modelsLoading={modelsLoading}
        onRefreshModels={() => void fetchAiModels(store.id, true)}
        onManageModels={() => {
          window.open('/settings/ai#workbench-models', '_blank', 'noopener')
        }}
        reviewModel={effectiveReviewModel}
        setReviewModel={pickReviewModel}
        bannerNotice={bannerNotice}
        onDismissBanner={() => setBannerNotice(null)}
        onLocateBlocked={locateBlocked}
        onReviewBlocked={item => openReviewPanel(items.find(row => row.id === item.id) ?? item)}
        reviewLoops={Object.values(reviewLoops)}
        activeScanJob={activeScanJob}
        cancellingScan={cancellingScan}
        onCancelScan={handleCancelScan}
        openingBrowser={openingBrowser}
        onOpenBrowser={handleOpenBrowser}
        captchaBusy={captchaBusy}
        onSolveCaptcha={() => {
          void solveCaptchaNow()
        }}
        onScan={handleScan}
        onBatchGenerate={handleBatchGenerate}
        onBatchClearCandidates={handleBatchClearCandidates}
        onBatchApprove={handleBatchApprove}
        onBatchWriteback={handleBatchWriteback}
        directWritebackBatch={directWriteback.batch}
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
        writebackPlans={planSlots}
        opening={captchaBusy || openingBrowser}
        onOpenStore={code => void openBrowserForChallenge(store.id, code)}
      />

      <WorkbenchTable
        storeId={store.id}
        items={items}
        loading={loading}
        selectedIds={selectedIds}
        writebackPlans={planSlots}
        writebackBlockers={planBlockers}
        actionLoading={actionLoading}
        activeBatchJob={activeBatchJob}
        activeFilters={filterParts.join(' · ')}
        onClearFilters={clearFilters}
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
        onOpenVideoStudio={onOpenVideoStudio ? handleOpenVideoStudio : undefined}
        onViewReason={setReasonItem}
        onOpenReview={openReviewPanel}
        onItemUpdated={handleRowItemUpdated}
        onOpenLightbox={(targetItem, slotIdx) => setLightboxState({ item: targetItem, slotIndex: slotIdx })}
        onWriteback={handleWriteback}
        onDirectWriteback={directWriteback.directItem}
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
          onOverrideAiReject={submitOverrideAiReject}
          onResumeAiReview={handleResumeAiReview}
          reviewError={bannerNotice?.type === 'error' ? bannerNotice.text : undefined}
          writebackBlocker={planBlockers[reviewState.item.item_id]}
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
