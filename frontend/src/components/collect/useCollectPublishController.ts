import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { publishApi } from '../../api'
import type { XwbStatusResponse } from '../../api'
import type { ReleaseImages } from './PublishListingSettings'
import type {
  CollectedItemDetail,
  MissingCategoryProp,
  PublishedStoreSummary,
  PublishRecordOut,
  Store,
} from '../../types'
import { buildInitialOverrides } from './collectUiHelpers'
import { useWarehousePublish } from './useWarehousePublish'
import { checkTaobaoOrTmall } from '../mainImageWorkbenchGuide/guideHelpers'
import type { PublishFilterSettingsValue } from './PublishFilterSettings'
import {
  categoryReviewScopeKey,
  useCategoryFallbackReview,
} from './useCategoryFallbackReview'
import {
  buildBasePayloadConfig,
  INITIAL_PUBLISH_FILTERS,
  missingCatPropsFrom,
  resolveStoreListingTarget,
} from './collectPayloadHelpers'
import { usePublishListingAndDefaults } from './usePublishListingAndDefaults'

export function useCollectPublishController(params: {
  record: CollectedItemDetail
  stores: Store[]
  selectedStore?: Store | null
  refreshing: boolean
  onRecordUpdated: (recordId: string, publishedStores?: PublishedStoreSummary[]) => void
}) {
  const { record, stores, selectedStore, refreshing, onRecordUpdated } = params
  const { t } = useTranslation()

  const taobaoStores = useMemo(
    () => stores.filter(s => checkTaobaoOrTmall(s)),
    [stores],
  )
  const [pickedStoreIds, setPickedStoreIds] = useState<string[]>(() =>
    selectedStore && checkTaobaoOrTmall(selectedStore)
      ? [selectedStore.id]
      : taobaoStores[0]
        ? [taobaoStores[0].id]
        : [],
  )
  const [targetPlatform, setTargetPlatform] = useState<'taobao' | 'tmall'>('taobao')
  const [endpointMode, setEndpointMode] = useState<string>('v2')
  const [autoSolveSlider, setAutoSolveSlider] = useState(false)
  const [publishChannel, setPublishChannel] = useState<'local' | 'duotao' | 'cloud' | 'xwb'>('local')
  const [relayBase, setRelayBase] = useState('')
  const [relaySession, setRelaySession] = useState('')
  const [xwbBase, setXwbBase] = useState('')
  const [xwbStoreName, setXwbStoreName] = useState('')
  const [xwbCheckCookie, setXwbCheckCookie] = useState(false)
  const [xwbStatusBusy, setXwbStatusBusy] = useState(false)
  const [xwbStatusResult, setXwbStatusResult] = useState<XwbStatusResponse | null>(null)
  const [cloudRefreshBusy, setCloudRefreshBusy] = useState(false)
  const [cloudRefreshNote, setCloudRefreshNote] = useState<string | null>(null)

  const [overrides, setOverrides] = useState(() => buildInitialOverrides(record.detail))
  const [publishFilters, setPublishFilters] =
    useState<PublishFilterSettingsValue>(INITIAL_PUBLISH_FILTERS)
  const [titlePrefix, setTitlePrefix] = useState('')
  const [titleSuffix, setTitleSuffix] = useState('')
  const [taobaoNoBrand, setTaobaoNoBrand] = useState(false)

  const [previewBusyKey, setPreviewBusyKey] = useState<string | null>(null)
  const [publishBusy, setPublishBusy] = useState(false)
  const [publishError, setPublishError] = useState<string | null>(null)
  const [execResults, setExecResults] = useState<PublishRecordOut[] | null>(null)
  const [missingCatProps, setMissingCatProps] = useState<
    Record<string, MissingCategoryProp[]>
  >({})
  const [releaseImages, setReleaseImages] = useState<ReleaseImages>({})
  const [confirmedRecords, setConfirmedRecords] = useState<Record<string, PublishRecordOut>>({})

  const recordVersion = JSON.stringify([record.id, record.collected_at])
  const editedRecord = useRef(recordVersion)
  const mountedRef = useRef(true)
  const previewSeqRef = useRef(0)
  const publishSeqRef = useRef(0)
  const xwbSeqRef = useRef(0)
  const cloudSeqRef = useRef(0)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  useEffect(() => {
    if (pickedStoreIds.length === 0 && taobaoStores.length > 0) {
      setPickedStoreIds([
        selectedStore && checkTaobaoOrTmall(selectedStore)
          ? selectedStore.id
          : taobaoStores[0].id,
      ])
    }
  }, [selectedStore, taobaoStores, pickedStoreIds.length])

  const selectedStores = useMemo(
    () => taobaoStores.filter(s => pickedStoreIds.includes(s.id)),
    [taobaoStores, pickedStoreIds],
  )
  const warehouse = useWarehousePublish({
    recordId: record.id,
    sourcePlatform: record.platform,
    selectedStores,
    targetPlatform,
    publishChannel,
    collectStoreId: record.collect_store_id,
    refreshing,
    onRecordUpdated,
  })

  const isLocalChannel = publishChannel === 'local' || publishChannel === 'duotao'

  const basePayloadConfig = useMemo(
    () =>
      buildBasePayloadConfig({
        detail: record.detail || { item_id: record.item_id },
        publishFilters,
        taobaoNoBrand,
        titlePrefix,
        titleSuffix,
        isLocalChannel,
        releaseImages,
        overrides,
      }),
    [
      isLocalChannel,
      overrides,
      publishFilters,
      record.detail,
      record.item_id,
      releaseImages,
      taobaoNoBrand,
      titlePrefix,
      titleSuffix,
    ],
  )

  const listingTarget = useCallback(
    (store: Store) =>
      resolveStoreListingTarget({
        store,
        targetPlatform,
        endpointMode,
        sourcePlatform: record.platform,
      }),
    [endpointMode, record.platform, targetPlatform],
  )

  const categoryReview = useCategoryFallbackReview({
    recordId: record.id,
    collectedAt: record.collected_at,
    selectedStores,
    resolveStoreTarget: listingTarget,
    basePayloadConfig,
  })

  const selectedCatKey = selectedStores
    .map(store => `${store.id}:${categoryReview.getSelectedCatIdForStore(store.id) || ''}`)
    .join(',')
  const listingContext = JSON.stringify([
    record.id,
    record.collected_at,
    targetPlatform,
    endpointMode,
    overrides.cateId,
    selectedCatKey,
  ])

  const previewTargetKey = `${recordVersion}::${categoryReview.activeReviewStore?.id || ''}::${categoryReview.activeSignature || ''}`
  const previewBusy = previewBusyKey === previewTargetKey

  const latestRecordVersionRef = useRef(recordVersion)
  const latestPreviewTargetKeyRef = useRef(previewTargetKey)

  useEffect(() => {
    latestRecordVersionRef.current = recordVersion
  }, [recordVersion])

  useEffect(() => {
    latestPreviewTargetKeyRef.current = previewTargetKey
    previewSeqRef.current += 1
    setPreviewBusyKey(null)
  }, [previewTargetKey])

  const listingAndDefaults = usePublishListingAndDefaults({
    recordId: record.id,
    recordVersion,
    pickedStoreIds,
    selectedStores,
    listingContext,
    listingTarget,
    buildPayloadForStore: categoryReview.buildPayloadForStore,
    mountedRef,
    latestRecordVersionRef,
    setPublishError,
  })

  useEffect(() => {
    if (editedRecord.current === recordVersion) return
    editedRecord.current = recordVersion
    publishSeqRef.current += 1
    xwbSeqRef.current += 1
    setOverrides(buildInitialOverrides(record.detail))
    setExecResults(null)
    setPublishError(null)
    setPublishBusy(false)
    setXwbStatusBusy(false)
    setXwbStatusResult(null)
    setMissingCatProps({})
  }, [recordVersion, record.detail])

  const toggleStorePick = (storeId: string) => {
    setPickedStoreIds(prev =>
      prev.includes(storeId) ? prev.filter(id => id !== storeId) : [...prev, storeId],
    )
  }

  const runPreview = async () => {
    const store = categoryReview.activeReviewStore || selectedStores[0] || taobaoStores[0]
    if (!store) {
      setPublishError('请先选择一个淘宝/天猫店铺')
      return
    }
    const seq = ++previewSeqRef.current
    const expectedRecordId = record.id
    const expectedRecordVersion = recordVersion
    const expectedStoreId = store.id
    const expectedScopeKey = categoryReviewScopeKey(record.id, store.id)
    const expectedSignature = categoryReview.signatureForStore(store)
    const expectedTargetKey = previewTargetKey
    const shelf =
      listingAndDefaults.optionsContext === listingContext && isLocalChannel
        ? listingAndDefaults.listingByStore[store.id]?.shelf_status
        : undefined
    setPreviewBusyKey(expectedTargetKey)
    setPublishError(null)
    try {
      const res = await publishApi.preview({
        collected_item_id: expectedRecordId,
        store_id: expectedStoreId,
        ...listingTarget(store),
        ...(shelf === 'instock' || shelf === 'onsale' ? { shelf_status: shelf } : {}),
        ...categoryReview.buildPayloadForStore(expectedStoreId),
      })
      if (
        !mountedRef.current ||
        previewSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion ||
        latestPreviewTargetKeyRef.current !== expectedTargetKey ||
        (res.collected_item_id && res.collected_item_id !== expectedRecordId) ||
        (res.store_id && res.store_id !== expectedStoreId)
      ) {
        return
      }
      categoryReview.recordPreviewSuccess({
        scopeKey: expectedScopeKey,
        recordVersion: expectedRecordVersion,
        signature: expectedSignature,
        response: res,
      })
    } catch (err) {
      if (
        !mountedRef.current ||
        previewSeqRef.current !== seq ||
        latestPreviewTargetKeyRef.current !== expectedTargetKey
      ) {
        return
      }
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current && previewSeqRef.current === seq) {
        setPreviewBusyKey(current => (current === expectedTargetKey ? null : current))
      }
    }
  }

  const checkXwbStatus = async () => {
    const storeId = pickedStoreIds[0] || taobaoStores[0]?.id
    if (!storeId) {
      setPublishError('请先选择一个淘宝/天猫店铺')
      return
    }
    const seq = ++xwbSeqRef.current
    const expectedRecordVersion = recordVersion
    setXwbStatusBusy(true)
    setPublishError(null)
    try {
      const res = await publishApi.xwbStatus({
        store_id: storeId,
        target_platform: targetPlatform,
        xwb_base: xwbBase.trim() || undefined,
        xwb_store_name: xwbStoreName.trim() || undefined,
        check_cookie: xwbCheckCookie,
      })
      if (
        !mountedRef.current ||
        xwbSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setXwbStatusResult(res)
    } catch (err) {
      if (
        !mountedRef.current ||
        xwbSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current && xwbSeqRef.current === seq) {
        setXwbStatusBusy(false)
      }
    }
  }

  const refreshCloudRelayHosts = async () => {
    const seq = ++cloudSeqRef.current
    setCloudRefreshBusy(true)
    setCloudRefreshNote(null)
    try {
      const res = await publishApi.refreshCloudHosts()
      if (!mountedRef.current || cloudSeqRef.current !== seq) return
      if (res.reachable_host) {
        setRelayBase(res.reachable_host)
        setCloudRefreshNote(`已填充可达节点：${res.reachable_host}`)
      } else {
        setCloudRefreshNote(
          res.candidates.length > 0
            ? `serverInfo 返回 ${res.candidates.length} 个候选节点，均不可达`
            : 'serverInfo 未返回可用节点',
        )
      }
    } catch (err) {
      if (!mountedRef.current || cloudSeqRef.current !== seq) return
      setCloudRefreshNote(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current && cloudSeqRef.current === seq) {
        setCloudRefreshBusy(false)
      }
    }
  }

  const resumeDescription = async (attempt: PublishRecordOut) => {
    const seq = ++publishSeqRef.current
    const expectedRecordId = record.id
    const expectedRecordVersion = recordVersion
    setPublishBusy(true)
    setPublishError(null)
    try {
      const res = await publishApi.execute({
        collected_item_id: expectedRecordId,
        store_ids: [attempt.store_id],
        target_platform: attempt.target_platform,
        endpoint_mode: attempt.endpoint_mode,
        channel:
          Array.isArray(attempt.fix_log) &&
          attempt.fix_log.some(entry => entry?.channel === 'duotao')
            ? 'duotao'
            : 'local',
        resume_description: true,
      })
      onRecordUpdated(expectedRecordId, res.published_stores)
      if (
        !mountedRef.current ||
        publishSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setExecResults(res.results)
    } catch (err) {
      if (
        !mountedRef.current ||
        publishSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current && publishSeqRef.current === seq) {
        setPublishBusy(false)
      }
    }
  }

  const confirmReceipt = async (attempt: PublishRecordOut, created: boolean) => {
    const seq = ++publishSeqRef.current
    const expectedRecordId = record.id
    const expectedRecordVersion = recordVersion
    setPublishBusy(true)
    setPublishError(null)
    try {
      const id = attempt.target_item_id
      const confirmed =
        created && id
          ? await publishApi.confirmCreated(attempt.id, id)
          : id
            ? await publishApi.confirmNotCreated(attempt.id, id)
            : await publishApi.confirmNotCreated(attempt.id)
      onRecordUpdated(expectedRecordId)
      if (
        !mountedRef.current ||
        publishSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setConfirmedRecords(previous => ({ ...previous, [attempt.id]: confirmed }))
      setExecResults(
        previous => previous?.map(row => (row.id === attempt.id ? confirmed : row)) ?? null,
      )
    } catch (err) {
      if (
        !mountedRef.current ||
        publishSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current && publishSeqRef.current === seq) {
        setPublishBusy(false)
      }
    }
  }

  const runPublish = async (storeIds = pickedStoreIds) => {
    if (storeIds.length === 0) {
      setPublishError('请至少选择一个目标发布店铺')
      return
    }
    const categoryBlock = categoryReview.getSubmitBlockReason(storeIds)
    if (categoryBlock) {
      setPublishError(categoryBlock)
      return
    }
    const {
      optionsContext,
      optionsByStore,
      listingByStore,
      skuMappingByStore,
      activeCatProps,
      catPropsFor,
    } = listingAndDefaults
    if (
      isLocalChannel &&
      (optionsContext !== listingContext ||
        storeIds.some(
          id =>
            !optionsByStore[id] ||
            (optionsByStore[id].listing.freight_template?.required &&
              !listingByStore[id]?.freight_template),
        ))
    ) {
      setPublishError(t('publishListing.readFirst'))
      return
    }
    if (
      isLocalChannel &&
      storeIds.some(id => !listingByStore[id]?.shelf_status && !listingByStore[id]?.shelf_time)
    ) {
      setPublishError(t('publishListing.shelf_unavailable'))
      return
    }
    const seq = ++publishSeqRef.current
    const expectedRecordId = record.id
    const expectedRecordVersion = recordVersion
    const expectedListingContext = listingContext
    const targetPayload = categoryReview.buildPayloadForStore(
      storeIds.length === 1 ? storeIds[0] : undefined,
    )
    setPublishBusy(true)
    setPublishError(null)
    try {
      const res = await publishApi.execute({
        collected_item_id: expectedRecordId,
        store_ids: storeIds,
        target_platform: targetPlatform,
        endpoint_mode: endpointMode,
        auto_solve_slider: autoSolveSlider,
        channel: publishChannel,
        relay_base: relayBase.trim() || undefined,
        relay_session: relaySession.trim() || undefined,
        xwb_base: xwbBase.trim() || undefined,
        xwb_store_name: xwbStoreName.trim() || undefined,
        ...(isLocalChannel && {
          listing_by_store: Object.fromEntries(
            storeIds.map(id => [id, listingByStore[id] || {}]),
          ),
          sku_mapping_by_store: Object.fromEntries(
            storeIds.flatMap(id => (skuMappingByStore[id] ? [[id, skuMappingByStore[id]]] : [])),
          ),
        }),
        ...(isLocalChannel &&
          activeCatProps && {
            cat_prop_by_store: Object.fromEntries(
              storeIds.flatMap(storeId => {
                const props = catPropsFor(storeId)
                return props ? [[storeId, props]] : []
              }),
            ),
          }),
        ...targetPayload,
      })
      onRecordUpdated(expectedRecordId, res.published_stores)
      if (
        !mountedRef.current ||
        publishSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setExecResults(res.results)
      listingAndDefaults.syncAfterPublish(expectedListingContext)
      setMissingCatProps(missingCatPropsFrom(res.results))
    } catch (err) {
      if (
        !mountedRef.current ||
        publishSeqRef.current !== seq ||
        latestRecordVersionRef.current !== expectedRecordVersion
      ) {
        return
      }
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      if (mountedRef.current && publishSeqRef.current === seq) {
        setPublishBusy(false)
      }
    }
  }

  return {
    taobaoStores,
    selectedStores,
    pickedStoreIds,
    toggleStorePick,
    targetPlatform,
    setTargetPlatform,
    endpointMode,
    setEndpointMode,
    autoSolveSlider,
    setAutoSolveSlider,
    publishChannel,
    setPublishChannel,
    isLocalChannel,
    relayBase,
    setRelayBase,
    relaySession,
    setRelaySession,
    xwbBase,
    setXwbBase,
    xwbStoreName,
    setXwbStoreName,
    xwbCheckCookie,
    setXwbCheckCookie,
    xwbStatusBusy,
    xwbStatusResult,
    cloudRefreshBusy,
    cloudRefreshNote,
    overrides,
    setOverrides,
    publishFilters,
    setPublishFilters,
    titlePrefix,
    setTitlePrefix,
    titleSuffix,
    setTitleSuffix,
    taobaoNoBrand,
    setTaobaoNoBrand,
    releaseImages,
    setReleaseImages,
    previewBusy,
    publishBusy,
    publishError,
    execResults,
    missingCatProps,
    confirmedRecords,
    listingContext,
    warehouse,
    categoryReview,
    listingAndDefaults,
    runPreview,
    runPublish,
    checkXwbStatus,
    refreshCloudRelayHosts,
    resumeDescription,
    confirmReceipt,
  }
}
