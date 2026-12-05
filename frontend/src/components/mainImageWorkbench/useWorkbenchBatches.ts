import { useCallback, useEffect } from 'react'
import { buildMain34MethodBody, main34Api, runMain34GenerateAndReview, type Main34BannerNotice, type Main34MethodOptions, type Main34ReviewLoopEntry } from '../../api'
import type { BatchJobOut, Main34Item, Store } from '../../types'
import {
  activeBatchItemIds,
  applyJobItems,
  batchJobOutcome,
  batchJobSlotStats,
  canResumeBatch,
  isBatchJobActive,
} from './batchJobHelpers'
import { isBatchSseConnected, watchBatchProgress } from './batchLiveProgress'
import { countItemTargetSlots } from './statusConfig'
import { blockedBatchNotice, partitionSelection, type BlockedItem } from './workbenchGuidance'
import type { TFunction } from 'i18next'
import type { MainWorkbenchState } from './useMainWorkbenchState'

export const BATCH_CONCURRENCY = 5

export function useWorkbenchBatches(store: Store, state: MainWorkbenchState, loadData: () => Promise<void>,
  patchItemInList: (item: Main34Item) => void, updateReviewLoop: (id: string, entry: Main34ReviewLoopEntry | null) => void,
  methodOptions: Main34MethodOptions, effectiveReviewModel: string, t: TFunction,
  generationAllowed: () => boolean,
) {
  const {
    items, setItems, lastBatchSupported, loading, setLoading, selectedIds, setSelectedIds,
    selectedItemsRef, actionLoading,
    setBannerNotice, batchProgress, setBatchProgress, setActiveBatchJob, interruptedBatch,
    setInterruptedBatch, cancellingBatch, setCancellingBatch, setActionLoading,
    inFlightActionsRef, mountedRef, activeStoreIdRef, activeBatchJobRef, batchWatchRef,
    resumedStoreIdRef,
  } = state
  const reviewOptions = effectiveReviewModel ? { reviewModel: effectiveReviewModel } : {}

  const clearBatchBusy = useCallback((ids: Iterable<string>) => {
    const idList = Array.from(ids)
    for (const id of idList) inFlightActionsRef.current.delete(id)
    if (!mountedRef.current) return
    setActionLoading(prev => {
      const next = { ...prev }
      for (const id of idList) next[id] = false
      return next
    })
  }, [inFlightActionsRef, mountedRef, setActionLoading])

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
  }, [inFlightActionsRef, mountedRef, setActionLoading])

  const runBatchPolling = useCallback(async (
    targetStoreId: string,
    initialJob: BatchJobOut,
    trackedIds: Iterable<string>,
    options?: { blocked?: BlockedItem[]; eligible?: number; waitForUpdate?: boolean },
  ) => {
    batchWatchRef.current?.abort()
    const controller = new AbortController()
    batchWatchRef.current = controller
    const watcher = watchBatchProgress(initialJob.job_id, controller.signal)
    const isCurrent = () => !controller.signal.aborted && mountedRef.current && activeStoreIdRef.current === targetStoreId
    const busySet = new Set(trackedIds)
    const blocked = options?.blocked ?? []
    for (const id of busySet) inFlightActionsRef.current.add(id)
    setActiveBatchJob(initialJob)
    activeBatchJobRef.current = initialJob
    const initStats = batchJobSlotStats(initialJob)
    setBatchProgress({ submitted: initStats.slotsCompleted, total: initStats.slotsTotal })
    syncBatchBusy(initialJob, busySet)

    let firstPoll = true
    let lastSlotsCompleted = initStats.slotsCompleted
    let lastCompletedCount = initialJob.completed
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
        if (isBatchJobActive(job)) {
          if (stats.slotsCompleted > lastSlotsCompleted || job.completed > lastCompletedCount) {
            lastSlotsCompleted = stats.slotsCompleted
            lastCompletedCount = job.completed
            void loadData()
          }
          continue
        }
        setInterruptedBatch(canResumeBatch(job) ? job : null)
        const knownBlocked = new Set(blocked.map(row => row.id))
        const skippedRows = job.items.filter(row => row.status === 'skipped' && !knownBlocked.has(row.id))
          .map(row => ({ id: row.item_id, reason: t('mainImageWorkbench.guidance.serverSkipped', {
            id: row.item_id, reason: row.detail || row.item_status || t('mainImageWorkbench.guidance.refreshNext'),
          }) }))
        const unknownCount = Math.max(0, job.skipped - job.items.filter(row => row.status === 'skipped').length)
        setBannerNotice(blockedBatchNotice('generate', Math.max(0, (options?.eligible ?? job.total) - skippedRows.length - unknownCount),
          [...blocked, ...skippedRows], t, batchJobOutcome(job, t), unknownCount))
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
  }, [activeBatchJobRef, activeStoreIdRef, batchWatchRef, clearBatchBusy, inFlightActionsRef, loadData, mountedRef, setActiveBatchJob, setBannerNotice, setBatchProgress, setInterruptedBatch, setItems, setLoading, syncBatchBusy, t])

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
  }, [lastBatchSupported, store.id, runBatchPolling, resumedStoreIdRef, mountedRef, activeStoreIdRef, activeBatchJobRef, setInterruptedBatch])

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
    if (loading || batchProgress !== null || activeBatchJobRef.current !== null) return
    if (selectedIds.size === 0) {
      setBannerNotice({ type: 'info', text: t('mainImageWorkbench.guidance.selectFirst') })
      return
    }
    const targetStoreId = store.id
    const { eligible: eligibleItems, blocked, unloaded } = partitionSelection(
      selectedIds, [...selectedItemsRef.current.values(), ...items], 'generate', t, actionLoading,
    )
    if (!eligibleItems.length) {
      setBannerNotice(blockedBatchNotice('generate', 0, blocked, t, null, unloaded.length))
      return
    }
    if (!generationAllowed()) return
    const eligibleIds = new Set(eligibleItems.map(item => item.id))
    const deselect = () => setSelectedIds(prev => new Set([...prev].filter(id => !eligibleIds.has(id))))
    const preflight = blockedBatchNotice('generate', eligibleIds.size, blocked, t, null, unloaded.length)

    if (lastBatchSupported) {
      const visible = new Set(items.map(item => item.id))
      const idsToSubmit = [...selectedIds].filter(id => eligibleIds.has(id) || !visible.has(id))
      const busyPatch: Record<string, boolean> = {}
      for (const id of idsToSubmit) {
        busyPatch[id] = true
        inFlightActionsRef.current.add(id)
      }
      try {
        setLoading(true)
        setBannerNotice(preflight)
        setActionLoading(prev => ({ ...prev, ...busyPatch }))
        const job = await main34Api.createBatchJob(targetStoreId, {
          item_ids: idsToSubmit,
          ...(buildMain34MethodBody(methodOptions) || {}),
          review_model: effectiveReviewModel || undefined,
        })
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        deselect()
        setInterruptedBatch(null)
        await runBatchPolling(targetStoreId, job, idsToSubmit, {
          eligible: eligibleIds.size, blocked,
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

    const totalSlots = eligibleItems.reduce((sum, item) => sum + countItemTargetSlots(item), 0)
    const batchBusyPatch: Record<string, boolean> = {}
    for (const item of eligibleItems) {
      batchBusyPatch[item.id] = true
      inFlightActionsRef.current.add(item.id)
    }

    try {
      setLoading(true)
      setBannerNotice(preflight)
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
      const result = errors.length ? { type: 'error' as const, text: errors.join(' · ') }
        : loopNotices.length === 1 && submittedItems === 1 ? loopNotices[0]
          : submittedItems ? {
              type: 'success' as const,
              text: blocked.length > 0 && unloaded.length === 0
                ? t('mainImageWorkbench.batchNotice.partial', { submitted: submittedItems, skipped: blocked.length })
                : t('mainImageWorkbench.batchNotice.success', { submitted: submittedItems }),
            } : null
      setBannerNotice(blockedBatchNotice('generate', eligibleItems.length, blocked, t, result, unloaded.length))
      deselect()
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

  return { handleBatchGenerate, handleResumeBatch, handleCancelBatch }
}
