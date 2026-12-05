import { useCallback, useMemo, useState } from 'react'
import type {
  CategoryFallbackDecision,
  CategoryFallbackDraft,
  CategoryFallbackValue,
} from '../marketing/CategoryFallbackSettings'
import type { PublishPreviewResponse, Store } from '../../types'

export interface PayloadConfigBundle {
  filter_config: Record<string, unknown>
  fix_config: Record<string, unknown>
  overrides: Record<string, unknown>
}

interface ScopedCategoryReviewEntry {
  value: CategoryFallbackValue | null
  draft?: CategoryFallbackDraft
  decision: CategoryFallbackDecision | null
  decisionRecordVersion: string | null
  previewedSignature: string | null
  previewResponse: PublishPreviewResponse | null
}

function emptyEntry(): ScopedCategoryReviewEntry {
  return {
    value: null,
    decision: null,
    decisionRecordVersion: null,
    previewedSignature: null,
    previewResponse: null,
  }
}

export function categoryReviewScopeKey(recordId: string, storeId: string): string {
  return `${recordId}::${storeId}`
}

export function extractCategoryFallbackDecision(
  goodsState: Record<string, unknown> | null | undefined,
): CategoryFallbackDecision | null {
  if (!goodsState || typeof goodsState !== 'object') return null
  const raw = goodsState.categoryFallback
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const obj = raw as Record<string, unknown>
  if (typeof obj.rule !== 'string') return null
  return {
    applied: Boolean(obj.applied),
    suggested: Boolean(obj.suggested),
    authorized: Boolean(obj.authorized),
    rule: obj.rule,
    original_cat_id: typeof obj.original_cat_id === 'string' ? obj.original_cat_id : '',
    original_cat_name: typeof obj.original_cat_name === 'string' ? obj.original_cat_name : '',
    replacement_cat_id:
      typeof obj.replacement_cat_id === 'string' ? obj.replacement_cat_id : null,
    replacement_cat_name:
      typeof obj.replacement_cat_name === 'string' ? obj.replacement_cat_name : '',
    replacement_cat_name_path:
      typeof obj.replacement_cat_name_path === 'string' ? obj.replacement_cat_name_path : '',
    reason: typeof obj.reason === 'string' ? obj.reason : '',
    guidance: typeof obj.guidance === 'string' ? obj.guidance : '',
    error_code: typeof obj.error_code === 'string' ? obj.error_code : null,
    candidate_count: typeof obj.candidate_count === 'number' ? obj.candidate_count : 0,
    matched_keywords: Array.isArray(obj.matched_keywords)
      ? obj.matched_keywords.filter((item): item is string => typeof item === 'string')
      : [],
    unverified: Array.isArray(obj.unverified)
      ? obj.unverified.filter((item): item is string => typeof item === 'string')
      : [],
  }
}

export function serializeCategoryFallbackConfig(
  value: CategoryFallbackValue | null | undefined,
): CategoryFallbackValue | null {
  if (!value || !value.enabled) return null
  return {
    enabled: true,
    whitelist: value.whitelist || [],
    presets: value.presets || [],
    brand_id: (value.brand_id || '').trim(),
    selected_cat_id: value.selected_cat_id?.trim() || null,
  }
}

export function attachCategoryFallbackToPayload(
  basePayload: PayloadConfigBundle,
  value: CategoryFallbackValue | null | undefined,
): PayloadConfigBundle {
  const normalized = serializeCategoryFallbackConfig(value)
  if (!normalized) return basePayload
  return {
    ...basePayload,
    fix_config: {
      ...basePayload.fix_config,
      categoryFallback: normalized,
    },
  }
}

export function buildCategoryReviewSignature(params: {
  recordId: string
  collectedAt: string
  storeId: string
  targetPlatform: string
  endpointMode: string
  payloadConfig: PayloadConfigBundle
}): string {
  return JSON.stringify([
    params.recordId,
    params.collectedAt,
    params.storeId,
    params.targetPlatform,
    params.endpointMode,
    params.payloadConfig,
  ])
}

export interface UseCategoryFallbackReviewParams {
  recordId: string
  collectedAt: string
  selectedStores: Store[]
  resolveStoreTarget: (store: Store) => { target_platform: string; endpoint_mode: string }
  basePayloadConfig: PayloadConfigBundle
}

export function useCategoryFallbackReview({
  recordId,
  collectedAt,
  selectedStores,
  resolveStoreTarget,
  basePayloadConfig,
}: UseCategoryFallbackReviewParams) {
  const [entriesByScope, setEntriesByScope] = useState<
    Record<string, ScopedCategoryReviewEntry>
  >({})
  const [focusStoreIdByRecord, setFocusStoreIdByRecord] = useState<Record<string, string>>({})

  const recordVersion = JSON.stringify([recordId, collectedAt])
  const focusStoreId = focusStoreIdByRecord[recordId] ?? null
  const setFocusStoreId = useCallback(
    (storeId: string) => {
      setFocusStoreIdByRecord(prev => ({ ...prev, [recordId]: storeId }))
    },
    [recordId],
  )

  const activeReviewStore = useMemo(
    () => selectedStores.find(s => s.id === focusStoreId) || selectedStores[0] || null,
    [selectedStores, focusStoreId],
  )

  const activeScopeKey = activeReviewStore
    ? categoryReviewScopeKey(recordId, activeReviewStore.id)
    : null
  const activeEntry = activeScopeKey ? entriesByScope[activeScopeKey] ?? emptyEntry() : emptyEntry()

  const buildPayloadForStore = useCallback(
    (storeId?: string): PayloadConfigBundle => {
      if (!storeId) return basePayloadConfig
      const entry = entriesByScope[categoryReviewScopeKey(recordId, storeId)]
      return attachCategoryFallbackToPayload(basePayloadConfig, entry?.value)
    },
    [basePayloadConfig, entriesByScope, recordId],
  )

  const signatureForStore = useCallback(
    (store: Store): string => {
      const target = resolveStoreTarget(store)
      return buildCategoryReviewSignature({
        recordId,
        collectedAt,
        storeId: store.id,
        targetPlatform: target.target_platform,
        endpointMode: target.endpoint_mode,
        payloadConfig: buildPayloadForStore(store.id),
      })
    },
    [buildPayloadForStore, collectedAt, recordId, resolveStoreTarget],
  )

  const enabledSelectedStores = useMemo(
    () =>
      selectedStores.filter(
        s => entriesByScope[categoryReviewScopeKey(recordId, s.id)]?.value?.enabled === true,
      ),
    [entriesByScope, recordId, selectedStores],
  )

  const requiresSingleStoreReview =
    enabledSelectedStores.length > 0 && selectedStores.length > 1

  const activeSignature = useMemo(
    () => (activeReviewStore ? signatureForStore(activeReviewStore) : null),
    [activeReviewStore, signatureForStore],
  )

  const activeNeedsPreview = Boolean(
    activeEntry.value?.enabled &&
      activeSignature &&
      activeEntry.previewedSignature !== activeSignature,
  )

  const activeAdoptionPendingPreview = Boolean(
    activeNeedsPreview && activeEntry.value?.selected_cat_id,
  )

  const getSubmitBlockReason = useCallback(
    (storeIds: string[]): string | null => {
      if (storeIds.length === 0) return null
      const targets = selectedStores.filter(s => storeIds.includes(s.id))
      const enabledTargets = targets.filter(
        s => entriesByScope[categoryReviewScopeKey(recordId, s.id)]?.value?.enabled === true,
      )
      if (enabledTargets.length === 0) return null
      if (targets.length > 1) {
        const names = enabledTargets.map(s => s.name).join('、')
        return `已为「${names}」启用目标店铺类目核对；为避免跨店错绑类目，启用后需仅保留 1 家目标店铺单店审核后再提交。`
      }
      const onlyStore = targets[0]
      const entry = entriesByScope[categoryReviewScopeKey(recordId, onlyStore.id)]
      const expectedSig = signatureForStore(onlyStore)
      if (!entry || entry.previewedSignature !== expectedSig) {
        return entry?.value?.selected_cat_id
          ? `「${onlyStore.name}」已采纳或修改确认类目，请重新点击「预检 & 预览五段 Payload」确认后再提交。`
          : `「${onlyStore.name}」已启用目标店铺类目核对，请先点击「预检 & 预览五段 Payload」确认核对结论后再提交。`
      }
      return null
    },
    [entriesByScope, recordId, selectedStores, signatureForStore],
  )

  const submitBlockReason = useMemo(
    () => getSubmitBlockReason(selectedStores.map(s => s.id)),
    [getSubmitBlockReason, selectedStores],
  )

  const updateActiveValue = useCallback(
    (next: CategoryFallbackValue | null) => {
      if (!activeScopeKey) return
      setEntriesByScope(prev => {
        const current = prev[activeScopeKey] ?? emptyEntry()
        return {
          ...prev,
          [activeScopeKey]: {
            ...current,
            value: next,
            decision: next?.enabled ? current.decision : null,
            previewedSignature: next?.enabled ? current.previewedSignature : null,
          },
        }
      })
    },
    [activeScopeKey],
  )

  const updateActiveDraft = useCallback(
    (draft: CategoryFallbackDraft) => {
      if (!activeScopeKey) return
      setEntriesByScope(prev => {
        const current = prev[activeScopeKey] ?? emptyEntry()
        return {
          ...prev,
          [activeScopeKey]: {
            ...current,
            draft,
          },
        }
      })
    },
    [activeScopeKey],
  )

  const recordPreviewSuccess = useCallback(
    (params: {
      scopeKey: string
      recordVersion: string
      signature: string
      response: PublishPreviewResponse
    }) => {
      const decision = extractCategoryFallbackDecision(params.response.goods_state)
      setEntriesByScope(prev => {
        const current = prev[params.scopeKey] ?? emptyEntry()
        return {
          ...prev,
          [params.scopeKey]: {
            ...current,
            decision: current.value?.enabled ? decision : null,
            decisionRecordVersion: params.recordVersion,
            previewedSignature: params.signature,
            previewResponse: params.response,
          },
        }
      })
    },
    [],
  )

  const activeDecision =
    activeEntry.value?.enabled && activeEntry.decisionRecordVersion === recordVersion
      ? activeEntry.decision
      : null

  const activePreviewData =
    activeEntry.decisionRecordVersion === recordVersion
      ? activeEntry.previewResponse
      : null

  return {
    activeReviewStore,
    activeScopeKey,
    activeValue: activeEntry.value,
    activeDraft: activeEntry.draft ?? null,
    activeDecision,
    activePreviewData,
    activeSignature,
    activeNeedsPreview,
    activeAdoptionPendingPreview,
    enabledSelectedStores,
    requiresSingleStoreReview,
    submitBlockReason,
    setFocusStoreId,
    buildPayloadForStore,
    signatureForStore,
    getSubmitBlockReason,
    getSelectedCatIdForStore: (storeId: string) =>
      entriesByScope[categoryReviewScopeKey(recordId, storeId)]?.value?.selected_cat_id || null,
    updateActiveValue,
    updateActiveDraft,
    recordPreviewSuccess,
  }
}
