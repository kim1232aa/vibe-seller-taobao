import { main34Api } from '../../api'
import type { Main34Item, Store } from '../../types'
import { resolveItemSlots } from './statusConfig'
import { blockedBatchNotice, hasValidOverride, partitionSelection, reviewableSlots, reviewProgress, writebackPlanBlocker, type BatchAction, type BlockedItem } from './workbenchGuidance'
import type { useWorkbenchScanning } from './useWorkbenchScanning'
import type { TFunction } from 'i18next'
import type { MainWorkbenchState } from './useMainWorkbenchState'

export function workbenchReviewActions(store: Store, state: MainWorkbenchState, loadData: () => Promise<void>,
  patchItemInList: (item: Main34Item) => void,
  withRowAction: (id: string, label: string, fn: (sid: string) => Promise<void>, refresh?: boolean) => Promise<void>,
  openBrowserForChallenge: ReturnType<typeof useWorkbenchScanning>['openBrowserForChallenge'], isBatchRunning: boolean, t: TFunction,
) {
  const {
    items, loading, setLoading, selectedIds, setSelectedIds, setBannerNotice, reviewState,
    setReviewState, mountedRef, activeStoreIdRef, humanChecks, setHumanChecks, rejectNote,
    setRejectNote, setSubmittingReview, actionLoading, selectedItemsRef, writebackPlans,
  } = state

  const itemPlanBlocker = (item: Main34Item) => {
    const entry = writebackPlans[item.item_id]
    return writebackPlanBlocker(entry?.updatedAt === item.updated_at ? entry.plan : undefined, t)
  }

  const checkBatch = (action: BatchAction) => {
    if (loading || isBatchRunning) return null
    if (selectedIds.size === 0) {
      setBannerNotice({ type: 'info', text: t('mainImageWorkbench.guidance.selectFirst') })
      return null
    }
    const batch = partitionSelection(selectedIds, items, action, t, actionLoading, itemPlanBlocker)
    batch.unloaded = batch.unloaded.filter(id => {
      const item = selectedItemsRef.current.get(id)
      if (!item) return true
      batch.blocked.push({ id, item, reason: t('mainImageWorkbench.guidance.offPageReview'), locateOnly: true })
      return false
    })
    if (batch.eligible.length === 0) {
      setBannerNotice(blockedBatchNotice(action, 0, batch.blocked, t, null, batch.unloaded.length))
      return null
    }
    return batch
  }

  const deselect = (ids: Set<string>) => setSelectedIds(prev => new Set([...prev].filter(id => !ids.has(id))))

  const handleBatchClearCandidates = async () => {
    const batch = checkBatch('clear')
    if (!batch) return
    if (!window.confirm(t(
      'mainImageWorkbench.actions.batchClearCandidatesConfirm',
      {
        count: batch.eligible.length,
        defaultValue: `确定清空已选 ${batch.eligible.length} 件商品的全部候选图吗？清空后可重新生成。`,
      },
    ))) return
    const targetStoreId = store.id
    const { eligible, blocked, unloaded } = batch
    const errors: string[] = []
    const succeeded = new Set<string>()
    setLoading(true)
    setBannerNotice(blockedBatchNotice('clear', eligible.length, blocked, t, null, unloaded.length))
    try {
      for (const item of eligible) {
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        try {
          const updated = await main34Api.clearItemCandidates(targetStoreId, item.item_id)
          patchItemInList(updated)
          succeeded.add(item.id)
        } catch (err) {
          errors.push(`${item.item_id}: ${err instanceof Error ? err.message : String(err)}`)
        }
      }
      const result = errors.length > 0 ? { type: 'error' as const, text: errors.join(' · ') } : {
        type: 'success' as const,
        text: t('mainImageWorkbench.actions.batchClearCandidatesDone', { count: succeeded.size }),
      }
      setBannerNotice(blockedBatchNotice('clear', eligible.length, blocked, t, result, unloaded.length))
      deselect(succeeded)
      await loadData()
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setLoading(false)
      }
    }
  }

  // Send every approved candidate via candidate_ids when multiple slots are
  // approved, and omit candidate_id because the backend gives candidate_id
  // priority over candidate_ids and would silently downgrade to 1 slot.
  const writebackTargetBody = (item: Main34Item) => {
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
    return ids.length > 1
      ? { candidate_ids: ids }
      : { candidate_id: ids[0] || primary?.candidate_id || primary?.id }
  }

  const handleWriteback = (item: Main34Item) => {
    const blocker = itemPlanBlocker(item)
    if (blocker) {
      setBannerNotice(blockedBatchNotice('writeback', 0, [{ id: item.id, item, reason: blocker }], t))
      return
    }
    return withRowAction(item.id, 'write back to Qianniu', async targetStoreId => {
      const res = await main34Api.writeback(targetStoreId, item.item_id, writebackTargetBody(item))
      if (res?.item) {
        patchItemInList(res.item)
        if (res.item.status === 'done') {
          setSelectedIds(prev => {
            if (!prev.has(item.id)) return prev
            const next = new Set(prev)
            next.delete(item.id)
            return next
          })
        }
      }
      if (res && res.gate_resolution === 'human_required') {
        const detail =
          res.gate?.detail ||
          t(
            'mainImageWorkbench.honest.writebackHumanRequired',
            '千牛要求人工验证，本次未写入，请处理后再点一次',
          )
        setBannerNotice({
          type: 'error',
          text: detail,
        })
        const gateCode = res.gate?.code ?? res.writeback?.gate_code ?? null
        await openBrowserForChallenge(targetStoreId, gateCode, {
          openedBannerPrefix: res.gate?.detail || undefined,
        })
      }
      await loadData()
    }, true)
  }

  const handleBatchApprove = async () => {
    const batch = checkBatch('approve')
    if (!batch) return
    const targetStoreId = store.id
    const { eligible, blocked, unloaded } = batch
    const incomplete: BlockedItem[] = []
    const errors: string[] = []
    const succeeded = new Set<string>()
    setLoading(true)
    setBannerNotice(blockedBatchNotice('approve', eligible.length, blocked, t, null, unloaded.length))
    try {
      for (const item of eligible) {
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        const reviewable = reviewableSlots(item)
        const unconfirmed = reviewable.filter(({ candidate }) => candidate.human_review?.decision !== 'approve')
        const approvals = unconfirmed.length ? unconfirmed : reviewable.filter(({ candidate }) => !hasValidOverride(candidate))
        if (!approvals.length) {
          incomplete.push({ id: item.id, item, reason: reviewProgress(item, t).message })
          continue
        }
        const approveIds = approvals
          .map(({ candidate }) => candidate.candidate_id || candidate.id)
          .filter((id): id is string => Boolean(id))
        try {
          const updated = await main34Api.submitHumanReview(targetStoreId, item.item_id, {
            decision: 'approve', candidate_ids: approveIds,
            checklist: { check1: true, check2: true, check3: true },
          })
          patchItemInList(updated)
          if (updated.status === 'pending_writeback') succeeded.add(item.id)
          else incomplete.push({ id: item.id, item: updated, reason: reviewProgress(updated, t).message })
        } catch (err) {
          errors.push(`${item.item_id}: ${err instanceof Error ? err.message : String(err)}`)
        }
      }
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      const result = errors.length ? { type: 'error' as const, text: errors.join(' · ') }
        : succeeded.size ? { type: 'success' as const, text: t('mainImageWorkbench.batchApproveDone', { count: succeeded.size }) }
          : null
      setBannerNotice(blockedBatchNotice('approve', eligible.length - incomplete.length, [...blocked, ...incomplete], t, result, unloaded.length))
      deselect(succeeded)
      await loadData()
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) setLoading(false)
    }
  }

  const handleBatchWriteback = async () => {
    const batch = checkBatch('writeback')
    if (!batch) return
    const targetStoreId = store.id
    const { eligible: targets, blocked, unloaded } = batch
    setLoading(true)
    setBannerNotice(blockedBatchNotice('writeback', targets.length, blocked, t, null, unloaded.length))
    const errors: string[] = []
    const succeededIds = new Set<string>()
    let submittedCount = 0
    let pausedChallenge: {
      gateCode?: string | null
      detail?: string | null
      remaining: number
    } | null = null
    try {
      for (let idx = 0; idx < targets.length; idx++) {
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        const item = targets[idx]
        try {
          const res = await main34Api.writeback(targetStoreId, item.item_id, writebackTargetBody(item))
          if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
          if (res && res.gate_resolution === 'human_required') {
            pausedChallenge = {
              gateCode: res.gate?.code ?? res.writeback?.gate_code ?? null,
              detail: res.gate?.detail || null,
              remaining: targets.length - idx,
            }
            break
          }
          submittedCount++
          succeededIds.add(item.id)
        } catch (err) {
          errors.push(`${item.item_id}: ${err instanceof Error ? err.message : String(err)}`)
        }
      }
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      if (pausedChallenge) {
        const pausedText = pausedChallenge.detail
          ? t('mainImageWorkbench.batchWritebackPausedWithDetail', {
              submitted: submittedCount,
              remaining: pausedChallenge.remaining,
              detail: pausedChallenge.detail,
              defaultValue: `已提交 ${submittedCount} 件，因千牛需要人工验证已暂停（剩余 ${pausedChallenge.remaining} 件未写入）：${pausedChallenge.detail}`,
            })
          : t('mainImageWorkbench.batchWritebackPaused', {
              submitted: submittedCount,
              remaining: pausedChallenge.remaining,
              defaultValue: `已提交 ${submittedCount} 件，因千牛需要人工验证已暂停（剩余 ${pausedChallenge.remaining} 件未写入）`,
            })
        setBannerNotice({ type: 'error', text: pausedText })
        await openBrowserForChallenge(targetStoreId, pausedChallenge.gateCode, {
          openedBannerPrefix: pausedText,
        })
        setSelectedIds(prev => {
          const next = new Set(prev)
          for (const id of succeededIds) next.delete(id)
          return next
        })
      } else {
        const result = errors.length ? { type: 'error' as const, text: errors.join(' · ') }
          : submittedCount ? { type: 'success' as const, text: t('mainImageWorkbench.batchWritebackDone', { count: submittedCount }) }
            : null
        setBannerNotice(blockedBatchNotice('writeback', targets.length, blocked, t, result, unloaded.length))
        deselect(succeededIds)
      }
      await loadData()
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setLoading(false)
      }
    }
  }

  const handleReadback = (item: Main34Item) => {
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    const latest = item.latest_writeback
    const candidateId = latest?.after_snapshot?.human_direct === true
      ? latest.candidate_id : candidate?.candidate_id || candidate?.id
    return withRowAction(item.id, 'readback from Qianniu', async targetStoreId => {
      const res = await main34Api.readback(targetStoreId, item.item_id, { candidate_id: candidateId })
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
    setBannerNotice(prev => prev?.type === 'error' ? null : prev)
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

  const submitOverrideAiReject = async (candidateIds: string[]) => {
    if (!reviewState || candidateIds.length === 0) return
    const targetItem = reviewState.item
    try {
      setSubmittingReview(true)
      setBannerNotice(null)
      const updated = await main34Api.overrideAiReject(store.id, targetItem.item_id, {
        decision: 'approve',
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
      console.error('Failed to override AI reject:', err)
      setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
    } finally {
      setSubmittingReview(false)
    }
  }

  return { handleBatchClearCandidates, handleWriteback, handleBatchApprove, handleBatchWriteback, handleReadback, handleUnlockReadback, openReviewPanel, submitHumanDecision, submitOverrideAiReject }
}
