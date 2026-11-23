import { useState, useEffect, useCallback, useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { main34Api } from '../api'
import type {
  Store,
  Main34Item,
  Main34Counts,
} from '../types'

export interface MainImageWorkbenchProps {
  store: Store
  onOpenTask?: (taskId: string) => void
  className?: string
}

function formatDate(dateStr?: string | null): string {
  if (!dateStr) return '--'
  const d = new Date(dateStr)
  if (isNaN(d.getTime())) return '--'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}.${pad(d.getMonth() + 1)}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function MainImageWorkbench({
  store,
  onOpenTask,
  className = '',
}: MainImageWorkbenchProps) {
  const { t } = useTranslation()

  const [items, setItems] = useState<Main34Item[]>([])
  const [counts, setCounts] = useState<Main34Counts>({
    missing: 0,
    generating: 0,
    ai_rejected: 0,
    pending_human: 0,
    pending_writeback: 0,
    readback_failed: 0,
    completed: 0,
  })
  const [loading, setLoading] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())

  // Dialog/Panel states
  const [reviewItem, setReviewItem] = useState<Main34Item | null>(null)
  const [evidenceItem, setEvidenceItem] = useState<Main34Item | null>(null)
  const [reasonItem, setReasonItem] = useState<Main34Item | null>(null)
  const [actionLoading, setActionLoading] = useState<Record<string, boolean>>({})

  // Human review modal state
  const [humanChecks, setHumanChecks] = useState({
    check1: false,
    check2: false,
    check3: false,
  })
  const [rejectNote, setRejectNote] = useState('')
  const [submittingReview, setSubmittingReview] = useState(false)

  const loadData = useCallback(async (filter?: string, query?: string) => {
    try {
      setLoading(true)
      const targetFilter = filter !== undefined ? filter : statusFilter
      const targetQuery = query !== undefined ? query : searchQuery
      const res = await main34Api.getItems(store.id, {
        status: targetFilter !== 'all' ? targetFilter : undefined,
        q: targetQuery || undefined,
      })
      if (res) {
        if (Array.isArray(res.items)) {
          setItems(res.items)
        }
        if (res.counts) {
          setCounts(res.counts)
        }
      }
    } catch (err) {
      console.error('Failed to load 3:4 workbench data:', err)
    } finally {
      setLoading(false)
    }
  }, [store.id, statusFilter, searchQuery])

  useEffect(() => {
    loadData(statusFilter, searchQuery)
  }, [loadData, statusFilter, searchQuery])

  const handleScan = async () => {
    try {
      setScanning(true)
      await main34Api.scan(store.id)
      await loadData()
    } catch (err) {
      console.error('Failed to scan store images:', err)
    } finally {
      setScanning(false)
    }
  }

  const handleGenerate = async (item: Main34Item) => {
    try {
      setActionLoading(prev => ({ ...prev, [item.id]: true }))
      await main34Api.generateCandidate(store.id, item.item_id)
      await loadData()
    } catch (err) {
      console.error('Failed to generate candidate:', err)
    } finally {
      setActionLoading(prev => ({ ...prev, [item.id]: false }))
    }
  }

  const handleBatchGenerate = async () => {
    if (selectedIds.size === 0) return
    try {
      setLoading(true)
      await main34Api.batchGenerate(store.id, Array.from(selectedIds))
      setSelectedIds(new Set())
      await loadData()
    } catch (err) {
      console.error('Failed to batch generate:', err)
    } finally {
      setLoading(false)
    }
  }

  const handleWriteback = async (item: Main34Item) => {
    const candidate = item.current_candidate || item.candidates?.[0]
    if (!candidate) return
    try {
      setActionLoading(prev => ({ ...prev, [item.id]: true }))
      await main34Api.writeback(store.id, candidate.id)
      await loadData()
    } catch (err) {
      console.error('Failed to write back to Qianniu:', err)
    } finally {
      setActionLoading(prev => ({ ...prev, [item.id]: false }))
    }
  }

  const handleReadback = async (item: Main34Item) => {
    const writebackId = item.latest_writeback?.id || item.current_candidate?.id || item.id
    try {
      setActionLoading(prev => ({ ...prev, [item.id]: true }))
      await main34Api.readback(store.id, writebackId)
      await loadData()
    } catch (err) {
      console.error('Failed to readback from Qianniu:', err)
    } finally {
      setActionLoading(prev => ({ ...prev, [item.id]: false }))
    }
  }

  const openReviewPanel = (item: Main34Item) => {
    setReviewItem(item)
    setHumanChecks({ check1: false, check2: false, check3: false })
    setRejectNote('')
  }

  const submitHumanDecision = async (action: 'approve' | 'reject') => {
    if (!reviewItem) return
    const candidate = reviewItem.current_candidate || reviewItem.candidates?.[0]
    if (!candidate) return
    try {
      setSubmittingReview(true)
      await main34Api.submitHumanReview(store.id, candidate.id, {
        action,
        note: rejectNote || undefined,
      })
      setReviewItem(null)
      await loadData()
    } catch (err) {
      console.error('Failed to submit human review:', err)
    } finally {
      setSubmittingReview(false)
    }
  }

  const toggleSelectAll = () => {
    if (selectedIds.size === items.length && items.length > 0) {
      setSelectedIds(new Set())
    } else {
      setSelectedIds(new Set(items.map(i => i.id)))
    }
  }

  const toggleSelectItem = (id: string) => {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const statCards = [
    { key: 'missing', label: t('mainImageWorkbench.stats.missing', '缺 3:4'), count: counts.missing, color: 'text-amber-600 bg-amber-50 border-amber-200' },
    { key: 'generating', label: t('mainImageWorkbench.stats.generating', '生成中'), count: counts.generating, color: 'text-blue-600 bg-blue-50 border-blue-200' },
    { key: 'ai_rejected', label: t('mainImageWorkbench.stats.ai_rejected', 'AI 驳回'), count: counts.ai_rejected, color: 'text-rose-600 bg-rose-50 border-rose-200' },
    { key: 'pending_human', label: t('mainImageWorkbench.stats.pending_human', '待人工看图'), count: counts.pending_human, color: 'text-purple-600 bg-purple-50 border-purple-200' },
    { key: 'pending_writeback', label: t('mainImageWorkbench.stats.pending_writeback', '待补图'), count: counts.pending_writeback, color: 'text-orange-600 bg-orange-50 border-orange-200' },
    { key: 'readback_failed', label: t('mainImageWorkbench.stats.readback_failed', '回读失败'), count: counts.readback_failed, color: 'text-red-700 bg-red-50 border-red-200' },
  ]

  const filterButtons = [
    { key: 'all', label: t('mainImageWorkbench.filters.all', '全部') },
    { key: 'missing', label: t('mainImageWorkbench.filters.missing', '缺 3:4') },
    { key: 'ai_rejected', label: t('mainImageWorkbench.filters.ai_rejected', 'AI 驳回') },
    { key: 'pending_human', label: t('mainImageWorkbench.filters.pending_human', '待人工看图') },
    { key: 'pending_writeback', label: t('mainImageWorkbench.filters.pending_writeback', '待补图') },
    { key: 'completed', label: t('mainImageWorkbench.filters.completed', '已完成') },
    { key: 'readback_failed', label: t('mainImageWorkbench.filters.failed', '失败') },
  ]

  const lastScannedText = useMemo(() => {
    const itemScan = items.find(i => i.last_scanned_at)?.last_scanned_at
    if (itemScan) return formatDate(itemScan)
    return formatDate(store.updated_at)
  }, [items, store.updated_at])

  const renderStatusBadge = (item: Main34Item) => {
    const isHumanRequired = item.latest_writeback?.status === 'HUMAN_REQUIRED'
    switch (item.status) {
      case 'missing':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-amber-100 text-amber-800">{t('mainImageWorkbench.status.missing', '缺 3:4')}</span>
      case 'generating':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800 animate-pulse">{t('mainImageWorkbench.status.generating', '生成中')}</span>
      case 'ai_reviewing':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-indigo-100 text-indigo-800">{t('mainImageWorkbench.status.ai_reviewing', 'AI 审核中')}</span>
      case 'ai_rejected':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-rose-100 text-rose-800">{t('mainImageWorkbench.status.ai_rejected', 'AI 驳回')}</span>
      case 'pending_human':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-purple-100 text-purple-800">{t('mainImageWorkbench.status.pending_human', '待人工看图')}</span>
      case 'human_rejected':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-rose-100 text-rose-800">{t('mainImageWorkbench.status.human_rejected', '人工退回')}</span>
      case 'pending_writeback':
        return (
          <div className="flex flex-col gap-0.5">
            <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-orange-100 text-orange-800">{t('mainImageWorkbench.status.pending_writeback', '待补图')}</span>
            {isHumanRequired && (
              <span data-testid="human-required-badge" className="px-1.5 py-0.2 rounded text-[10px] bg-red-100 text-red-700 font-normal">
                {t('mainImageWorkbench.honest.humanRequiredTitle', '需要人工补图')}
              </span>
            )}
          </div>
        )
      case 'writing_back':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800">{t('mainImageWorkbench.status.writing_back', '补图中')}</span>
      case 'staged_pending_publish':
      case 'pending_publish':
      case 'PENDING_PUBLISH':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-cyan-100 text-cyan-800">{t('mainImageWorkbench.status.staged_pending_publish', '已落位（未发布，刷新即丢）')}</span>
      case 'reading_back':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-indigo-100 text-indigo-800">{t('mainImageWorkbench.status.reading_back', '回读中')}</span>
      case 'completed':
      case 'published':
      case 'PUBLISHED':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-green-100 text-green-800">{t('mainImageWorkbench.status.completed', '已发布生效')}</span>
      case 'readback_failed':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-red-100 text-red-800">{t('mainImageWorkbench.status.readback_failed', '回读失败')}</span>
      default:
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">{item.status}</span>
    }
  }

  const renderActionButtons = (item: Main34Item) => {
    const isBusy = actionLoading[item.id] || false
    const candidate = item.current_candidate || item.candidates?.[0]
    const isHumanRequired = item.latest_writeback?.status === 'HUMAN_REQUIRED'

    return (
      <div className="flex items-center gap-1.5 flex-wrap">
        {item.status === 'missing' && (
          <button
            onClick={() => handleGenerate(item)}
            disabled={isBusy}
            className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
          >
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.generate', '生成')}
          </button>
        )}

        {item.status === 'generating' && (
          <button
            onClick={() => item.task_id && onOpenTask?.(item.task_id)}
            className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200"
          >
            {t('mainImageWorkbench.actions.viewTask', '查看任务')}
          </button>
        )}

        {item.status === 'ai_rejected' && (
          <>
            <button
              onClick={() => setReasonItem(item)}
              className="px-2.5 py-1 text-xs font-medium bg-rose-50 text-rose-700 rounded border border-rose-200 hover:bg-rose-100"
            >
              {t('mainImageWorkbench.actions.viewReason', '查看原因')}
            </button>
            <button
              onClick={() => handleGenerate(item)}
              disabled={isBusy}
              className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
            >
              {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerate', '重新生成')}
            </button>
          </>
        )}

        {item.status === 'pending_human' && (
          <button
            data-testid="action-review-btn"
            onClick={() => openReviewPanel(item)}
            className="px-2.5 py-1 text-xs font-medium bg-purple-600 text-white rounded hover:bg-purple-700"
          >
            {t('mainImageWorkbench.actions.review', '去看图')}
          </button>
        )}

        {item.status === 'human_rejected' && (
          <button
            onClick={() => handleGenerate(item)}
            disabled={isBusy}
            className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
          >
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerateByFeedback', '按意见重生成')}
          </button>
        )}

        {item.status === 'pending_writeback' && (
          <>
            <button
              onClick={() => handleWriteback(item)}
              disabled={isBusy}
              className="px-2.5 py-1 text-xs font-medium bg-orange-600 text-white rounded hover:bg-orange-700 disabled:opacity-50"
            >
              {isBusy ? t('mainImageWorkbench.actions.writingBack', '正在补图…') : t('mainImageWorkbench.actions.writeback', '补到千牛')}
            </button>
            {isHumanRequired && (
              <>
                {candidate?.image_url && (
                  <a
                    href={candidate.image_url}
                    download={`taobao_3x4_${item.item_id}.png`}
                    target="_blank"
                    rel="noreferrer"
                    className="px-2 py-1 text-xs font-medium bg-blue-50 text-blue-700 rounded border border-blue-200 hover:bg-blue-100"
                  >
                    {t('mainImageWorkbench.actions.downloadImage', '下载图片')}
                  </a>
                )}
                <a
                  href="https://myseller.taobao.com/home.htm/SellManage/all_sucai"
                  target="_blank"
                  rel="noreferrer"
                  className="px-2 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded border border-gray-200 hover:bg-gray-200"
                >
                  {t('mainImageWorkbench.actions.openStorePage', '打开千牛页面')}
                </a>
              </>
            )}
          </>
        )}

        {(item.status === 'staged_pending_publish' || item.status === 'pending_publish' || item.status === 'PENDING_PUBLISH') && (
          <button
            data-testid="action-publish-btn"
            onClick={() => handleReadback(item)}
            disabled={isBusy}
            className="px-2.5 py-1 text-xs font-medium bg-emerald-600 text-white rounded hover:bg-emerald-700 disabled:opacity-50"
          >
            {isBusy ? t('mainImageWorkbench.actions.publishing', '正在发布…') : t('mainImageWorkbench.actions.publishAndReadback', '发布生效并回读')}
          </button>
        )}

        {item.status === 'readback_failed' && (
          <>
            <button
              onClick={() => setEvidenceItem(item)}
              className="px-2.5 py-1 text-xs font-medium bg-red-50 text-red-700 rounded border border-red-200 hover:bg-red-100"
            >
              {t('mainImageWorkbench.actions.viewEvidence', '查看证据')}
            </button>
            <button
              onClick={() => handleReadback(item)}
              disabled={isBusy}
              className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 disabled:opacity-50"
            >
              {isBusy ? t('mainImageWorkbench.actions.rereading', '正在回读…') : t('mainImageWorkbench.actions.rereadback', '重新回读')}
            </button>
          </>
        )}

        {item.status === 'completed' && (
          <button
            onClick={() => openReviewPanel(item)}
            className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200"
          >
            {t('mainImageWorkbench.actions.viewResult', '查看结果')}
          </button>
        )}
      </div>
    )
  }

  return (
    <div className={`flex flex-col h-full bg-gray-50 overflow-y-auto ${className}`}>
      {/* 5.2 Header */}
      <div className="bg-white border-b border-gray-200 p-4 shrink-0">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-gray-900">{t('mainImageWorkbench.title', '主图补齐')}</h1>
            <p className="text-xs text-gray-500 mt-0.5">
              {t('mainImageWorkbench.subtitle', {
                store: store.name,
                time: lastScannedText,
                defaultValue: `店铺：${store.name} · 千牛商品装修 · 上次盘点 ${lastScannedText}`,
              })}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={handleScan}
              disabled={scanning}
              className="px-3 py-1.5 text-xs font-medium bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 flex items-center gap-1.5 disabled:opacity-50 shadow-sm"
            >
              {scanning ? (
                <>
                  <div className="w-3.5 h-3.5 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin" />
                  {t('mainImageWorkbench.scanning', '正在盘点…')}
                </>
              ) : (
                <>
                  <span>↻</span>
                  {t('mainImageWorkbench.rescan', '重新盘点')}
                </>
              )}
            </button>
            <button
              onClick={handleBatchGenerate}
              disabled={selectedIds.size === 0 || loading}
              className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50 shadow-sm"
            >
              {t('mainImageWorkbench.startProcessing', '开始处理')}
            </button>
          </div>
        </div>

        {/* 5.3 Statistics Cards */}
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 mt-4">
          {statCards.map(card => {
            const isActive = statusFilter === card.key
            return (
              <button
                key={card.key}
                data-testid={`stat-card-${card.key}`}
                onClick={() => setStatusFilter(card.key)}
                className={`p-3 rounded-lg border text-left transition-all ${card.color} ${
                  isActive ? 'ring-2 ring-indigo-500 shadow-sm' : 'hover:opacity-90'
                }`}
              >
                <div className="text-xs font-medium opacity-90 truncate">{card.label}</div>
                <div className="text-xl font-bold mt-1">{card.count ?? 0}</div>
              </button>
            )
          })}
        </div>
      </div>

      {/* 5.2 Filters & Search bar */}
      <div className="p-4 pb-2 bg-white border-b border-gray-200 shrink-0">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {filterButtons.map(btn => (
              <button
                key={btn.key}
                data-testid={`filter-btn-${btn.key}`}
                onClick={() => setStatusFilter(btn.key)}
                className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors ${
                  statusFilter === btn.key
                    ? 'bg-indigo-600 text-white shadow-sm'
                    : 'bg-gray-100 text-gray-600 hover:bg-gray-200'
                }`}
              >
                {btn.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-3">
            <span className="text-xs text-gray-500">
              {t('mainImageWorkbench.selectedCount', { count: selectedIds.size, defaultValue: `已选 ${selectedIds.size} 件` })}
            </span>
            <button
              onClick={handleBatchGenerate}
              disabled={selectedIds.size === 0 || loading}
              className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
            >
              {t('mainImageWorkbench.batchGenerate', '批量生成')}
            </button>
          </div>
        </div>

        <div className="mt-3">
          <input
            type="text"
            value={searchQuery}
            onChange={e => setSearchQuery(e.target.value)}
            placeholder={t('mainImageWorkbench.searchPlaceholder', '搜索：商品名 / 商品ID')}
            className="w-full sm:w-72 px-3 py-1.5 text-xs bg-gray-50 border border-gray-300 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500 focus:bg-white"
          />
        </div>
      </div>

      {/* 5.2 / 5.4 Item Table */}
      <div className="flex-1 p-4 overflow-x-auto">
        <div className="bg-white rounded-lg border border-gray-200 shadow-sm overflow-hidden">
          <table className="min-w-full divide-y divide-gray-200 text-left text-xs">
            <thead className="bg-gray-50 text-gray-600 font-medium">
              <tr>
                <th className="py-3 px-3 w-8">
                  <input
                    type="checkbox"
                    checked={selectedIds.size === items.length && items.length > 0}
                    onChange={toggleSelectAll}
                    className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                  />
                </th>
                <th className="py-3 px-3 w-1/4">{t('mainImageWorkbench.table.item', '商品')}</th>
                <th className="py-3 px-3">{t('mainImageWorkbench.table.originalImages', '原 1:1 主图')}</th>
                <th className="py-3 px-3">{t('mainImageWorkbench.table.candidateImage', '候选 3:4')}</th>
                <th className="py-3 px-3 w-40">{t('mainImageWorkbench.table.status', '状态')}</th>
                <th className="py-3 px-3 w-44">{t('mainImageWorkbench.table.actions', '操作')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {loading && items.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-12 text-center text-gray-400">
                    <div className="w-5 h-5 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin mx-auto mb-2" />
                    <span>{t('tasks.loading', '加载中…')}</span>
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-12 text-center text-gray-400">
                    <div className="text-2xl mb-1">🖼</div>
                    <p className="font-medium">{t('mainImageWorkbench.table.noItems', '暂无商品记录')}</p>
                    <p className="text-[11px] text-gray-400 mt-1">
                      {t('mainImageWorkbench.table.noItemsHint', '点击上方「盘点缺图」或「重新盘点」扫描千牛商品装修页面')}
                    </p>
                  </td>
                </tr>
              ) : (
                items.map(item => {
                  const candidate = item.current_candidate || item.candidates?.[0]
                  const isChecked = selectedIds.has(item.id)
                  const rejectReason = item.reject_reason || candidate?.ai_review?.reject_reason
                  return (
                    <tr key={item.id} className="hover:bg-gray-50/80 transition-colors">
                      {/* Checkbox */}
                      <td className="py-3 px-3 align-middle">
                        <input
                          type="checkbox"
                          checked={isChecked}
                          onChange={() => toggleSelectItem(item.id)}
                          className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                        />
                      </td>

                      {/* Product Title / ID */}
                      <td className="py-3 px-3 align-middle">
                        <div className="font-medium text-gray-900 line-clamp-2" title={item.title}>
                          {item.title}
                        </div>
                        <div className="text-[11px] text-gray-400 mt-0.5">
                          {t('mainImageWorkbench.table.itemId', { id: item.item_id, defaultValue: `ID: ${item.item_id}` })}
                        </div>
                      </td>

                      {/* Source 1:1 Images (thumbnails) */}
                      <td className="py-3 px-3 align-middle">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          {item.source_images && item.source_images.length > 0 ? (
                            item.source_images.slice(0, 5).map((img, idx) => (
                              <img
                                key={idx}
                                src={img}
                                alt={`1:1-${idx}`}
                                className="w-10 h-10 object-cover rounded border border-gray-200 bg-gray-100 shrink-0"
                              />
                            ))
                          ) : (
                            <span className="text-gray-400 text-[11px]">{t('mainImageWorkbench.table.noOriginalImages', '暂无原图')}</span>
                          )}
                        </div>
                      </td>

                      {/* Current Candidate 3:4 Image */}
                      <td className="py-3 px-3 align-middle">
                        {candidate?.image_url || candidate?.image_path ? (
                          <div className="relative group w-12 h-16 rounded overflow-hidden border border-gray-300 bg-gray-100 shadow-sm shrink-0">
                            <img
                              src={candidate.image_url || candidate.image_path}
                              alt="3:4 candidate"
                              className="w-full h-full object-cover"
                            />
                            {item.status === 'pending_human' && (
                              <button
                                data-testid="thumbnail-preview-btn"
                                onClick={() => openReviewPanel(item)}
                                className="absolute inset-0 bg-black/40 text-white text-[10px] flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity"
                              >
                                {t('mainImageWorkbench.actions.viewCandidate', '查看')}
                              </button>
                            )}
                          </div>
                        ) : (
                          <div className="w-12 h-16 rounded border border-dashed border-gray-300 bg-gray-50 flex items-center justify-center text-gray-300 text-[10px] shrink-0">
                            3:4
                          </div>
                        )}
                        <div className="mt-1 text-[10px] text-gray-400">
                          <span className={`px-1 py-0.5 rounded text-[9px] font-medium ${
                            item.current_3_4_images && item.current_3_4_images.length > 0
                              ? 'bg-green-50 text-green-700 border border-green-200'
                              : 'bg-gray-100 text-gray-500 border border-gray-200'
                          }`}>
                            {item.current_3_4_images && item.current_3_4_images.length > 0
                              ? t('mainImageWorkbench.table.slotFilled', '已填')
                              : t('mainImageWorkbench.table.slotEmpty', '空位')}
                          </span>
                        </div>
                      </td>

                      {/* Status & Latest Reason */}
                      <td className="py-3 px-3 align-middle">
                        <div className="flex flex-col gap-1">
                          <div>{renderStatusBadge(item)}</div>
                          {item.status === 'ai_rejected' && rejectReason && (
                            <div className="text-[11px] text-rose-600 line-clamp-2">
                              {t('mainImageWorkbench.table.reasonPrefix', '原因：')}{rejectReason}
                            </div>
                          )}
                          {item.status === 'pending_human' && (
                            <div className="text-[11px] text-purple-600">
                              {t('mainImageWorkbench.table.aiPassedPrefix', 'AI：通过，置信度高')}
                            </div>
                          )}
                          {item.status === 'readback_failed' && (item.error || item.latest_writeback?.error) && (
                            <div className="text-[11px] text-red-600 line-clamp-2">
                              {t('mainImageWorkbench.table.evidencePrefix', '证据：')}{item.error || item.latest_writeback?.error}
                            </div>
                          )}
                        </div>
                      </td>

                      {/* Action buttons */}
                      <td className="py-3 px-3 align-middle">
                        {renderActionButtons(item)}
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 5.5 Human Review Panel (Modal / Drawer) */}
      {reviewItem && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-xl shadow-2xl max-w-2xl w-full max-h-[90vh] flex flex-col overflow-hidden animate-in fade-in duration-150">
            {/* Header */}
            <div className="p-4 border-b border-gray-200 flex items-center justify-between bg-gray-50">
              <div className="min-w-0 pr-4">
                <h3 className="font-semibold text-gray-900 text-sm">{t('mainImageWorkbench.humanReview.title', '人工看图审核')}</h3>
                <p className="text-xs text-gray-500 truncate mt-0.5">
                  {t('mainImageWorkbench.humanReview.itemHeader', {
                    title: reviewItem.title,
                    id: reviewItem.item_id,
                    defaultValue: `商品：${reviewItem.title} / ${reviewItem.item_id}`,
                  })}
                </p>
              </div>
              <button
                onClick={() => setReviewItem(null)}
                className="text-gray-400 hover:text-gray-600 text-lg leading-none p-1"
              >
                ✕
              </button>
            </div>

            {/* Body */}
            <div className="p-4 overflow-y-auto space-y-4 flex-1 text-xs">
              {/* Submission constraint banner */}
              <div className="p-2.5 bg-amber-50 rounded-lg border border-amber-200 text-amber-800 text-[11px] flex flex-col gap-1">
                <div className="flex items-center gap-1.5 font-medium">
                  <span>ℹ</span>
                  <span>{t('mainImageWorkbench.humanReview.constraintOfficial', '官方规格：宽高比 3:4，推荐尺寸 1440×1920，至多上传 5 张；文件大小 ≤ 20MB，尺寸 ≥ 200px')}</span>
                </div>
                <div className="text-amber-700 text-[10px]">
                  {t('mainImageWorkbench.status.staged_pending_publish', '注意：选图落位后必须点击发布，未发布的落位刷新页面即丢失！')}
                </div>
              </div>

              {/* Images comparison: 1:1 original vs 3:4 candidate */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-gray-50 p-3 rounded-lg border border-gray-200">
                <div>
                  <div className="font-medium text-gray-700 mb-2">{t('mainImageWorkbench.humanReview.originalSection', '原 1:1 主图（最多 5 张）')}</div>
                  <div className="flex flex-wrap gap-2">
                    {reviewItem.source_images && reviewItem.source_images.length > 0 ? (
                      reviewItem.source_images.slice(0, 5).map((img, idx) => (
                        <div key={idx} className="flex flex-col items-center">
                          <img
                            src={img}
                            alt={`orig-${idx + 1}`}
                            className="w-16 h-16 object-cover rounded border border-gray-200 bg-white"
                          />
                          <span className="text-[9px] text-gray-400 mt-0.5">#{idx + 1}</span>
                        </div>
                      ))
                    ) : (
                      <div className="text-gray-400">{t('mainImageWorkbench.table.noOriginalImages', '暂无原图')}</div>
                    )}
                  </div>
                </div>

                <div>
                  <div className="font-medium text-gray-700 mb-2">{t('mainImageWorkbench.humanReview.candidateSection', '候选 3:4（对应顺序，最多 5 张）')}</div>
                  {reviewItem.candidates && reviewItem.candidates.length > 0 ? (
                    <div className="flex flex-wrap gap-2">
                      {reviewItem.candidates.slice(0, 5).map((cand, idx) => (
                        <div key={cand.id || idx} className="w-16 h-22 rounded border border-gray-300 overflow-hidden bg-white shadow-sm flex flex-col shrink-0">
                          <img
                            src={cand.image_url || cand.image_path}
                            alt={`3:4-${idx + 1}`}
                            className="w-full h-full object-cover flex-1"
                          />
                          <span className="text-[9px] text-gray-600 bg-gray-100 text-center py-0.5">#{idx + 1}</span>
                        </div>
                      ))}
                    </div>
                  ) : reviewItem.current_candidate?.image_url || reviewItem.current_candidate?.image_path ? (
                    <div className="w-28 h-38 rounded border border-gray-300 overflow-hidden bg-white shadow-sm flex flex-col">
                      <img
                        src={reviewItem.current_candidate.image_url || reviewItem.current_candidate.image_path}
                        alt="Candidate 3:4"
                        className="w-full h-full object-cover flex-1"
                      />
                      <span className="text-[9px] text-gray-600 bg-gray-100 text-center py-0.5">#1</span>
                    </div>
                  ) : (
                    <div className="text-gray-400">{t('mainImageWorkbench.table.noCandidateImage', '暂无候选图')}</div>
                  )}
                </div>
              </div>

              {/* AI review results */}
              <div className="p-3 bg-purple-50/60 rounded-lg border border-purple-100">
                <div className="font-semibold text-purple-900 mb-1.5 flex items-center gap-1.5">
                  <span>✓</span>
                  <span>{t('mainImageWorkbench.humanReview.aiReviewPassed', 'AI 审核：通过')}</span>
                </div>
                <ul className="space-y-1 text-purple-800 list-disc list-inside">
                  <li>{t('mainImageWorkbench.humanReview.aiCheck1', '商品主体完整')}</li>
                  <li>{t('mainImageWorkbench.humanReview.aiCheckTextMatch', '画面内文字与原图严格一致（严防错别字/乱码）')}</li>
                  <li>{t('mainImageWorkbench.humanReview.aiCheckText', '画面中文文字无乱码或形变')}</li>
                  <li>{t('mainImageWorkbench.humanReview.aiCheck2', '未出现价格、联系方式、二维码')}</li>
                  <li>{t('mainImageWorkbench.humanReview.aiCheck3', '未出现额外商品')}</li>
                </ul>
              </div>

              {/* 3 Manual Checkboxes */}
              <div className="p-3 bg-white rounded-lg border border-gray-200 space-y-2">
                <div className="font-semibold text-gray-900 mb-1">{t('mainImageWorkbench.humanReview.humanCheckTitle', '人工检查')}</div>
                <label className="flex items-center gap-2 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={humanChecks.check1}
                    onChange={e => setHumanChecks(prev => ({ ...prev, check1: e.target.checked }))}
                    className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                  />
                  <span className="text-gray-700">{t('mainImageWorkbench.humanReview.check1', '商品外观一致')}</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={humanChecks.check2}
                    onChange={e => setHumanChecks(prev => ({ ...prev, check2: e.target.checked }))}
                    className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                  />
                  <span className="text-gray-700">{t('mainImageWorkbench.humanReview.check2', '颜色、包装、文字没有被改错')}</span>
                </label>
                <label className="flex items-center gap-2 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={humanChecks.check3}
                    onChange={e => setHumanChecks(prev => ({ ...prev, check3: e.target.checked }))}
                    className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                  />
                  <span className="text-gray-700">{t('mainImageWorkbench.humanReview.check3', '可以展示在商品详情页')}</span>
                </label>
              </div>

              {/* Feedback note for reject */}
              <div>
                <label className="block font-medium text-gray-700 mb-1">
                  {t('mainImageWorkbench.humanReview.rejectPromptTitle', '退回重做意见')}
                </label>
                <textarea
                  value={rejectNote}
                  onChange={e => setRejectNote(e.target.value)}
                  placeholder={t('mainImageWorkbench.humanReview.rejectPlaceholder', '请写明需要调整的细节（如：背景过暗、商品边缘毛糙、文字有误）')}
                  className="w-full h-16 p-2 text-xs border border-gray-300 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500"
                />
              </div>
            </div>

            {/* Footer actions: [退回重做] [确认使用这张图] */}
            {/* Note: 确认使用这张图 ONLY calls human review endpoint to move state, NOT writeback! */}
            <div className="p-4 border-t border-gray-200 bg-gray-50 flex items-center justify-between">
              <button
                onClick={() => submitHumanDecision('reject')}
                disabled={submittingReview}
                className="px-3.5 py-1.5 text-xs font-medium text-rose-700 bg-rose-50 border border-rose-300 rounded-lg hover:bg-rose-100 disabled:opacity-50"
              >
                {submittingReview ? t('mainImageWorkbench.humanReview.submitting', '正在处理…') : t('mainImageWorkbench.humanReview.rejectAndRedo', '退回重做')}
              </button>

              <div className="flex items-center gap-2">
                <button
                  onClick={() => setReviewItem(null)}
                  className="px-3.5 py-1.5 text-xs font-medium text-gray-700 bg-white border border-gray-300 rounded-lg hover:bg-gray-50"
                >
                  {t('mainImageWorkbench.humanReview.close', '关闭')}
                </button>
                <button
                  onClick={() => submitHumanDecision('approve')}
                  disabled={submittingReview}
                  className="px-4 py-1.5 text-xs font-medium text-white bg-indigo-600 rounded-lg hover:bg-indigo-700 disabled:opacity-50 shadow-sm"
                >
                  {submittingReview ? t('mainImageWorkbench.humanReview.submitting', '正在处理…') : t('mainImageWorkbench.humanReview.confirmUse', '确认使用这张图')}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Reject reason dialog */}
      {reasonItem && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-xl shadow-xl max-w-md w-full p-4 space-y-3">
            <h3 className="font-semibold text-gray-900 text-sm">{t('mainImageWorkbench.actions.viewReason', '查看原因')}</h3>
            <div className="p-3 bg-rose-50 text-rose-800 rounded-lg border border-rose-200 text-xs">
              {reasonItem.reject_reason || reasonItem.current_candidate?.ai_review?.reject_reason || t('common.none', '无')}
            </div>
            <div className="flex justify-end">
              <button
                onClick={() => setReasonItem(null)}
                className="px-3 py-1.5 text-xs font-medium bg-gray-100 text-gray-700 rounded-lg hover:bg-gray-200"
              >
                {t('common.close', '关闭')}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Readback failure evidence dialog */}
      {evidenceItem && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-xl shadow-xl max-w-lg w-full p-4 space-y-3">
            <h3 className="font-semibold text-red-900 text-sm flex items-center gap-1.5">
              <span>⚠</span>
              <span>{t('mainImageWorkbench.honest.readbackFailedTitle', '千牛回读不一致')}</span>
            </h3>
            <p className="text-xs text-gray-600 leading-relaxed">
              {t('mainImageWorkbench.honest.readbackFailedDesc', '千牛页面读取到的图片与上传候选图不一致或未生效，已保留现场证据，禁止自动重复上传以防损坏商品数据。')}
            </p>
            <div className="p-3 bg-red-50 text-red-800 rounded-lg border border-red-200 text-xs space-y-2">
              <div className="font-medium">{t('mainImageWorkbench.honest.readbackEvidence', '回读比对证据')}：</div>
              <div className="text-gray-700 font-mono text-[11px] break-all">
                {evidenceItem.latest_writeback?.evidence || evidenceItem.error || t('common.none', '无')}
              </div>
              {evidenceItem.latest_writeback?.before_snapshot && (
                <div>
                  <span className="font-medium">{t('mainImageWorkbench.honest.before', '补图前快照')}：</span>
                  <span className="font-mono text-[11px]">{evidenceItem.latest_writeback.before_snapshot}</span>
                </div>
              )}
              {evidenceItem.latest_writeback?.after_snapshot && (
                <div>
                  <span className="font-medium">{t('mainImageWorkbench.honest.after', '回读后快照')}：</span>
                  <span className="font-mono text-[11px]">{evidenceItem.latest_writeback.after_snapshot}</span>
                </div>
              )}
            </div>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setEvidenceItem(null)}
                className="px-3 py-1.5 text-xs font-medium bg-gray-100 text-gray-700 rounded-lg hover:bg-gray-200"
              >
                {t('common.close', '关闭')}
              </button>
              <button
                onClick={() => {
                  setEvidenceItem(null)
                  handleReadback(evidenceItem)
                }}
                className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700"
              >
                {t('mainImageWorkbench.actions.rereadback', '重新回读')}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
