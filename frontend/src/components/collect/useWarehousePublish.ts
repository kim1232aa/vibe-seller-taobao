import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { publishApi } from '../../api'
import type {
  Store,
  WarehouseExecuteResponse,
  WarehousePrepareResponse,
} from '../../types'
import { platformBadge } from './collectUiHelpers'

export interface WarehouseEligibility {
  eligible: boolean
  store: Store | null
  reasons: string[]
}

export function computeWarehouseEligibility({
  sourcePlatform,
  selectedStores,
  targetPlatform,
  publishChannel,
  collectStoreId,
}: {
  sourcePlatform: string
  selectedStores: Store[]
  targetPlatform: 'taobao' | 'tmall'
  publishChannel: 'local' | 'duotao' | 'cloud' | 'xwb'
  collectStoreId?: string | null
}): WarehouseEligibility {
  const reasons: string[] = []
  const normSource = String(sourcePlatform || '').trim().toLowerCase()
  if (normSource !== 'taobao') {
    const label = platformBadge(normSource).label
    reasons.push(`当前采集来源为「${label}」，本店入仓仅支持淘宝商品（source=taobao）`)
  }
  if (selectedStores.length === 0) {
    reasons.push('请先在上方只勾选 1 家目标店铺')
  } else if (selectedStores.length > 1) {
    reasons.push(`当前已勾选 ${selectedStores.length} 家店铺，本店入仓仅支持单选 1 家目标店铺`)
  }
  if (targetPlatform !== 'taobao') {
    reasons.push('当前目标平台为「天猫」，本店入仓仅支持淘宝（target=taobao）')
  }
  if (publishChannel !== 'local') {
    const channelName =
      publishChannel === 'duotao' ? '店淘通道2 (duotao)' :
        publishChannel === 'xwb' ? '店淘云线路(厂商代提交) (xwb)' : '厂商云中转 (cloud)'
    reasons.push(`当前发布通道为「${channelName}」，本店入仓仅支持本地千牛通道（local）`)
  }

  const singleStore = selectedStores.length === 1 ? selectedStores[0] : null
  if (!collectStoreId) {
    reasons.push('缺少采集店铺信息，无法确认本店入仓资格')
  } else if (singleStore && singleStore.id !== collectStoreId) {
    reasons.push('本店入仓仅支持采集该商品的店铺本店，请改选采集店铺')
  }
  return {
    eligible: reasons.length === 0 && singleStore !== null,
    store: singleStore,
    reasons,
  }
}

export function normalizeFreightOptions(raw?: string[] | null): string[] {
  if (!Array.isArray(raw)) return []
  const seen = new Set<string>()
  const out: string[] = []
  for (const item of raw) {
    if (typeof item !== 'string') continue
    if (!item.trim()) continue
    if (seen.has(item)) continue
    seen.add(item)
    out.push(item)
  }
  return out
}

interface WarehousePanelState {
  targetKey: string
  prepareData: WarehousePrepareResponse | null
  selectedFreight: string
  prepareBusy: boolean
  prepareError: string | null
  executeBusy: boolean
  executeResult: WarehouseExecuteResponse | null
  executeError: string | null
}

function createEmptyState(targetKey: string): WarehousePanelState {
  return {
    targetKey,
    prepareData: null,
    selectedFreight: '',
    prepareBusy: false,
    prepareError: null,
    executeBusy: false,
    executeResult: null,
    executeError: null,
  }
}

export interface UseWarehousePublishParams {
  recordId: string
  sourcePlatform: string
  selectedStores: Store[]
  targetPlatform: 'taobao' | 'tmall'
  publishChannel: 'local' | 'duotao' | 'cloud' | 'xwb'
  collectStoreId?: string | null
  refreshing?: boolean
  onRecordUpdated: (recordId: string) => void
}

export interface WarehousePublishController {
  eligibility: WarehouseEligibility
  prepareData: WarehousePrepareResponse | null
  freightOptions: string[]
  selectedFreight: string
  prepareBusy: boolean
  prepareError: string | null
  executeBusy: boolean
  executeResult: WarehouseExecuteResponse | null
  executeError: string | null
  canPrepare: boolean
  canExecute: boolean
  runPrepare: () => Promise<void>
  selectFreight: (templateName: string) => void
  runExecute: () => Promise<void>
  confirmOutcome: (outcome: 'warehoused' | 'not_created', itemId?: string) => Promise<void>
}

export function useWarehousePublish({
  recordId,
  sourcePlatform,
  selectedStores,
  targetPlatform,
  publishChannel,
  collectStoreId,
  refreshing = false,
  onRecordUpdated,
}: UseWarehousePublishParams): WarehousePublishController {
  const eligibility = useMemo(
    () =>
      computeWarehouseEligibility({
        sourcePlatform,
        selectedStores,
        targetPlatform,
        publishChannel,
        collectStoreId,
      }),
    [sourcePlatform, selectedStores, targetPlatform, publishChannel, collectStoreId],
  )

  const targetKey = useMemo(
    () =>
      [
        recordId,
        collectStoreId ?? '',
        String(sourcePlatform || '').trim().toLowerCase(),
        selectedStores.map(s => s.id).join(','),
        targetPlatform,
        publishChannel,
      ].join('::'),
    [recordId, collectStoreId, sourcePlatform, selectedStores, targetPlatform, publishChannel],
  )

  const [state, setState] = useState<WarehousePanelState>(() => createEmptyState(targetKey))
  const activeState = state.targetKey === targetKey ? state : createEmptyState(targetKey)

  const mountedRef = useRef(true)
  const targetKeyRef = useRef(targetKey)
  const prepareSeqRef = useRef(0)
  const executeSeqRef = useRef(0)
  const prepareInFlightRef = useRef(false)
  const executeInFlightRef = useRef(false)
  const prevRefreshingRef = useRef(refreshing)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    targetKeyRef.current = targetKey
    prepareSeqRef.current += 1
    executeSeqRef.current += 1
    prepareInFlightRef.current = false
    executeInFlightRef.current = false
    setState(createEmptyState(targetKey))
  }, [targetKey])

  useEffect(() => {
    const wasRefreshing = prevRefreshingRef.current
    prevRefreshingRef.current = refreshing
    if (!wasRefreshing && refreshing) {
      prepareSeqRef.current += 1
      executeSeqRef.current += 1
      prepareInFlightRef.current = false
      executeInFlightRef.current = false
      setState(createEmptyState(targetKeyRef.current))
    }
  }, [refreshing])

  const freightOptions = useMemo(
    () => normalizeFreightOptions(activeState.prepareData?.freight_options),
    [activeState.prepareData],
  )

  const isTerminalResult =
    activeState.executeResult?.status === 'warehoused' ||
    activeState.executeResult?.status === 'already_warehoused' ||
    activeState.executeResult?.status === 'awaiting_verification'

  const canPrepare =
    eligibility.eligible && !activeState.prepareBusy && !activeState.executeBusy

  const canExecute =
    eligibility.eligible &&
    !activeState.prepareBusy &&
    !activeState.executeBusy &&
    activeState.prepareData !== null &&
    freightOptions.length > 0 &&
    activeState.selectedFreight !== '' &&
    freightOptions.includes(activeState.selectedFreight) &&
    !isTerminalResult

  const runPrepare = useCallback(async () => {
    if (!eligibility.eligible || !eligibility.store) return
    if (prepareInFlightRef.current || executeInFlightRef.current) return

    const expectedTargetKey = targetKey
    const storeId = eligibility.store.id
    const seq = ++prepareSeqRef.current
    prepareInFlightRef.current = true

    setState({
      ...createEmptyState(expectedTargetKey),
      prepareBusy: true,
    })

    try {
      const res = await publishApi.prepareWarehouse({
        collected_item_id: recordId,
        store_id: storeId,
      })
      if (
        !mountedRef.current ||
        prepareSeqRef.current !== seq ||
        targetKeyRef.current !== expectedTargetKey
      ) {
        return
      }
      if ('status' in res) {
        setState({ ...createEmptyState(expectedTargetKey), executeResult: res })
        onRecordUpdated(recordId)
        return
      }
      if (res.store_id && res.store_id !== storeId) {
        return
      }
      const options = normalizeFreightOptions(res.freight_options)
      const defaultFreight =
        res.freight_template && options.includes(res.freight_template)
          ? res.freight_template
          : ''

      setState({
        targetKey: expectedTargetKey,
        prepareData: res,
        selectedFreight: defaultFreight,
        prepareBusy: false,
        prepareError: null,
        executeBusy: false,
        executeResult: null,
        executeError: null,
      })
      onRecordUpdated(recordId)
    } catch (err) {
      if (
        !mountedRef.current ||
        prepareSeqRef.current !== seq ||
        targetKeyRef.current !== expectedTargetKey
      ) {
        return
      }
      setState({
        ...createEmptyState(expectedTargetKey),
        prepareBusy: false,
        prepareError: err instanceof Error ? err.message : String(err),
      })
    } finally {
      if (prepareSeqRef.current === seq) {
        prepareInFlightRef.current = false
      }
    }
  }, [eligibility.eligible, eligibility.store, onRecordUpdated, recordId, targetKey])

  const selectFreight = useCallback(
    (templateName: string) => {
      if (!activeState.prepareData) return
      const options = normalizeFreightOptions(activeState.prepareData.freight_options)
      if (templateName !== '' && !options.includes(templateName)) return
      setState(prev => {
        if (prev.targetKey !== targetKey) return prev
        return {
          ...prev,
          selectedFreight: templateName,
          executeError: null,
          executeResult:
            prev.executeResult?.status === 'precheck_failed' ? null : prev.executeResult,
        }
      })
    },
    [activeState.prepareData, targetKey],
  )

  const submit = useCallback(async (outcome?: 'warehoused' | 'not_created', itemId?: string) => {
    if (!eligibility.store || !eligibility.eligible) return
    if (outcome ? activeState.executeResult?.status !== 'awaiting_verification' : !canExecute) return
    if (executeInFlightRef.current || prepareInFlightRef.current) return

    const expectedTargetKey = targetKey
    const storeId = eligibility.store.id
    const freightTemplate = activeState.selectedFreight
    const seq = ++executeSeqRef.current
    executeInFlightRef.current = true

    setState(prev => ({
      ...(prev.targetKey === expectedTargetKey ? prev : createEmptyState(expectedTargetKey)),
      targetKey: expectedTargetKey,
      executeBusy: true,
      executeError: null,
      executeResult: outcome ? prev.executeResult : null,
    }))

    try {
      const target = { collected_item_id: recordId, store_id: storeId }
      const res = outcome
        ? await publishApi.confirmWarehouse({ ...target, outcome, target_item_id: itemId, expected_updated_at: activeState.executeResult?.updated_at })
        : await publishApi.executeWarehouse({ ...target, freight_template: freightTemplate })
      if (
        !mountedRef.current ||
        executeSeqRef.current !== seq ||
        targetKeyRef.current !== expectedTargetKey
      ) {
        return
      }
      setState(prev => ({
        ...(prev.targetKey === expectedTargetKey ? prev : createEmptyState(expectedTargetKey)),
        targetKey: expectedTargetKey,
        executeBusy: false,
        executeResult: res,
        prepareData: outcome ? null : prev.prepareData,
        executeError: null,
      }))
      onRecordUpdated(recordId)
    } catch (err) {
      if (
        !mountedRef.current ||
        executeSeqRef.current !== seq ||
        targetKeyRef.current !== expectedTargetKey
      ) {
        return
      }
      setState(prev => ({
        ...(prev.targetKey === expectedTargetKey ? prev : createEmptyState(expectedTargetKey)),
        targetKey: expectedTargetKey,
        executeBusy: false,
        executeError: err instanceof Error ? err.message : String(err),
      }))
    } finally {
      if (executeSeqRef.current === seq) {
        executeInFlightRef.current = false
      }
    }
  }, [
    activeState.executeResult,
    activeState.selectedFreight,
    canExecute,
    eligibility.eligible,
    eligibility.store,
    onRecordUpdated,
    recordId,
    targetKey,
  ])

  return {
    eligibility,
    prepareData: activeState.prepareData,
    freightOptions,
    selectedFreight: activeState.selectedFreight,
    prepareBusy: activeState.prepareBusy,
    prepareError: activeState.prepareError,
    executeBusy: activeState.executeBusy,
    executeResult: activeState.executeResult,
    executeError: activeState.executeError,
    canPrepare,
    canExecute,
    runPrepare,
    selectFreight,
    runExecute: () => submit(),
    confirmOutcome: submit,
  }
}
