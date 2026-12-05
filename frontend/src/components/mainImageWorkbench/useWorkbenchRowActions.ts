import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, main34Api } from '../../api'
import type { Main34Item } from '../../types'
import { slotLibraryApi } from './slotLibraryApi'
import { applyUploadedCandidateToItem } from './slotUploadHelpers'

export function useWorkbenchRowActions(item: Main34Item, storeId: string, actionLoading: boolean, onItemUpdated?: (item: Main34Item) => void) {
  const { t } = useTranslation()
  const [clearError, setClearError] = useState<string | null>(null)
  const [clearing, setClearing] = useState(false)
  const [takingOver, setTakingOver] = useState(false)
  const [takeoverError, setTakeoverError] = useState<string | null>(null)
  const [localOverride, setLocalOverride] = useState<{ baseItem: Main34Item; value: Main34Item } | null>(null)
  const effectiveItem = localOverride?.baseItem === item ? localOverride.value : item
  const isBusy = actionLoading || clearing || takingOver

  // Async slot actions must build on the newest row, not the render that
  // started them, or a later result would erase the earlier one.
  const latestItemRef = useRef(effectiveItem)
  useEffect(() => { latestItemRef.current = effectiveItem }, [effectiveItem])

  const commitItemUpdate = (updated: Main34Item) => {
    latestItemRef.current = updated
    setLocalOverride({ baseItem: item, value: updated })
    onItemUpdated?.(updated)
  }

  const handleUploadSlot = async (
    targetItem: Main34Item,
    slotIndex: number,
    file: File,
    onProgress: (percent: number) => void,
    options?: { targetAspect?: '1:1' | '3:4'; referenceSlots?: number[] },
  ) => {
    const uploaded = await main34Api.uploadSlotImage(
      storeId, targetItem.item_id, slotIndex, file, { ...options, onProgress },
    )
    commitItemUpdate(applyUploadedCandidateToItem(latestItemRef.current, slotIndex, uploaded))
    return uploaded
  }

  const handleUseLibraryImage = async (targetItem: Main34Item, slotIndex: number, imageId: string) => {
    const uploaded = await slotLibraryApi.useImage(targetItem, slotIndex, imageId)
    commitItemUpdate(applyUploadedCandidateToItem(latestItemRef.current, slotIndex, uploaded))
  }

  const handleWithdrawSlot = async (targetItem: Main34Item, slotIndex: number, aspect?: '1:1' | '3:4') => {
    const updated = aspect
      ? await main34Api.withdrawSlotCandidate(storeId, targetItem.item_id, slotIndex, aspect)
      : await main34Api.withdrawSlotCandidate(storeId, targetItem.item_id, slotIndex)
    if (updated) commitItemUpdate(updated)
  }

  const handleHumanTakeover = async () => {
    if (isBusy) return
    setTakingOver(true)
    setTakeoverError(null)
    try {
      const updated: Main34Item = await api.post(
        `/api/stores/${storeId}/main-3-4/items/${effectiveItem.item_id}/human-takeover`,
      )
      commitItemUpdate(updated)
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err)
      setTakeoverError(t(detail === 'Item is being processed'
        ? 'mainImageWorkbench.actions.takeoverBusy'
        : 'mainImageWorkbench.actions.takeoverFailed', { detail }))
    } finally {
      setTakingOver(false)
    }
  }

  const handleClearCandidates = async (canClear: boolean) => {
    if (!canClear || isBusy) return
    if (!window.confirm(t(
      'mainImageWorkbench.actions.clearCandidatesConfirm',
      '确定清空这件商品的全部候选图吗？清空后可重新生成。',
    ))) return
    setClearing(true)
    setClearError(null)
    try {
      const updated = await main34Api.clearItemCandidates(storeId, effectiveItem.item_id)
      if (updated) commitItemUpdate(updated)
    } catch (err) {
      setClearError(t('mainImageWorkbench.guidance.clearFailed', { detail: err instanceof Error ? err.message : String(err) }))
    } finally {
      setClearing(false)
    }
  }

  const handleSlotHumanReview = (decision: 'approve' | 'reject' | 'override') =>
    async (_targetItem: Main34Item, candidateId: string, _slotIndex: number, note?: string) => {
      const payload = {
        decision: decision === 'reject' ? 'reject' as const : 'approve' as const,
        note: note || undefined,
        candidate_id: candidateId,
        candidate_ids: [candidateId],
      }
      const updated = decision === 'override'
        ? await main34Api.overrideAiReject(storeId, latestItemRef.current.item_id, payload)
        : await main34Api.submitHumanReview(storeId, latestItemRef.current.item_id, payload)
      if (updated) commitItemUpdate(updated)
    }

  return { effectiveItem, isBusy, takingOver, clearError, takeoverError, handleUploadSlot, handleUseLibraryImage, handleWithdrawSlot, handleHumanTakeover, handleClearCandidates, handleSlotHumanReview }
}
