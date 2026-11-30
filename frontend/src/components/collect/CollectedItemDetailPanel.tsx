import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { publishApi } from '../../api'
import type {
  PublishListingOptions,
  PublishListingSelection,
  PublishSkuMapping,
  XwbStatusResponse,
} from '../../api'
import { PublishImageSettings, PublishListingSettings, PublishShelfStatus, type ReleaseImages } from './PublishListingSettings'
import type {
  CollectedItemDetail,
  MissingCategoryProp,
  PublishedStoreSummary,
  PublishPreviewResponse,
  PublishRecordOut,
  Store,
} from '../../types'
import {
  buildInitialOverrides,
  endpointModeLabel,
  formatShortTime,
  partitionPublishedStores,
  platformBadge,
  publishStatusBadge,
  storePublishStatusSummary,
} from './collectUiHelpers'
import { WarehousePublishPanelView } from './WarehousePublishPanel'
import { useWarehousePublish } from './useWarehousePublish'
import { checkTaobaoOrTmall } from '../mainImageWorkbenchGuide/guideHelpers'
import { CollectedExtraFieldsSection } from './CollectedExtraFieldsSection'
import {
  PublishFilterSettings,
  type PublishFilterSettingsValue,
} from './PublishFilterSettings'

type DetailTab = 'detail' | 'publish' | 'history'

function missingCatPropsFrom(
  results: PublishRecordOut[],
): Record<string, MissingCategoryProp[]> {
  const out: Record<string, MissingCategoryProp[]> = {}
  for (const row of results) {
    const log = Array.isArray(row.fix_log) ? row.fix_log : []
    const entry = log.find(
      item =>
        item
        && typeof item === 'object'
        && typeof (item as Record<string, unknown>).missing_props === 'string',
    )
    if (!entry) continue
    try {
      const parsed = JSON.parse(
        String((entry as Record<string, unknown>).missing_props),
      )
      if (Array.isArray(parsed) && parsed.length) {
        out[row.store_id] = parsed as MissingCategoryProp[]
      }
    } catch {
      // A malformed log line must never block the publish screen.
    }
  }
  return out
}

export interface CollectedItemDetailPanelProps {
  record: CollectedItemDetail
  stores: Store[]
  selectedStore?: Store | null
  refreshing?: boolean
  onRefreshCollect: (record: CollectedItemDetail) => void
  onRecordUpdated: (recordId: string, publishedStores?: PublishedStoreSummary[]) => void
  onClose?: () => void
}

export function CollectedItemDetailPanel({
  record,
  stores,
  selectedStore,
  refreshing = false,
  onRefreshCollect,
  onRecordUpdated,
  onClose,
}: CollectedItemDetailPanelProps) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<DetailTab>('detail')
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
  const [publishFilters, setPublishFilters] = useState<PublishFilterSettingsValue>({
    noSku: false,
    notBaoYou: false,
    title: '',
    priceMin: '',
    priceMax: '',
    allViolations: false,
    seasons: [],
    categories: '',
    brand: '',
    seller: '',
    description: '',
    sku: '',
    skuOption: 'sku',
    black: '',
    stockMin: '',
    skuPriceMin: '',
    skuPriceMax: '',
    skuStockMin: '',
    saleMin: '',
    detailImageMin: '',
    titleEnglishMax: '',
  })
  const [titlePrefix, setTitlePrefix] = useState('')
  const [titleSuffix, setTitleSuffix] = useState('')
  const [taobaoNoBrand, setTaobaoNoBrand] = useState(false)

  const [previewBusy, setPreviewBusy] = useState(false)
  const [publishBusy, setPublishBusy] = useState(false)
  const [publishError, setPublishError] = useState<string | null>(null)
  const [previewData, setPreviewData] = useState<PublishPreviewResponse | null>(null)
  const [execResults, setExecResults] = useState<PublishRecordOut[] | null>(null)
  const [listingBusy, setListingBusy] = useState(false)
  const [optionsByStore, setOptionsByStore] = useState<Record<string, PublishListingOptions>>({})
  const [optionsContext, setOptionsContext] = useState('')
  const [categoryParent, setCategoryParent] = useState<string | undefined>()
  const [listingByStore, setListingByStore] = useState<Record<string, PublishListingSelection>>({})
  const [skuMappingByStore, setSkuMappingByStore] = useState<Record<string, PublishSkuMapping>>({})
  const [missingCatProps, setMissingCatProps] = useState<Record<string, MissingCategoryProp[]>>({})
  const [catPropValues, setCatPropValues] = useState<Record<string, Record<string, string | string[]>>>({})
  const [catPropContext, setCatPropContext] = useState('')
  const [catPropSaved, setCatPropSaved] = useState<string | null>(null)
  const [savedDefaults, setSavedDefaults] = useState<{
    context: string
    props: Record<string, Record<string, string | string[]>>
  } | null>(null)
  const [defaultsBusy, setDefaultsBusy] = useState(false)
  const [releaseImages, setReleaseImages] = useState<ReleaseImages>({})
  const listingContext = JSON.stringify([record.id, record.collected_at, targetPlatform, endpointMode, overrides.cateId])
  const activeCatProps = catPropContext === listingContext
  const recordVersion = JSON.stringify([record.id, record.collected_at])
  const editedRecord = useRef(recordVersion)

  useEffect(() => {
    if (editedRecord.current === recordVersion) return
    editedRecord.current = recordVersion
    setOverrides(buildInitialOverrides(record.detail))
    setPreviewData(null)
    setExecResults(null)
    setPublishError(null)
    setMissingCatProps({})
    setCatPropValues({})
    setCatPropContext('')
    setCatPropSaved(null)
  }, [recordVersion, record.detail])

  useEffect(() => {
    if (pickedStoreIds.length === 0 && taobaoStores.length > 0) {
      setPickedStoreIds([
        selectedStore && checkTaobaoOrTmall(selectedStore)
          ? selectedStore.id
          : taobaoStores[0].id,
      ])
    }
  }, [selectedStore, taobaoStores, pickedStoreIds.length])

  const plat = platformBadge(record.platform)
  const det = record.detail || { item_id: record.item_id }
  const publishedStores = useMemo(() => record.published_stores || [], [record.published_stores])
  const [confirmedRecords, setConfirmedRecords] = useState<Record<string, PublishRecordOut>>({})
  const historyRecords = (record.publish_records || []).map(row => confirmedRecords[row.id] ?? row)
  const { published: succeededStores, records: attemptStores } = useMemo(
    () => partitionPublishedStores(publishedStores),
    [publishedStores],
  )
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

  const buildPayloadConfig = () => {
    const parseNum = (v: string | number): number | null => {
      const s = String(v ?? '').trim()
      if (!s) return null
      const n = Number(s)
      return Number.isFinite(n) ? n : null
    }
    const splitLines = (value: string) =>
      value.split(/\r?\n/).map(item => item.trim()).filter(Boolean)
    const filterConfig: Record<string, unknown> = {
      noSku: publishFilters.noSku,
      notBaoYou: publishFilters.notBaoYou,
      type: publishFilters.allViolations ? ['all'] : [],
      jiJie: publishFilters.seasons,
      cat: splitLines(publishFilters.categories),
      brand: publishFilters.brand,
      seller: publishFilters.seller,
      title: publishFilters.title,
      desc: publishFilters.description,
      sku: publishFilters.sku,
      skuOption: publishFilters.skuOption,
      price: {
        min: parseNum(publishFilters.priceMin) ?? 0,
        max: parseNum(publishFilters.priceMax) ?? 9999999,
      },
      kuCun: { min: parseNum(publishFilters.stockMin) ?? 0 },
      skuPrice: {
        min: parseNum(publishFilters.skuPriceMin) ?? 0,
        max: parseNum(publishFilters.skuPriceMax) ?? 9999999,
      },
      skuKuCun: { min: parseNum(publishFilters.skuStockMin) ?? 0 },
      sale: { min: parseNum(publishFilters.saleMin) ?? 0 },
      detailImg: { min: parseNum(publishFilters.detailImageMin) ?? 0 },
      titleEng: { max: parseNum(publishFilters.titleEnglishMax) ?? 999 },
      black: publishFilters.black,
    }
    const fixConfig: Record<string, unknown> = {
      taobaoNoBrand: taobaoNoBrand ? 1 : 0,
      formatTitle: {
        prefix: titlePrefix,
        suffix: titleSuffix,
        replace: [],
        delete: '',
        rand: 0,
        deleteType: [],
      },
    }
    if (isLocalChannel && Object.keys(releaseImages).length) {
      const { CustomMainImages, ...rest } = releaseImages
      fixConfig.release_images = {
        ...rest,
        ...(typeof CustomMainImages === 'string' && {
          CustomMainImages: CustomMainImages.split('\n').map(url => url.trim()).filter(Boolean),
        }),
      }
    }
    const initial = buildInitialOverrides(record.detail)
    const { editWeight, ...fields } = overrides
    const changes: Record<string, unknown> = {}
    for (const name of Object.keys(fields) as Array<keyof typeof fields>) {
      if (fields[name] !== initial[name]) changes[name] = fields[name]
    }
    const weightChanges: Record<string, number> = {}
    for (const name of Object.keys(editWeight) as Array<keyof typeof editWeight>) {
      const value = parseNum(editWeight[name])
      if (value !== null && value !== parseNum(initial.editWeight[name])) weightChanges[name] = value
    }
    if (Object.keys(weightChanges).length) changes.editWeight = weightChanges
    return { filter_config: filterConfig, fix_config: fixConfig, overrides: changes }
  }

  const toggleStorePick = (storeId: string) => {
    setPickedStoreIds(prev =>
      prev.includes(storeId) ? prev.filter(id => id !== storeId) : [...prev, storeId],
    )
  }

  const listingTarget = (store: Store) => {
    const platforms = Object.keys(store.platform_countries || {})
    const supported = (platforms.length ? platforms : store.platforms || [])
      .map(platform => platform.trim().toLowerCase())
      .filter(platform => platform === 'taobao' || platform === 'tmall')
    const platform = supported.includes(targetPlatform) ? targetPlatform
      : supported.find(platform => platform === record.platform) || supported[0] || targetPlatform
    return {
      target_platform: platform,
      endpoint_mode: platform === targetPlatform ? endpointMode : platform === 'tmall' ? 'tmall' : 'v2',
    }
  }

  const runPreview = async () => {
    const store = selectedStores[0] || taobaoStores[0]
    if (!store) {
      setPublishError('请先选择一个淘宝/天猫店铺')
      return
    }
    const shelf = optionsContext === listingContext && isLocalChannel
      ? listingByStore[store.id]?.shelf_status : undefined
    setPreviewBusy(true)
    setPublishError(null)
    try {
      const res = await publishApi.preview({
        collected_item_id: record.id,
        store_id: store.id,
        ...listingTarget(store),
        ...(shelf === 'instock' || shelf === 'onsale' ? { shelf_status: shelf } : {}),
        ...buildPayloadConfig(),
      })
      setPreviewData(res)
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setPreviewBusy(false)
    }
  }

  const loadListingOptions = async (parent = categoryParent) => {
    setListingBusy(true)
    setPublishError(null)
    try {
      const entries = []
      for (const store of selectedStores) {
        const options = await publishApi.listingOptions({
          collected_item_id: record.id,
          store_id: store.id,
          ...listingTarget(store),
          category_parent_id: parent,
          ...buildPayloadConfig(),
        })
        entries.push([store.id, options] as const)
      }
      setOptionsContext(listingContext)
      setOptionsByStore(Object.fromEntries(entries))
      setListingByStore(Object.fromEntries(entries.map(([id, options]) => {
        const choices: PublishListingSelection = Object.fromEntries(
          Object.entries(options.listing).flatMap(([key, control]) =>
            key === 'shelf_status' || key === 'shelf_time' || control.current == null
              ? [] : [[key, control.current]],
          ),
        )
        if (options.listing.shelf_status?.options.some(row => row.value === 'instock')) {
          choices.shelf_status = 'instock'
        }
        return [id, choices]
      })))
      setSkuMappingByStore({})
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setListingBusy(false)
    }
  }

  const checkXwbStatus = async () => {
    const storeId = pickedStoreIds[0] || taobaoStores[0]?.id
    if (!storeId) {
      setPublishError('请先选择一个淘宝/天猫店铺')
      return
    }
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
      setXwbStatusResult(res)
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setXwbStatusBusy(false)
    }
  }

  const refreshCloudRelayHosts = async () => {
    setCloudRefreshBusy(true)
    setCloudRefreshNote(null)
    try {
      const res = await publishApi.refreshCloudHosts()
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
      setCloudRefreshNote(err instanceof Error ? err.message : String(err))
    } finally {
      setCloudRefreshBusy(false)
    }
  }

  const resumeDescription = async (attempt: PublishRecordOut) => {
    setPublishBusy(true)
    setPublishError(null)
    try {
      const res = await publishApi.execute({
        collected_item_id: record.id,
        store_ids: [attempt.store_id],
        target_platform: attempt.target_platform,
        endpoint_mode: attempt.endpoint_mode,
        channel: Array.isArray(attempt.fix_log) && attempt.fix_log.some(entry => entry?.channel === 'duotao') ? 'duotao' : 'local',
        resume_description: true,
      })
      setExecResults(res.results)
      onRecordUpdated(record.id, res.published_stores)
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setPublishBusy(false)
    }
  }

  const confirmReceipt = async (attempt: PublishRecordOut, created: boolean) => {
    setPublishBusy(true)
    setPublishError(null)
    try {
      const id = attempt.target_item_id
      const confirmed = created && id ? await publishApi.confirmCreated(attempt.id, id)
        : id ? await publishApi.confirmNotCreated(attempt.id, id) : await publishApi.confirmNotCreated(attempt.id)
      setConfirmedRecords(previous => ({ ...previous, [attempt.id]: confirmed }))
      setExecResults(previous => previous?.map(row => row.id === attempt.id ? confirmed : row) ?? null)
      onRecordUpdated(record.id)
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setPublishBusy(false)
    }
  }

  const receiptCheckButtons = (attempt: PublishRecordOut) => (
    attempt.status === 'awaiting_verification' && attempt.endpoint_mode !== 'warehouse_copy'
      ? <div className="mt-1 flex flex-wrap gap-2">
        {attempt.target_item_id && <button type="button" disabled={publishBusy}
          onClick={() => void confirmReceipt(attempt, true)} className="px-2 py-1 border rounded">
          已核对商品 {attempt.target_item_id}，确认已建品</button>}
        <button type="button" disabled={publishBusy}
          onClick={() => void confirmReceipt(attempt, false)}
          className="px-2 py-1 border border-amber-300 rounded text-amber-800 disabled:opacity-50"
        >已在目标店铺核查，确认未建品</button>
      </div>
      : null
  )

  const catPropsFor = (storeId: string): Record<string, string | string[]> | null => {
    if (!activeCatProps) return null
    const filled: Record<string, string | string[]> = {}
    for (const [name, raw] of Object.entries(catPropValues[storeId] || {})) {
      const value = Array.isArray(raw) ? raw.map(text => text.trim()).filter(Boolean) : raw.trim()
      if (value.length) filled[name] = value
    }
    return Object.keys(filled).length ? filled : null
  }

  const setCatChoice = (storeId: string, name: string, value: string | string[]) => {
    setCatPropValues(previous => ({ ...previous, [storeId]: { ...previous[storeId], [name]: value } }))
    setCatPropSaved(null)
  }

  const loadCatPropDefaults = async () => {
    setDefaultsBusy(true)
    setPublishError(null)
    try {
      const entries = await Promise.all(pickedStoreIds.map(async id => {
        const categoryId = optionsByStore[id]?.category_id
        if (!categoryId) return [id, {}] as const
        const result = await publishApi.getCategoryProps(id, categoryId)
        return [id, result.props] as const
      }))
      setSavedDefaults({ context: listingContext, props: Object.fromEntries(entries) })
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setDefaultsBusy(false)
    }
  }

  const removeCatPropDefault = async (storeId: string, name: string) => {
    const categoryId = optionsByStore[storeId]?.category_id
    if (!categoryId || optionsContext !== listingContext) return
    setDefaultsBusy(true)
    setPublishError(null)
    try {
      const result = await publishApi.saveCategoryProps(storeId, categoryId, { [name]: null }, { merge: true })
      setSavedDefaults(previous => previous?.context === listingContext ? {
        ...previous, props: { ...previous.props, [storeId]: result.props },
      } : previous)
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setDefaultsBusy(false)
    }
  }

  const saveCatPropDefaults = async () => {
    try {
      let saved = 0
      for (const storeId of pickedStoreIds) {
        const props = catPropsFor(storeId)
        if (!props) continue
        const categoryId = optionsByStore[storeId]?.category_id
        if (optionsContext !== listingContext || !categoryId) throw new Error('请重新读取目标店铺的发布类目')
        const result = await publishApi.saveCategoryProps(storeId, categoryId, props, { merge: true })
        setSavedDefaults(previous => previous?.context === listingContext ? {
          ...previous, props: { ...previous.props, [storeId]: result.props },
        } : previous)
        saved += 1
      }
      setCatPropSaved(
        saved > 0
          ? `已保存 ${saved} 家店的类目默认属性，同类目商品以后自动套用`
          : '还没有填写任何属性值',
      )
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    }
  }

  const runPublish = async (storeIds = pickedStoreIds) => {
    if (storeIds.length === 0) {
      setPublishError('请至少选择一个目标发布店铺')
      return
    }
    if (isLocalChannel && (optionsContext !== listingContext || storeIds.some(id =>
      !optionsByStore[id] || (optionsByStore[id].listing.freight_template?.required && !listingByStore[id]?.freight_template),
    ))) {
      setPublishError(t('publishListing.readFirst'))
      return
    }
    if (isLocalChannel && storeIds.some(id =>
      !listingByStore[id]?.shelf_status && !listingByStore[id]?.shelf_time,
    )) {
      setPublishError(t('publishListing.shelf_unavailable'))
      return
    }
    setPublishBusy(true)
    setPublishError(null)
    try {
      const res = await publishApi.execute({
        collected_item_id: record.id,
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
          listing_by_store: Object.fromEntries(storeIds.map(id => [id, listingByStore[id] || {}])),
          sku_mapping_by_store: Object.fromEntries(storeIds.flatMap(id =>
            skuMappingByStore[id] ? [[id, skuMappingByStore[id]]] : [],
          )),
        }),
        ...(isLocalChannel && activeCatProps && {
          cat_prop_by_store: Object.fromEntries(storeIds.flatMap(storeId => {
            const props = catPropsFor(storeId)
            return props ? [[storeId, props]] : []
          })),
        }),
        ...buildPayloadConfig(),
      })
      setExecResults(res.results)
      if (!activeCatProps) setCatPropValues({})
      setCatPropContext(listingContext)
      setCatPropSaved(null)
      setMissingCatProps(missingCatPropsFrom(res.results))
      onRecordUpdated(record.id, res.published_stores)
    } catch (err) {
      setPublishError(err instanceof Error ? err.message : String(err))
    } finally {
      setPublishBusy(false)
    }
  }

  return (
    <div className="flex-1 flex flex-col min-h-0 bg-white">
      {/* Header */}
      <div className="px-5 py-3.5 border-b border-gray-200 space-y-2.5 bg-white">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 flex-wrap">
              <span className={`text-[11px] font-medium px-2 py-0.5 rounded ${plat.cls}`}>
                {plat.label}
              </span>
              <span className="text-xs font-mono text-gray-500">ID: {record.item_id}</span>
              <span className="text-xs text-gray-400">
                采集 {record.collect_count} 次 · {formatShortTime(record.collected_at)}
              </span>
              {record.collect_store_name && (
                <span className="text-xs text-gray-400">来源店铺: {record.collect_store_name}</span>
              )}
            </div>
            <h2 className="text-base font-semibold text-gray-900 mt-1 break-words">
              {det.title || record.title || record.item_id}
            </h2>
            <div className="text-xs text-indigo-600 truncate mt-0.5">
              <a
                href={record.canonical_url || record.source_url}
                target="_blank"
                rel="noreferrer"
                className="hover:underline"
              >
                {record.canonical_url || record.source_url}
              </a>
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => onRefreshCollect(record)}
              disabled={refreshing}
              className="px-2.5 py-1 text-xs border border-gray-300 rounded-md hover:bg-gray-50 disabled:opacity-50"
            >
              {refreshing ? '重新采集中…' : '重新采集'}
            </button>
            {onClose && (
              <button
                type="button"
                onClick={onClose}
                className="px-2 py-1 text-xs text-gray-400 hover:text-gray-700"
              >
                ✕
              </button>
            )}
          </div>
        </div>

        {/* Published stores provenance bar */}
        <div className="space-y-1.5 pt-1 border-t border-gray-100 text-xs">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-gray-500 font-medium shrink-0">已发布店铺：</span>
            {succeededStores.length === 0 ? (
              <span className="text-gray-400">暂无任何店铺发布过此链接</span>
            ) : (
              succeededStores.map(ps => <StoreSummaryPill key={ps.record_id} summary={ps} />)
            )}
          </div>
          {attemptStores.length > 0 && (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-gray-500 font-medium shrink-0">发布记录：</span>
              {attemptStores.map(ps => (
                <StoreSummaryPill key={ps.record_id} summary={ps} />
              ))}
            </div>
          )}
        </div>

        {/* Sub-tabs */}
        <div className="flex gap-2 pt-1">
          {(
            [
              ['detail', '采集详情'],
              ['publish', '发布到店铺'],
              ['history', `发布记录 (${historyRecords.length})`],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => setTab(k)}
              className={`px-3 py-1 text-xs font-medium rounded-md border transition-colors ${
                tab === k
                  ? 'bg-indigo-600 text-white border-indigo-600'
                  : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto p-5 space-y-5 bg-gray-50">
        {tab === 'detail' && (
          <>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-sm">
              <StatCard label="销售价" value={det.price} />
              <StatCard label="划线价/原价" value={det.origin_price} />
              <StatCard label="库存" value={det.stock_text ?? det.stock} />
              <StatCard label="销量" value={det.sold_vague ?? det.sold} />
              <StatCard label="类目 ID" value={det.category_id} />
              <StatCard label="SPU ID" value={det.spu_id} />
              <StatCard label="来源店铺" value={det.shop_name} />
              <StatCard label="卖家/信用" value={[det.seller_nick, det.credit_level].filter(Boolean).join(' · ') || null} />
              <StatCard label="发货地" value={det.send_city} />
              <StatCard label="副标题" value={det.sub_title} />
              <StatCard label="提取来源" value={det.source} />
              <StatCard label="PC 详情链接" value={det.pc_desc_url} />
            </div>

            {(det.images?.length ?? 0) > 0 && (
              <Section title={`1:1 主图 (${det.images!.length})`}>
                <div className="flex gap-2 overflow-x-auto pb-1">
                  {det.images!.map((src, i) => (
                    <img
                      key={i}
                      src={src}
                      alt={`main-${i}`}
                      className="h-24 w-24 object-cover rounded border border-gray-200 bg-white shrink-0"
                    />
                  ))}
                </div>
              </Section>
            )}

            {(det.images_3_4?.length ?? 0) > 0 && (
              <Section title={`3:4 主图 (${det.images_3_4!.length})`}>
                <div className="flex gap-2 overflow-x-auto pb-1">
                  {det.images_3_4!.map((src, i) => (
                    <img
                      key={i}
                      src={src}
                      alt={`34-${i}`}
                      className="h-28 w-21 object-cover rounded border border-gray-200 bg-white shrink-0"
                    />
                  ))}
                </div>
              </Section>
            )}

            {det.video_url && (
              <Section title="主图视频">
                <div className="text-xs text-indigo-700 break-all">{det.video_url}</div>
              </Section>
            )}

            {(det.sku_props?.length ?? 0) > 0 && (
              <Section title={`销售属性树 (${det.sku_props!.length})`}>
                <div className="space-y-2">
                  {det.sku_props!.map((prop, pi) => (
                    <div key={pi} className="p-2.5 bg-gray-50 rounded border border-gray-200">
                      <div className="text-xs font-medium text-gray-800 mb-1.5">
                        {prop.name || '属性'} (pid: {prop.pid || '-'})
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {(prop.values || []).map((v, vi) => (
                          <span
                            key={vi}
                            className="inline-flex items-center gap-1 px-2 py-0.5 text-xs bg-white border border-gray-200 rounded"
                          >
                            {v.image && (
                              <img src={v.image} alt="" className="w-4 h-4 rounded object-cover" />
                            )}
                            <span>{v.name}</span>
                            {v.vid && <span className="text-[10px] text-gray-400">({v.vid})</span>}
                          </span>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </Section>
            )}

            {(det.skus?.length ?? 0) > 0 && (
              <Section title={`SKU 明细 (${det.skus!.length})`}>
                <div className="overflow-x-auto max-h-72 border border-gray-200 rounded">
                  <table className="w-full text-xs text-left">
                    <thead className="bg-gray-100 text-gray-600 sticky top-0">
                      <tr>
                        <th className="px-2 py-1.5">skuId</th>
                        <th className="px-2 py-1.5">propPath</th>
                        <th className="px-2 py-1.5">价格</th>
                        <th className="px-2 py-1.5">原价/券前</th>
                        <th className="px-2 py-1.5">库存</th>
                        <th className="px-2 py-1.5">物流时效</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-gray-100 bg-white">
                      {det.skus!.map((sku, idx) => (
                        <tr key={idx}>
                          <td className="px-2 py-1 font-mono">{String(sku.skuId ?? '-')}</td>
                          <td className="px-2 py-1 font-mono text-gray-500">
                            {String(sku.propPath ?? '-')}
                          </td>
                          <td className="px-2 py-1 text-gray-900">{String(sku.price ?? '-')}</td>
                          <td className="px-2 py-1 text-gray-500">
                            {String(sku.origin_price ?? sku.sub_price ?? '-')}
                          </td>
                          <td className="px-2 py-1">
                            {String(sku.quantity_text ?? sku.quantity ?? '-')}
                          </td>
                          <td className="px-2 py-1 text-gray-600">
                            {String(sku.logistics_time ?? '-')}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Section>
            )}

            {((det.props?.length ?? 0) > 0 || (det.group_props?.length ?? 0) > 0) && (
              <Section title="商品属性 / 参数">
                <div className="grid grid-cols-2 gap-2 text-xs">
                  {[...(det.props || []), ...(det.group_props || [])].map((p, i) => (
                    <div key={i} className="p-2 bg-gray-50 rounded border border-gray-100">
                      <span className="text-gray-500">{p.name}: </span>
                      <span className="text-gray-900">{(p.values || []).join(', ')}</span>
                    </div>
                  ))}
                </div>
              </Section>
            )}

            {(det.desc?.images?.length ?? 0) > 0 && (
              <Section title={`详情描述图 (${det.desc!.images!.length})`}>
                <div className="flex gap-2 overflow-x-auto pb-1">
                  {det.desc!.images!.map((src, i) => (
                    <img
                      key={i}
                      src={src}
                      alt={`desc-${i}`}
                      className="h-24 w-auto object-contain rounded border border-gray-200 bg-white shrink-0"
                    />
                  ))}
                </div>
              </Section>
            )}

            <CollectedExtraFieldsSection detail={det} />
          </>
        )}

        {tab === 'publish' && (
          <div className="space-y-4">
            <Section title="1. 选择发布目标店铺">
              {taobaoStores.length === 0 ? (
                <div className="text-xs text-amber-700 bg-amber-50 p-3 rounded border border-amber-200">
                  没有配置淘宝/天猫店铺，请先在店铺设置中添加淘宝或天猫店铺。
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {taobaoStores.map(st => {
                    const checked = pickedStoreIds.includes(st.id)
                    const prev = storePublishStatusSummary(publishedStores, st.id)
                    const prevBadge = prev ? publishStatusBadge(prev.status) : null
                    return (
                      <label
                        key={st.id}
                        className={`flex items-center justify-between gap-2 p-2.5 rounded-lg border cursor-pointer text-xs ${
                          checked
                            ? 'bg-indigo-50/70 border-indigo-400'
                            : 'bg-white border-gray-200 hover:bg-gray-50'
                        }`}
                      >
                        <span className="flex items-center gap-2 min-w-0">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleStorePick(st.id)}
                          />
                          <span className="font-medium text-gray-900 truncate">{st.name}</span>
                        </span>
                        {prevBadge ? (
                          <span className={`px-1.5 py-0.5 rounded border text-[11px] shrink-0 ${prevBadge.cls}`}>
                            {prevBadge.label}
                            {prev?.target_item_id ? ` #${prev.target_item_id}` : ''}
                          </span>
                        ) : (
                          <span className="text-gray-400 shrink-0">未发布</span>
                        )}
                      </label>
                    )
                  })}
                </div>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-4 gap-3 mt-3 text-xs">
                <div>
                  <label className="block text-gray-500 mb-1">发布通道</label>
                  <select
                    aria-label="发布通道"
                    value={publishChannel}
                    onChange={e =>
                      setPublishChannel(
                        e.target.value as 'local' | 'duotao' | 'cloud' | 'xwb',
                      )
                    }
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  >
                    <option value="local">本地千牛提交 (默认)</option>
                    <option value="duotao">店淘通道2 (页面 X5)</option>
                    <option value="xwb">{t('publishListing.channelXwb')}</option>
                    <option value="cloud">厂商云中转</option>
                  </select>
                </div>
                <div>
                  <label className="block text-gray-500 mb-1">目标平台</label>
                  <select
                    value={targetPlatform}
                    onChange={e => {
                      const platform = e.target.value as 'taobao' | 'tmall'
                      setTargetPlatform(platform)
                      setEndpointMode(platform === 'taobao' ? 'v2' : 'tmall')
                    }}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  >
                    <option value="taobao">淘宝 (item.upload.taobao.com)</option>
                    <option value="tmall">天猫 (sell.publish.tmall.com)</option>
                  </select>
                </div>
                <div>
                  <label className="block text-gray-500 mb-1">提交端点模式</label>
                  <select
                    value={endpointMode}
                    onChange={e => setEndpointMode(e.target.value)}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  >
                    {targetPlatform === 'taobao' ? (
                      <>
                        <option value="v2">淘宝 v2 (sell/v2/submit.htm)</option>
                        <option value="spuBased">淘宝 SPU (sell/spuBased/submit.htm)</option>
                      </>
                    ) : (
                      <>
                        <option value="tmall">天猫 (tmall/submit.htm)</option>
                        <option value="tmall_standard">天猫标准 (tmall/standard/submit.htm)</option>
                      </>
                    )}
                  </select>
                </div>
                <label className="flex items-center gap-2 pt-5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={autoSolveSlider}
                    onChange={e => setAutoSolveSlider(e.target.checked)}
                  />
                  <span>遇滑块风控时尝试自动求解 (x5sec)</span>
                </label>
              </div>
              {publishChannel === 'cloud' && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3 text-xs">
                  <div>
                    <label className="block text-gray-500 mb-1">
                      中转地址 (VIBE_RELAY_BASE)
                    </label>
                    <input
                      value={relayBase}
                      onChange={e => setRelayBase(e.target.value)}
                      placeholder="https://relay.example.com"
                      className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                    />
                  </div>
                  <div>
                    <label className="block text-gray-500 mb-1">
                      中转会话 session (VIBE_RELAY_SESSION)
                    </label>
                    <input
                      type="password"
                      value={relaySession}
                      onChange={e => setRelaySession(e.target.value)}
                      placeholder="留空则读服务端环境变量"
                      className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                    />
                  </div>
                  <div className="sm:col-span-2 flex flex-wrap items-center gap-2 text-[11px] text-amber-700">
                    <span>
                      地址与 session 都为空时读取服务端 VIBE_RELAY_*；默认预设 sh-api.178pay.net 的 /submit/* 实测已 404 失效。
                      中转请求体字段名尚未逆向确认。
                    </span>
                    <button
                      type="button"
                      disabled={cloudRefreshBusy}
                      onClick={() => void refreshCloudRelayHosts()}
                      className="px-2 py-1 rounded border border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100 disabled:opacity-50"
                    >
                      {t('publishListing.cloudRefreshHosts')}
                    </button>
                    {cloudRefreshNote && <span>{cloudRefreshNote}</span>}
                  </div>
                </div>
              )}
              {publishChannel === 'xwb' && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3 text-xs">
                  <div>
                    <label className="block text-gray-500 mb-1">
                      {t('publishListing.xwbBaseLabel')}
                    </label>
                    <input
                      aria-label={t('publishListing.xwbBaseLabel')}
                      value={xwbBase}
                      onChange={e => setXwbBase(e.target.value)}
                      placeholder="http://c-topapi.xiaoweibao.net"
                      className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                    />
                  </div>
                  <div>
                    <label className="block text-gray-500 mb-1">
                      {t('publishListing.xwbStoreLabel')}
                    </label>
                    <input
                      aria-label={t('publishListing.xwbStoreLabel')}
                      value={xwbStoreName}
                      onChange={e => setXwbStoreName(e.target.value)}
                      placeholder="留空默认当前店铺名"
                      className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                    />
                  </div>
                  <div className="sm:col-span-2 flex flex-wrap items-center gap-3">
                    <button
                      type="button"
                      disabled={xwbStatusBusy || pickedStoreIds.length === 0}
                      onClick={() => void checkXwbStatus()}
                      className="px-3 py-1.5 rounded border border-gray-300 bg-white hover:bg-gray-50 disabled:opacity-50"
                    >
                      {t(xwbStatusBusy ? 'publishListing.xwbChecking' : 'publishListing.xwbCheckAction')}
                    </button>
                    <label className="flex items-center gap-1.5 cursor-pointer text-gray-600">
                      <input
                        type="checkbox"
                        checked={xwbCheckCookie}
                        onChange={e => setXwbCheckCookie(e.target.checked)}
                      />
                      <span>{t('publishListing.xwbCookieCheck')}</span>
                    </label>
                  </div>
                  {xwbStatusResult && (
                    <div className="sm:col-span-2 p-2 rounded border border-gray-200 bg-gray-50 text-[11px] space-y-1">
                      <div>
                        厂商店铺 <span className="font-medium">{xwbStatusResult.vendor_store_name}</span>{' '}
                        · GetPublishCount: {String(xwbStatusResult.publish_count ?? '—')}{' '}
                        · {xwbStatusResult.count_result.ok ? '查询成功' : `失败 (${xwbStatusResult.count_result.message})`}
                      </div>
                      {xwbStatusResult.cookie_check && (
                        <div>
                          Cookie 连通检测: {xwbStatusResult.cookie_check.ok ? '正常' : xwbStatusResult.cookie_check.message}
                        </div>
                      )}
                    </div>
                  )}
                  <p className="sm:col-span-2 text-[11px] text-amber-700">
                    厂商 json 商品体字段名未逆向确认；带 str 加密参数的图片上传/属性/删品接口因密钥未破解会拒绝提交。
                  </p>
                </div>
              )}
            </Section>

            <WarehousePublishPanelView controller={warehouse} />

            {isLocalChannel && (
              <>
                <Section title={t('publishListing.title')}>
                  <div className="space-y-3 text-xs">
                    <button
                      type="button"
                      disabled={listingBusy || publishBusy || pickedStoreIds.length === 0}
                      className="px-3 py-1.5 rounded border border-gray-300 disabled:opacity-50"
                      onClick={() => void loadListingOptions()}
                    >
                      {t(listingBusy ? 'publishListing.reading' : 'publishListing.read')}
                    </button>
                    {optionsContext === listingContext && selectedStores.map(store => (
                      optionsByStore[store.id] && (
                        <fieldset key={store.id} className="p-2 space-y-2 border rounded">
                          <legend>{store.name}</legend>
                          <PublishListingSettings
                            options={optionsByStore[store.id]}
                            onCategory={category => {
                              if (category.leaf === false) {
                                setCategoryParent(category.id)
                                void loadListingOptions(category.id)
                              } else {
                                setOverrides(previous => ({ ...previous, cateId: category.id }))
                              }
                            }}
                            selection={listingByStore[store.id] || {}}
                            mapping={skuMappingByStore[store.id] || {}}
                            onChoice={(field, value) => setListingByStore(previous => {
                              const choices = { ...previous[store.id] }
                              if (value === '') delete choices[field]
                              else {
                                choices[field] = value
                                if (field === 'shelf_status') delete choices.shelf_time
                                if (field === 'shelf_time') delete choices.shelf_status
                              }
                              return { ...previous, [store.id]: choices }
                            })}
                            onMap={(pid, key, value) => setSkuMappingByStore(previous => {
                              const mapping = { ...previous[store.id] }
                              const props = key === 'pid' ? {} : { ...mapping[pid] }
                              if (value) props[key] = value
                              else delete props[key]
                              mapping[pid] = props
                              return { ...previous, [store.id]: mapping }
                            })}
                          />
                        </fieldset>
                      )
                    ))}
                  </div>
                </Section>
                <Section title={t('publishListing.images')}>
                  <PublishImageSettings
                    settings={releaseImages}
                    onChange={setReleaseImages}
                    hasVertical={Boolean(det.images_3_4?.length)}
                  />
                </Section>
              </>
            )}

            <Section title="2. 编辑五段发布字段（baseInfo / editWeight mm+kg）">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                <div>
                  <label className="block text-gray-500 mb-1">商品标题 (baseInfo.title)</label>
                  <input
                    value={overrides.title}
                    onChange={e => setOverrides({ ...overrides, title: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  />
                </div>
                <div>
                  <label className="block text-gray-500 mb-1">短标题 (baseInfo.shortTitle)</label>
                  <input
                    value={overrides.shortTitle}
                    onChange={e => setOverrides({ ...overrides, shortTitle: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  />
                </div>
                <div>
                  <label className="block text-gray-500 mb-1">关键词 (notes → keywords)</label>
                  <input
                    value={overrides.notes}
                    onChange={e => setOverrides({ ...overrides, notes: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  />
                </div>
                <div>
                  <label className="block text-gray-500 mb-1">货号 (baseInfo.huoHao)</label>
                  <input
                    value={overrides.huoHao}
                    onChange={e => setOverrides({ ...overrides, huoHao: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  />
                </div>
                <div>
                  <label className="block text-gray-500 mb-1">类目 ID (baseInfo.cateId)</label>
                  <input
                    value={overrides.cateId}
                    onChange={e => setOverrides({ ...overrides, cateId: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  />
                </div>
                <div>
                  <label className="block text-gray-500 mb-1">店铺分类 (shopCateName)</label>
                  <input
                    value={overrides.shopCateName}
                    onChange={e => setOverrides({ ...overrides, shopCateName: e.target.value })}
                    className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
                  />
                </div>
              </div>
              <div className="grid grid-cols-4 gap-2 mt-3 text-xs">
                {(
                  [
                    ['long', '长 (mm)'],
                    ['width', '宽 (mm)'],
                    ['height', '高 (mm)'],
                    ['weight', '重量 (kg)'],
                  ] as const
                ).map(([field, label]) => (
                  <div key={field}>
                    <label className="block text-gray-500 mb-1">{label}</label>
                    <input
                      type="number"
                      value={overrides.editWeight[field]}
                      onChange={e =>
                        setOverrides({
                          ...overrides,
                          editWeight: { ...overrides.editWeight, [field]: e.target.value },
                        })
                      }
                      className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
                    />
                  </div>
                ))}
              </div>
            </Section>

            <Section title="3. 过滤与修补规则（filter* + Fix*）">
              <PublishFilterSettings
                value={publishFilters}
                onChange={setPublishFilters}
              />
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs mt-3 pt-3 border-t border-gray-200">
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={taobaoNoBrand}
                    onChange={e => setTaobaoNoBrand(e.target.checked)}
                  />
                  <span>强制设无品牌 (taobaoNoBrand)</span>
                </label>
                <label className="space-y-1">
                  <span>标题前缀</span>
                  <input
                    aria-label="标题前缀"
                    value={titlePrefix}
                    onChange={e => setTitlePrefix(e.target.value)}
                    className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
                  />
                </label>
                <label className="space-y-1">
                  <span>标题后缀</span>
                  <input
                    aria-label="标题后缀"
                    value={titleSuffix}
                    onChange={e => setTitleSuffix(e.target.value)}
                    className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
                  />
                </label>
              </div>
            </Section>

            {publishError && (
              <div className="p-3 text-xs bg-rose-50 border border-rose-200 text-rose-800 rounded-lg">
                {publishError}
              </div>
            )}

            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void runPreview()}
                disabled={previewBusy || publishBusy}
                className="px-4 py-2 text-xs font-medium bg-white border border-gray-300 text-gray-800 rounded-lg hover:bg-gray-50 disabled:opacity-50"
              >
                {previewBusy ? '预检生成中…' : '预检 & 预览五段 Payload'}
              </button>
              <button
                type="button"
                onClick={() => void runPublish()}
                disabled={publishBusy || previewBusy || listingBusy || pickedStoreIds.length === 0}
                className="px-4 py-2 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
              >
                {publishBusy ? '正在提交发布…' : `提交发布到选中的 ${pickedStoreIds.length} 家店铺`}
              </button>
            </div>

            {previewData && (
              <Section title="预检结果与五段 Payload 预览">
                <div className="text-xs space-y-2">
                  <div className="flex items-center gap-2">
                    <span
                      className={`px-2 py-0.5 rounded font-medium ${
                        previewData.passed_filters
                          ? 'bg-emerald-100 text-emerald-800'
                          : 'bg-rose-100 text-rose-800'
                      }`}
                    >
                      {previewData.passed_filters ? '过滤规则通过' : '被过滤拦截'}
                    </span>
                    <span className="text-gray-500">
                      已应用修补: {previewData.applied_fixes.length} 项
                    </span>
                  </div>
                  {previewData.filter_reasons.length > 0 && (
                    <div className="text-rose-700 bg-rose-50 p-2 rounded">
                      {previewData.filter_reasons.join('；')}
                    </div>
                  )}
                  {previewData.fix_warnings.length > 0 && (
                    <div className="text-amber-700 bg-amber-50 p-2 rounded">
                      {previewData.fix_warnings.join('；')}
                    </div>
                  )}
                  <PublishShelfStatus listing={previewData.payload?.listing} />
                  <pre className="text-[11px] bg-gray-900 text-gray-100 p-3 rounded max-h-64 overflow-auto">
                    {JSON.stringify(previewData.payload, null, 2)}
                  </pre>
                </div>
              </Section>
            )}

            {execResults && (
              <Section title="本次发布执行结果">
                <div className="space-y-2 text-xs">
                  {execResults.map(r => {
                    const badge = publishStatusBadge(r.status, r.endpoint_mode)
                    return (
                      <div
                        key={r.id}
                        className="p-2.5 bg-white border border-gray-200 rounded flex items-center justify-between gap-3"
                      >
                        <div>
                          <div className="font-medium text-gray-900">
                            {r.store_name}{' '}
                            <span className={`ml-1 px-1.5 py-0.5 rounded border ${badge.cls}`}>
                              {badge.label}
                            </span>
                            {r.target_item_id && (
                              <span className="ml-2 font-mono text-emerald-700">
                                新商品 ID: {r.target_item_id}
                              </span>
                            )}
                          </div>
                          <PublishSourceLink url={r.source_url} />
                          <PublishShelfStatus listing={r.payload?.listing} />
                          {r.error && <div className="text-rose-700 mt-1">{r.error}</div>}
                          {receiptCheckButtons(r)}
                        </div>
                        <span className="text-gray-400 shrink-0">{formatShortTime(r.updated_at)}</span>
                      </div>
                    )
                  })}
                </div>
              </Section>
            )}

            {isLocalChannel && optionsContext === listingContext && pickedStoreIds.some(id => optionsByStore[id]?.category_id) && (
              <Section title="店铺类目默认值">
                <button
                  type="button"
                  disabled={defaultsBusy || publishBusy}
                  onClick={() => void loadCatPropDefaults()}
                  className="px-2.5 py-1.5 border rounded text-xs hover:bg-gray-50 disabled:opacity-50"
                >
                  查看已保存的默认值
                </button>
                {savedDefaults?.context === listingContext && (
                  <div className="mt-2 space-y-2 text-xs">
                    {selectedStores.filter(store => store.id in savedDefaults.props).map(store => (
                      <div key={store.id} className="rounded border p-2">
                        <p className="font-medium">{store.name}</p>
                        {Object.entries(savedDefaults.props[store.id]).map(([name, value]) => (
                          <div key={name} className="flex items-center justify-between gap-2 py-1">
                            <span>{name} · {Array.isArray(value) ? value.join('、') : value}</span>
                            <button
                              type="button"
                              aria-label={`移除默认值 ${name}`}
                              disabled={defaultsBusy || publishBusy}
                              onClick={() => void removeCatPropDefault(store.id, name)}
                              className="text-rose-700 hover:underline disabled:opacity-50"
                            >
                              移除
                            </button>
                          </div>
                        ))}
                        {Object.keys(savedDefaults.props[store.id]).length === 0 && <p className="text-gray-500">暂无默认值</p>}
                      </div>
                    ))}
                  </div>
                )}
              </Section>
            )}

            {isLocalChannel && activeCatProps && optionsContext === listingContext && pickedStoreIds.some(id => missingCatProps[id]?.length) && (
              <Section title="待补充的类目属性">
                <div className="space-y-3 text-xs">
                  <p className="text-gray-600">请核对目标类目的选项。填写后可以仅用于本次发布，也可以保存给同店同类目缺少该属性的商品。</p>
                  {Object.entries(missingCatProps).filter(([id]) => pickedStoreIds.includes(id)).map(([storeId, props]) => (
                    <div key={storeId} className="p-2.5 bg-white border border-amber-200 rounded space-y-2">
                      <div className="font-medium text-gray-900">
                        {execResults?.find(r => r.store_id === storeId)?.store_name || storeId}
                      </div>
                      {props.map(prop => (
                        <label key={prop.name} className="flex items-center gap-2">
                          <span className="w-40 shrink-0 text-gray-700" title={prop.field}>
                            {prop.label}
                          </span>
                          {prop.reason === 'platform_locked' ? (
                            <span className="text-amber-700">平台锁定，请在目标店铺核对该属性</span>
                          ) : prop.options.length > 0 ? (
                            <select
                              aria-label={prop.label}
                              multiple={prop.multiple}
                              className="border border-gray-300 rounded px-2 py-1 bg-white"
                              value={catPropValues[storeId]?.[prop.name] ?? (prop.multiple ? [] : '')}
                              onChange={event => setCatChoice(storeId, prop.name, prop.multiple
                                ? Array.from(event.currentTarget.selectedOptions, option => option.value)
                                : event.currentTarget.value)}
                            >
                              {!prop.multiple && <option value="">请选择</option>}
                              {prop.options.map(option => (
                                <option key={String(option.value)} value={option.text}>
                                  {option.text}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <input
                              aria-label={prop.label}
                              className="border border-gray-300 rounded px-2 py-1 flex-1"
                              placeholder={prop.multiple ? '多个值用、或逗号分隔' : '填写属性值'}
                              value={catPropValues[storeId]?.[prop.name] ?? ''}
                              onChange={event => setCatChoice(storeId, prop.name, prop.multiple
                                ? event.currentTarget.value.split(/[、,，;；]/) : event.currentTarget.value)}
                            />
                          )}
                        </label>
                      ))}
                    </div>
                  ))}
                  <div className="flex items-center gap-2 flex-wrap">
                    <button
                      type="button"
                      disabled={publishBusy}
                      onClick={() => void runPublish(pickedStoreIds.filter(id => missingCatProps[id]?.length))}
                      className="px-3 py-1.5 rounded bg-amber-600 text-white disabled:opacity-50"
                    >
                      填好了，重试发布
                    </button>
                    <button
                      type="button"
                      disabled={publishBusy}
                      onClick={saveCatPropDefaults}
                      className="px-3 py-1.5 rounded bg-gray-700 text-white disabled:opacity-50"
                    >
                      保存为该店该类目默认值
                    </button>
                    {catPropSaved && (
                      <span className="text-emerald-700">{catPropSaved}</span>
                    )}
                  </div>
                </div>
              </Section>
            )}
          </div>
        )}

        {tab === 'history' && (
          <Section title={`该链接的店铺发布记录 (${historyRecords.length})`}>
            {publishError && <p role="alert" className="text-xs text-rose-700">{publishError}</p>}
            {historyRecords.length === 0 ? (
              <div className="text-xs text-gray-400 py-4 text-center">
                暂无发布记录，切换到「发布到店铺」即可发起发布并落库记录。
              </div>
            ) : (
              <div className="space-y-2.5">
                {historyRecords.map(rec => {
                  const badge = publishStatusBadge(rec.status, rec.endpoint_mode)
                  return (
                    <div
                      key={rec.id}
                      className="p-3 bg-white border border-gray-200 rounded-lg text-xs space-y-1.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="font-semibold text-gray-900">{rec.store_name}</span>
                          <span className={`px-1.5 py-0.5 rounded border ${badge.cls}`}>
                            {badge.label}
                          </span>
                          <span className="text-gray-400">
                            {rec.target_platform} · {endpointModeLabel(rec.endpoint_mode)}
                          </span>
                          {rec.target_item_id && (
                            <span className="font-mono text-emerald-700">
                              新商品 ID: {rec.target_item_id}
                            </span>
                          )}
                        </div>
                        <span className="text-gray-400">{formatShortTime(rec.created_at)}</span>
                      </div>
                      <PublishSourceLink url={rec.source_url} />
                      <PublishShelfStatus listing={rec.payload?.listing} />
                      {rec.gate_code && (
                        <div className="text-amber-700">风控门禁: {rec.gate_code}</div>
                      )}
                      {rec.status === 'needs_desc_backfill' && rec.target_item_id && (
                        <button
                          type="button"
                          disabled={publishBusy}
                          onClick={() => resumeDescription(rec)}
                          className="px-2 py-1 rounded bg-amber-600 text-white disabled:opacity-50"
                        >
                          继续补详情
                        </button>
                      )}
                      {receiptCheckButtons(rec)}
                      {rec.error && (
                        <div
                          className={
                            rec.status === 'warehoused' || rec.status === 'already_warehoused'
                              ? 'text-emerald-700'
                              : rec.status === 'awaiting_verification'
                                ? 'text-amber-700'
                                : 'text-rose-700'
                          }
                        >
                          {rec.status === 'warehoused' || rec.status === 'already_warehoused'
                            ? '说明: '
                            : rec.status === 'awaiting_verification'
                              ? '提示: '
                              : '原因: '}
                          {rec.error}
                        </div>
                      )}
                      {(rec.filter_result?.reasons?.length ?? 0) > 0 && (
                        <div className="text-gray-600">
                          过滤命中: {rec.filter_result!.reasons!.join('；')}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </Section>
        )}
      </div>
    </div>
  )
}

function PublishSourceLink({ url }: { url: string }) {
  const { t } = useTranslation()
  if (!/^https?:\/\//i.test(url)) return null
  return (
    <div className="break-all text-indigo-700">
      {t('publishListing.source')}: <a href={url} target="_blank" rel="noreferrer" className="hover:underline">{url}</a>
    </div>
  )
}

function StoreSummaryPill({ summary }: { summary: PublishedStoreSummary }) {
  const badge = publishStatusBadge(summary.status)
  return (
    <span
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${badge.cls}`}
      title={summary.error || summary.published_at || summary.updated_at || ''}
    >
      <span className="font-medium">{summary.store_name}</span>
      <span>· {badge.label}</span>
      {summary.target_item_id && (
        <span className="font-mono text-[11px]">#{summary.target_item_id}</span>
      )}
    </span>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="bg-white border border-gray-200 rounded-lg p-3.5 space-y-2.5">
      <div className="text-xs font-semibold text-gray-700">{title}</div>
      {children}
    </div>
  )
}

function StatCard({ label, value }: { label: string; value: unknown }) {
  const text = value === null || value === undefined || value === '' ? '—' : String(value)
  return (
    <div className="p-2.5 bg-white border border-gray-200 rounded-lg">
      <div className="text-[11px] text-gray-500">{label}</div>
      <div className="text-xs font-medium text-gray-900 truncate mt-0.5" title={text}>
        {text}
      </div>
    </div>
  )
}
