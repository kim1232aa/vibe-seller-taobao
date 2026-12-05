import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { collectApi } from '../../api'
import type {
  CollectedItemDetail,
  CollectedItemSummary,
  CollectItemResponse,
  PublishedStoreSummary,
  Store,
} from '../../types'
import { CollectedItemDetailPanel } from './CollectedItemDetailPanel'
import { HumanTakeover } from './HumanTakeover'
import { collectItemWithTakeover, humanPage, retryTakeover, type CollectTakeoverBlock } from './humanTakeoverApi'
import { formatShortTime, platformBadge, publishStatusBadge } from './collectUiHelpers'

export interface CollectItemPaneProps {
  mode?: 'sidebar' | 'detail' | 'full'
  stores?: Store[]
  selectedStore?: Store | null
  canTakeOver?: boolean
  selectedRecordId?: string | null
  onSelectRecordId?: (id: string | null) => void
  refreshTick?: number
  onCollected?: (recordId: string) => void
  onRecordUpdated?: (recordId: string, publishedStores?: PublishedStoreSummary[]) => void
  onClose?: () => void
}

export function CollectItemPane({
  mode = 'full',
  stores = [],
  selectedStore = null,
  canTakeOver = true,
  selectedRecordId: controlledRecordId,
  onSelectRecordId,
  refreshTick = 0,
  onCollected,
  onRecordUpdated,
  onClose,
}: CollectItemPaneProps) {
  const { t } = useTranslation()
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [takeover, setTakeover] = useState<{
    storeId?: string
    block: CollectTakeoverBlock
  } | null>(null)
  const visibleTakeover = takeover?.storeId === selectedStore?.id ? takeover?.block : null
  const [records, setRecords] = useState<CollectedItemSummary[]>([])
  const [totalRecords, setTotalRecords] = useState(0)
  const [listLoading, setListLoading] = useState(false)
  const [searchQ, setSearchQ] = useState('')
  const [platformFilter, setPlatformFilter] = useState('all')

  const [internalRecordId, setInternalRecordId] = useState<string | null>(null)
  const activeRecordId =
    controlledRecordId !== undefined ? controlledRecordId : internalRecordId
  const setActiveRecordId = useCallback(
    (id: string | null) => {
      if (onSelectRecordId) onSelectRecordId(id)
      else setInternalRecordId(id)
    },
    [onSelectRecordId],
  )

  const [activeDetail, setActiveDetail] = useState<CollectedItemDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [refreshingId, setRefreshingId] = useState<string | null>(null)

  const loadList = useCallback(async () => {
    if (mode === 'detail') return
    setListLoading(true)
    try {
      const res = await collectApi.listRecords({
        q: searchQ.trim() || undefined,
        platform: platformFilter,
        limit: 50,
      })
      setRecords(res.items || [])
      setTotalRecords(res.total || 0)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setListLoading(false)
    }
  }, [mode, searchQ, platformFilter])

  useEffect(() => {
    void loadList()
  }, [loadList, refreshTick])

  const loadDetail = useCallback(
    async (recordId: string) => {
      if (mode === 'sidebar') return
      setDetailLoading(true)
      try {
        const res = await collectApi.getRecord(recordId)
        setActiveDetail(res)
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err))
      } finally {
        setDetailLoading(false)
      }
    },
    [mode],
  )

  useEffect(() => {
    if (mode === 'sidebar') return
    if (activeRecordId) {
      void loadDetail(activeRecordId)
    } else {
      setActiveDetail(null)
    }
  }, [activeRecordId, loadDetail, mode, refreshTick])

  const showCollection = async (
    res: CollectItemResponse | CollectTakeoverBlock,
    { clearInput = false, selectRecord = false, storeId = selectedStore?.id } = {},
  ) => {
    if (!('record_id' in res)) {
      setTakeover({ storeId, block: res })
      return
    }
    setTakeover(null)
    if (clearInput) setUrl('')
    if (selectRecord) setActiveRecordId(res.record_id)
    onCollected?.(res.record_id)
    await loadList()
    if (mode !== 'sidebar') await loadDetail(res.record_id)
  }

  const collectItem = canTakeOver ? collectItemWithTakeover : collectApi.collectItem

  const submitCollect = async (targetInput?: string) => {
    const raw = (targetInput ?? url).trim()
    if (!raw || busy) return
    setBusy(true)
    setError(null)
    setTakeover(null)
    try {
      const res = await collectItem({
        url: raw,
        store_id: selectedStore?.id,
      })
      await showCollection(res, { clearInput: !targetInput, selectRecord: true })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const handleRefreshRecord = async (rec: CollectedItemDetail) => {
    setRefreshingId(rec.id)
    setError(null)
    try {
      const res = await collectItem({
        url: rec.source_url || rec.canonical_url,
        item_id: rec.item_id,
        store_id: selectedStore?.id,
      })
      await showCollection(res)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setRefreshingId(null)
    }
  }

  const retryCollection = async (id: string) => {
    setBusy(true)
    setError(null)
    try {
      const res = await retryTakeover<CollectItemResponse | CollectTakeoverBlock>(id)
      await showCollection(res, { selectRecord: true })
    } finally {
      setBusy(false)
    }
  }

  const takeoverCard = visibleTakeover && (
    <HumanTakeover
      key={visibleTakeover.takeover_id}
      access={visibleTakeover}
      canTakeOver={canTakeOver}
      disabled={busy || Boolean(refreshingId)}
      openPage={humanPage}
      retry={retryCollection}
    />
  )

  const handleRecordUpdated = (
    recordId: string,
    publishedStores?: PublishedStoreSummary[],
  ) => {
    if (publishedStores && activeDetail && activeDetail.id === recordId) {
      setActiveDetail({ ...activeDetail, published_stores: publishedStores })
    }
    onRecordUpdated?.(recordId, publishedStores)
    void loadDetail(recordId)
    void loadList()
  }

  const renderSidebar = () => (
    <div className="flex flex-col h-full bg-white">
      <div className="p-3 border-b border-gray-200 space-y-2">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold text-gray-700">
            {t('collect.title', '采集商品')} ({totalRecords})
          </span>
        </div>
        <div className="flex gap-1.5">
          <input
            value={url}
            onChange={e => setUrl(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter') void submitCollect()
            }}
            placeholder={t(
              'collect.placeholder',
              '粘贴淘宝/天猫/1688/抖音链接或 ID',
            )}
            className="flex-1 min-w-0 px-2.5 py-1.5 text-xs bg-white border border-gray-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
            disabled={busy}
          />
          <button
            type="button"
            onClick={() => void submitCollect()}
            disabled={busy || !url.trim()}
            className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-md hover:bg-indigo-700 disabled:opacity-50 whitespace-nowrap"
          >
            {busy ? t('collect.collecting', '采集中…') : t('collect.start', '采集')}
          </button>
        </div>
        <div className="flex gap-1.5">
          <input
            value={searchQ}
            onChange={e => setSearchQ(e.target.value)}
            placeholder="搜索标题 / ID / 链接"
            className="flex-1 min-w-0 px-2 py-1 text-xs border border-gray-200 rounded bg-gray-50"
          />
          <select
            value={platformFilter}
            onChange={e => setPlatformFilter(e.target.value)}
            className="px-1.5 py-1 text-xs border border-gray-200 rounded bg-white"
          >
            <option value="all">全部平台</option>
            <option value="taobao">淘宝</option>
            <option value="tmall">天猫</option>
            <option value="1688">1688</option>
            <option value="douyin">抖音</option>
            <option value="jd">京东</option>
            <option value="kuaishou">快手</option>
          </select>
        </div>
        {takeoverCard}
        {error && (
          <div className="p-2 bg-red-50 border border-red-200 text-red-700 text-xs rounded">
            {error}
          </div>
        )}
      </div>

      <div className="flex-1 overflow-y-auto divide-y divide-gray-100">
        {listLoading && records.length === 0 ? (
          <div className="p-6 text-center text-xs text-gray-400">加载采集记录中…</div>
        ) : records.length === 0 ? (
          <div className="p-6 text-center text-xs text-gray-400">
            暂无采集记录。上方粘贴商品链接即可采集并保存记录。
          </div>
        ) : (
          records.map(rec => {
            const plat = platformBadge(rec.platform)
            const isSelected = activeRecordId === rec.id
            const thumb = rec.images?.[0] || rec.images_3_4?.[0]
            return (
              <button
                key={rec.id}
                type="button"
                onClick={() => setActiveRecordId(rec.id)}
                className={`w-full text-left p-3 hover:bg-gray-50 transition-colors ${
                  isSelected ? 'bg-indigo-50/70' : ''
                }`}
              >
                <div className="flex gap-2.5">
                  {thumb ? (
                    <img
                      src={thumb}
                      alt=""
                      className="w-11 h-11 rounded object-cover border border-gray-200 shrink-0 bg-white"
                    />
                  ) : (
                    <div className="w-11 h-11 rounded bg-gray-100 border border-gray-200 shrink-0 flex items-center justify-center text-[10px] text-gray-400">
                      无图
                    </div>
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium text-gray-900 line-clamp-2">
                      {rec.title || rec.item_id}
                    </div>
                    <div className="flex items-center gap-1.5 mt-1 text-[11px] text-gray-500">
                      <span className={`px-1 py-0.2 rounded text-[10px] ${plat.cls}`}>
                        {plat.label}
                      </span>
                      <span className="font-mono">{rec.item_id}</span>
                      {rec.price && <span className="text-rose-600">¥{rec.price}</span>}
                      <span>· {rec.sku_count} SKU</span>
                    </div>
                    <div className="flex items-center gap-1 flex-wrap mt-1">
                      {rec.published_stores.length === 0 ? (
                        <span className="text-[10px] text-gray-400">未发布</span>
                      ) : (
                        rec.published_stores.map(ps => {
                          const sb = publishStatusBadge(ps.status)
                          return (
                            <span
                              key={ps.record_id}
                              className={`text-[10px] px-1.5 py-0.2 rounded border ${sb.cls}`}
                              title={ps.error || ps.published_at || ps.updated_at || ''}
                            >
                              {ps.store_name}: {sb.label}
                            </span>
                          )
                        })
                      )}
                      <span className="ml-auto text-[10px] text-gray-400">
                        {formatShortTime(rec.collected_at)}
                      </span>
                    </div>
                  </div>
                </div>
              </button>
            )
          })
        )}
      </div>
    </div>
  )

  const renderDetail = () => {
    if (detailLoading && !activeDetail) {
      return (
        <div className="flex-1 flex items-center justify-center text-sm text-gray-400">
          正在加载采集记录详情…
        </div>
      )
    }
    if (activeDetail) {
      return (
        <>
          {mode === 'detail' && takeoverCard && <div className="p-3">{takeoverCard}</div>}
          <CollectedItemDetailPanel
            record={activeDetail}
            stores={stores}
            selectedStore={selectedStore}
            refreshing={refreshingId === activeDetail.id}
            onRefreshCollect={handleRefreshRecord}
            onRecordUpdated={handleRecordUpdated}
            onClose={onClose}
          />
        </>
      )
    }
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-8 text-center space-y-4">
        <div className="max-w-lg w-full bg-white border border-gray-200 rounded-xl p-6 space-y-4 shadow-sm">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold text-gray-900">
              {t('collect.title', '采集商品与店铺发布')}
            </h2>
            {onClose && (
              <button
                type="button"
                onClick={onClose}
                className="text-gray-400 hover:text-gray-700 text-sm"
              >
                ✕
              </button>
            )}
          </div>
          <p className="text-xs text-gray-500 text-left">
            支持淘宝 / 天猫 / 1688 / 抖音链接或商品 ID。采集后自动保存全量记录（SKU、属性、主图、描述），可在左侧选择记录并直接发布到指定店铺，查看每个店铺的发布状态。
          </p>
          <div className="flex gap-2">
            <input
              value={url}
              onChange={e => setUrl(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter') void submitCollect()
              }}
              placeholder={t(
                'collect.placeholder',
                '粘贴商品链接或商品 ID，如 https://item.taobao.com/item.htm?id=...',
              )}
              className="flex-1 px-3 py-2 text-sm bg-white border border-gray-300 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500"
              disabled={busy}
            />
            <button
              type="button"
              onClick={() => void submitCollect()}
              disabled={busy || !url.trim()}
              className="px-4 py-2 text-sm font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50 whitespace-nowrap"
            >
              {busy ? t('collect.collecting', '采集中…') : t('collect.start', '开始采集')}
            </button>
          </div>
          {mode === 'detail' && takeoverCard}
          {error && (
            <div className="p-2.5 bg-red-50 border border-red-200 text-red-700 text-xs rounded text-left">
              {error}
            </div>
          )}
        </div>
      </div>
    )
  }

  if (mode === 'sidebar') return renderSidebar()
  if (mode === 'detail') return renderDetail()

  return (
    <div className="flex h-full min-h-0">
      <div className="w-80 border-r border-gray-200 min-h-0 flex flex-col">
        {renderSidebar()}
      </div>
      <div className="flex-1 min-w-0 min-h-0 flex flex-col bg-gray-50">
        {renderDetail()}
      </div>
    </div>
  )
}
