import { useState } from 'react'
import type { TFunction } from 'i18next'
import { main34Api, type Main34BannerNotice } from '../../api'
import type { AuthUser, DirectWritebackActionResponse, DirectWritebackSkippedSlot, Main34Item, Store } from '../../types'
import { resolveItemSlots } from './statusConfig'
import type { MainWorkbenchState } from './useMainWorkbenchState'

const ns = 'mainImageWorkbench.directWriteback'

type ItemResult = Pick<Main34BannerNotice, 'type' | 'text' | 'details'> & {
  completed?: boolean
  pause?: boolean
}

function skipLines(skipped: DirectWritebackSkippedSlot[], t: TFunction) {
  return skipped.map(slot => {
    const label = t(`${ns}.slot`, { aspect: slot.target_aspect, slot: slot.slot_index })
    const reasons = slot.reasons.map(code => t(`mainImageWorkbench.guidance.reason.${code}`, code)).join(t(`${ns}.separator`))
    return {
      id: `skip-${slot.target_aspect}-${slot.slot_index}-${slot.candidate_id ?? ''}`,
      text: t(`${ns}.skipped`, { slot: label, reasons }),
    }
  })
}

function outcomeNotice(result: DirectWritebackActionResponse, t: TFunction): ItemResult {
  const matches = (result.per_slot ?? []).filter(slot => slot.matched)
  const labels = matches.map(slot => t(`${ns}.slot`, {
    aspect: slot.target_aspect ?? '3:4', slot: slot.slot_index,
  }))
  const completed = result.readback_status === 'matched'
  const pause = result.gate_resolution === 'human_required'
  const verified = labels.length
    ? t(`${ns}.written`, { slots: labels.join(t(`${ns}.separator`)) }) : ''
  const status = completed ? verified || t(`${ns}.alreadyVerified`)
    : result.item.status === 'pending_publish' ? t(`${ns}.pendingPublish`) : t(`${ns}.notVerified`)
  return {
    type: completed ? 'success' : pause ? 'error' : 'info',
    completed,
    pause,
    text: [status, !completed && (result.gate?.detail || result.writeback?.error)].filter(Boolean).join(' · '),
    details: [
      ...(!completed && verified ? [{ id: 'verified-slots', text: verified }] : []),
      ...skipLines(result.skipped_slots, t),
    ],
  }
}

function errorNotice(error: unknown, t: TFunction): ItemResult {
  const detail = (error as { detail?: { code?: string; skipped_slots?: DirectWritebackSkippedSlot[] } } | null)?.detail
  const code = detail?.code
  const translated = code === 'no_qualified_candidates' || code === 'readback_unlock_required' || code === 'direct_writeback_conflict'
  return {
    type: 'error',
    text: translated ? t(`${ns}.error.${code}`) : (error instanceof Error ? error.message : String(error)),
    details: skipLines(detail?.skipped_slots ?? [], t),
  }
}

function countCandidates(item: Main34Item) {
  const ids = new Set<string>()
  for (const slot of resolveItemSlots(item)) {
    if (slot.candidate && !slot.qianniuImageUrl) ids.add(slot.candidate.candidate_id)
    if (slot.squareCandidate && !slot.sourceUrl) ids.add(slot.squareCandidate.candidate_id)
  }
  return ids.size
}

function skipBatchPrompt(key: string) {
  try {
    return localStorage.getItem(key) === '1'
  } catch {
    return false
  }
}

export function useDirectWriteback(
  store: Store,
  currentUser: Pick<AuthUser, 'id' | 'role'> | undefined,
  state: MainWorkbenchState,
  loadData: () => Promise<void>,
  patchItem: (item: Main34Item) => void,
  withRowAction: (id: string, label: string, fn: (sid: string) => Promise<void>) => Promise<void>,
  isBatchRunning: boolean,
  t: TFunction,
) {
  const [promptKey, setPromptKey] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const {
    items, loading, setLoading, selectedIds, selectedItemsRef, setSelectedIds, setBannerNotice,
    mountedRef, activeStoreIdRef, inFlightActionsRef,
  } = state
  const visible = Boolean(currentUser && currentUser.role !== 'ai_bot')
  const storageKey = `main34.directWriteback.skipBatchPrompt.${currentUser?.id}`
  const currentRows = new Map(items.map(item => [item.id, item]))
  const selection = [...selectedIds].flatMap(id => {
    const item = currentRows.get(id) ?? selectedItemsRef.current.get(id)
    return item ? [item] : []
  })
  const selectionKey = JSON.stringify(selection.map(item => [item.id, item.updated_at]))
  const showPrompt = visible && selection.length > 0 && promptKey === selectionKey
  const isCurrent = (id: string) => mountedRef.current && activeStoreIdRef.current === id
  const removeSelection = (completed: Set<string>) => {
    if (completed.size) setSelectedIds(prev => new Set([...prev].filter(id => !completed.has(id))))
  }

  const submitItem = async (storeId: string, item: Main34Item): Promise<ItemResult> => {
    try {
      const result = await main34Api.directWriteback(storeId, item.item_id)
      if (isCurrent(storeId)) patchItem(result.item)
      return outcomeNotice(result, t)
    } catch (error) {
      return errorNotice(error, t)
    }
  }

  const directItem = (item: Main34Item) => {
    if (!visible || running || loading) return
    void withRowAction(item.id, 'direct writeback', async storeId => {
      const notice = await submitItem(storeId, item)
      if (!isCurrent(storeId)) return
      if (notice.completed) removeSelection(new Set([item.id]))
      setBannerNotice(notice)
      await loadData()
    })
  }

  const canSubmitBatch = visible && selection.length > 0 && !loading && !isBatchRunning && !running
  const submitBatch = async (remember: boolean) => {
    if (!canSubmitBatch) return
    setPromptKey(null)
    if (remember) {
      try {
        localStorage.setItem(storageKey, '1')
      } catch {
        // Storage may be unavailable; keep the confirmation for future runs.
      }
    }
    const storeId = store.id
    const completed = new Set<string>()
    const details: NonNullable<Main34BannerNotice['details']> = []
    let unsuccessful = false
    let paused = 0
    setRunning(true)
    setLoading(true)
    setBannerNotice(null)
    try {
      for (const [index, item] of selection.entries()) {
        if (!isCurrent(storeId)) return
        const result: ItemResult = inFlightActionsRef.current.has(item.id)
          ? { type: 'error', text: t('mainImageWorkbench.guidance.waitForWork') }
          : await submitItem(storeId, item)
        details.push({ id: item.id, text: `${item.item_id}: ${result.text}` })
        details.push(...(result.details ?? []).map(detail => ({ ...detail, id: `${item.id}-${detail.id}` })))
        if (result.completed) completed.add(item.id)
        else unsuccessful = true
        if (result.pause) {
          paused = selection.length - index - 1
          break
        }
      }
      if (!isCurrent(storeId)) return
      removeSelection(completed)
      setBannerNotice({
        type: unsuccessful ? 'error' : 'success',
        text: t(`${ns}.batchResult`, { completed: completed.size, total: selection.length }),
        summary: paused ? t(`${ns}.batchPaused`, { count: paused }) : undefined,
        details,
      })
      await loadData()
    } finally {
      if (isCurrent(storeId)) {
        setLoading(false)
        setRunning(false)
      }
    }
  }

  return {
    visible,
    directItem: visible && !running ? directItem : undefined,
    batch: visible ? {
      itemCount: selection.length,
      imageCount: showPrompt ? selection.reduce((count, item) => count + countCandidates(item), 0) : 0,
      showPrompt,
      start: () => {
        if (!canSubmitBatch) return
        if (skipBatchPrompt(storageKey)) void submitBatch(false)
        else setPromptKey(selectionKey)
      },
      cancel: () => setPromptKey(null),
      submit: (remember: boolean) => void submitBatch(remember),
    } : undefined,
  }
}
