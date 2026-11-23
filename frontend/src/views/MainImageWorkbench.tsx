import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { main34Api } from '../api'
import type {
  Store,
  Main34Item,
  Main34Counts,
} from '../types'
import { HumanReviewModal } from '../components/mainImageWorkbench/HumanReviewModal'
import { WorkbenchRow } from '../components/mainImageWorkbench/WorkbenchRow'
import { ReasonModal, EvidenceModal } from '../components/mainImageWorkbench/WorkbenchModals'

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
    missing_3_4: 0,
    generating: 0,
    ai_rejected: 0,
    pending_human_review: 0,
    pending_writeback: 0,
    readback_failed: 0,
    done: 0,
  })
  const [lastScannedAt, setLastScannedAt] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())

  // User visible alert / message banner
  const [bannerNotice, setBannerNotice] = useState<{ type: 'info' | 'error' | 'success'; text: string } | null>(null)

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

  // AbortController ref for in-flight queries
  const abortCtrlRef = useRef<AbortController | null>(null)
  const requestIdRef = useRef(0)

  // P2-3: 300ms debounce on search query to avoid firing on every keystroke
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchQuery)
    }, 300)
    return () => clearTimeout(timer)
  }, [searchQuery])

  // Reset filter/selection when switching stores
  useEffect(() => {
    if (abortCtrlRef.current) {
      abortCtrlRef.current.abort()
    }
    setItems([])
    setLastScannedAt(null)
    setSelectedIds(new Set())
    setStatusFilter('all')
    setSearchQuery('')
    setDebouncedQuery('')
    setBannerNotice(null)
    setReviewItem(null)
    setEvidenceItem(null)
    setReasonItem(null)
  }, [store.id])

  const loadData = useCallback(async (filter?: string, query?: string) => {
    if (abortCtrlRef.current) {
      abortCtrlRef.current.abort()
    }
    const ctrl = new AbortController()
    abortCtrlRef.current = ctrl
    const currentRequestId = ++requestIdRef.current

    try {
      setLoading(true)
      const targetFilter = filter !== undefined ? filter : statusFilter
      const targetQuery = query !== undefined ? query : debouncedQuery
      const res = await main34Api.getItems(store.id, {
        status: targetFilter !== 'all' ? targetFilter : undefined,
        q: targetQuery || undefined,
        signal: ctrl.signal,
      })
      if (currentRequestId === requestIdRef.current && !ctrl.signal.aborted && res) {
        if (Array.isArray(res.items)) {
          setItems(res.items)
        }
        if (res.counts) {
          setCounts(res.counts)
        }
        if (res.last_scanned_at) {
          setLastScannedAt(res.last_scanned_at)
        }
      }
    } catch (err: unknown) {
      if (currentRequestId === requestIdRef.current && !ctrl.signal.aborted) {
        console.error('Failed to load 3:4 workbench data:', err)
        const msg = err instanceof Error ? err.message : String(err)
        setBannerNotice({ type: 'error', text: msg })
      }
    } finally {
      if (currentRequestId === requestIdRef.current && !ctrl.signal.aborted) {
        setLoading(false)
      }
    }
  }, [store.id, statusFilter, debouncedQuery])

  useEffect(() => {
    loadData(statusFilter, debouncedQuery)
    return () => {
      if (abortCtrlRef.current) {
        abortCtrlRef.current.abort()
      }
    }
  }, [loadData, statusFilter, debouncedQuery])

  const handleScan = async () => {
    try {
      setScanning(true)
      setBannerNotice(null)
      const res = await main34Api.scan(store.id)
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'info',
          text: res.detail || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要滑块验证或人工确认，系统已为您准备好合规图片：'),
        })
      }
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to scan store images:', err)
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
    } finally {
      setScanning(false)
    }
  }

  // 1. Initial generation uses /generate; Retrying rejected items uses /retry
  const handleGenerateOrRetry = async (item: Main34Item) => {
    try {
      setActionLoading(prev => ({ ...prev, [item.id]: true }))
      setBannerNotice(null)
      if (item.status === 'missing_3_4' || item.status === 'unscanned') {
        await main34Api.generate(store.id, item.item_id)
      } else {
        await main34Api.retry(store.id, item.item_id)
      }
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to generate/retry item:', err)
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
    } finally {
      setActionLoading(prev => ({ ...prev, [item.id]: false }))
    }
  }

  // P2-2: Batch generation reports submitted and skipped counts explicitly
  const handleBatchGenerate = async () => {
    if (selectedIds.size === 0) return
    try {
      setLoading(true)
      setBannerNotice(null)
      const selectedItems = items.filter(i => selectedIds.has(i.id))
      const errors: string[] = []
      let submittedCount = 0
      let skippedCount = 0

      await Promise.all(
        selectedItems.map(async item => {
          try {
            if (item.status === 'missing_3_4' || item.status === 'unscanned') {
              await main34Api.generate(store.id, item.item_id)
              submittedCount++
            } else if (item.status === 'ai_rejected' || item.status === 'human_rejected' || item.status === 'skipped') {
              await main34Api.retry(store.id, item.item_id)
              submittedCount++
            } else {
              skippedCount++
            }
          } catch (e: unknown) {
            errors.push(`${item.item_id}: ${e instanceof Error ? e.message : String(e)}`)
          }
        }),
      )

      if (errors.length > 0) {
        setBannerNotice({
          type: 'error',
          text:
            errors.slice(0, 3).join('; ') +
            (skippedCount > 0
              ? ` · ${t('mainImageWorkbench.batchNotice.partial', {
                  submitted: submittedCount,
                  skipped: skippedCount,
                  defaultValue: `已提交 ${submittedCount} 件，跳过 ${skippedCount} 件（状态不允许）`,
                })}`
              : ''),
        })
      } else if (submittedCount > 0 && skippedCount > 0) {
        setBannerNotice({
          type: 'info',
          text: t('mainImageWorkbench.batchNotice.partial', {
            submitted: submittedCount,
            skipped: skippedCount,
            defaultValue: `已提交 ${submittedCount} 件，跳过 ${skippedCount} 件（状态不允许）`,
          }),
        })
      } else if (submittedCount === 0 && skippedCount > 0) {
        setBannerNotice({
          type: 'info',
          text: t('mainImageWorkbench.batchNotice.allSkipped', {
            count: skippedCount,
            defaultValue: `所选 ${skippedCount} 件商品当前状态均不支持生成操作`,
          }),
        })
      } else if (submittedCount > 0) {
        setBannerNotice({
          type: 'success',
          text: t('mainImageWorkbench.batchNotice.success', {
            submitted: submittedCount,
            defaultValue: `已成功提交 ${submittedCount} 件商品处理`,
          }),
        })
      }

      setSelectedIds(new Set())
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to batch generate:', err)
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
    } finally {
      setLoading(false)
    }
  }

  const handleWriteback = async (item: Main34Item) => {
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    try {
      setActionLoading(prev => ({ ...prev, [item.id]: true }))
      setBannerNotice(null)
      const res = await main34Api.writeback(store.id, item.item_id, {
        candidate_id: candidate?.candidate_id || candidate?.id,
      })
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'info',
          text: res.gate?.detail || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要滑块验证或人工确认，系统已为您准备好合规图片：'),
        })
      }
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to write back to Qianniu:', err)
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
    } finally {
      setActionLoading(prev => ({ ...prev, [item.id]: false }))
    }
  }

  const handleReadback = async (item: Main34Item) => {
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    try {
      setActionLoading(prev => ({ ...prev, [item.id]: true }))
      setBannerNotice(null)
      const res = await main34Api.readback(store.id, item.item_id, {
        candidate_id: candidate?.candidate_id || candidate?.id,
      })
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
    } catch (err: unknown) {
      console.error('Failed to readback from Qianniu:', err)
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
    } finally {
      setActionLoading(prev => ({ ...prev, [item.id]: false }))
    }
  }

  const openReviewPanel = (item: Main34Item) => {
    setReviewItem(item)
    setHumanChecks({ check1: false, check2: false, check3: false })
    setRejectNote('')
  }

  const submitHumanDecision = async (decision: 'approve' | 'reject') => {
    if (!reviewItem) return
    const candidate = reviewItem.latest_candidate || reviewItem.current_candidate || reviewItem.candidates?.[0]
    try {
      setSubmittingReview(true)
      setBannerNotice(null)
      await main34Api.submitHumanReview(store.id, reviewItem.item_id, {
        decision,
        note: rejectNote || undefined,
        candidate_id: candidate?.candidate_id || candidate?.id,
        checklist: humanChecks,
      })
      setReviewItem(null)
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to submit human review:', err)
      const msg = err instanceof Error ? err.message : String(err)
      setBannerNotice({ type: 'error', text: msg })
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

  // Map M14 WorkbenchItemStatus to Stat cards
  const statCards = [
    { key: 'missing_3_4', label: t('mainImageWorkbench.stats.missing_3_4', '缺 3:4'), count: counts.missing_3_4 ?? counts.missing ?? 0, color: 'text-amber-600 bg-amber-50 border-amber-200' },
    { key: 'generating', label: t('mainImageWorkbench.stats.generating', '生成中'), count: counts.generating ?? 0, color: 'text-blue-600 bg-blue-50 border-blue-200' },
    { key: 'ai_rejected', label: t('mainImageWorkbench.stats.ai_rejected', 'AI 驳回'), count: counts.ai_rejected ?? 0, color: 'text-rose-600 bg-rose-50 border-rose-200' },
    { key: 'pending_human_review', label: t('mainImageWorkbench.stats.pending_human_review', '待人工看图'), count: counts.pending_human_review ?? counts.pending_human ?? 0, color: 'text-purple-600 bg-purple-50 border-purple-200' },
    { key: 'pending_writeback', label: t('mainImageWorkbench.stats.pending_writeback', '待补图'), count: counts.pending_writeback ?? 0, color: 'text-orange-600 bg-orange-50 border-orange-200' },
    { key: 'readback_failed', label: t('mainImageWorkbench.stats.readback_failed', '回读失败'), count: counts.readback_failed ?? 0, color: 'text-red-700 bg-red-50 border-red-200' },
  ]

  // Map M14 WorkbenchItemStatus to Filter buttons (sends valid status string or undefined for 'all')
  const filterButtons = [
    { key: 'all', label: t('mainImageWorkbench.filters.all', '全部') },
    { key: 'missing_3_4', label: t('mainImageWorkbench.filters.missing_3_4', '缺 3:4') },
    { key: 'ai_rejected', label: t('mainImageWorkbench.filters.ai_rejected', 'AI 驳回') },
    { key: 'pending_human_review', label: t('mainImageWorkbench.filters.pending_human_review', '待人工看图') },
    { key: 'pending_writeback', label: t('mainImageWorkbench.filters.pending_writeback', '待补图') },
    { key: 'done', label: t('mainImageWorkbench.filters.done', '已完成') },
    { key: 'readback_failed', label: t('mainImageWorkbench.filters.readback_failed', '失败') },
  ]

  // 8. lastScannedText uses response last_scanned_at first, falling back to '未盘点' (never store.updated_at)
  const lastScannedText = useMemo(() => {
    if (lastScannedAt) return formatDate(lastScannedAt)
    return t('mainImageWorkbench.lastScannedNever', '未盘点')
  }, [lastScannedAt, t])

  return (
    <div className={`flex flex-col h-full bg-gray-50 overflow-y-auto ${className}`}>
      {/* User-visible error/info alert banner */}
      {bannerNotice && (
        <div
          className={`p-3 border-b text-xs flex items-center justify-between shrink-0 ${
            bannerNotice.type === 'error'
              ? 'bg-red-50 border-red-200 text-red-800'
              : bannerNotice.type === 'success'
                ? 'bg-green-50 border-green-200 text-green-800'
                : 'bg-indigo-50 border-indigo-200 text-indigo-800'
          }`}
        >
          <span>{bannerNotice.text}</span>
          <button
            onClick={() => setBannerNotice(null)}
            className="text-gray-400 hover:text-gray-700 font-bold ml-2 text-sm leading-none"
          >
            ✕
          </button>
        </div>
      )}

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
            onKeyDown={e => {
              if (e.key === 'Enter') {
                setDebouncedQuery(searchQuery)
              }
            }}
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
                <th className="py-3 px-3 w-52">{t('mainImageWorkbench.table.actions', '操作')}</th>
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
                items.map(item => (
                  <WorkbenchRow
                    key={item.id}
                    item={item}
                    isChecked={selectedIds.has(item.id)}
                    onToggleSelect={toggleSelectItem}
                    actionLoading={actionLoading[item.id] || false}
                    onGenerateOrRetry={handleGenerateOrRetry}
                    onOpenTask={onOpenTask}
                    onViewReason={setReasonItem}
                    onOpenReview={openReviewPanel}
                    onWriteback={handleWriteback}
                    onReadback={handleReadback}
                    onViewEvidence={setEvidenceItem}
                  />
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 5.5 Human Review Panel (Modal / Drawer) */}
      {reviewItem && (
        <HumanReviewModal
          reviewItem={reviewItem}
          onClose={() => setReviewItem(null)}
          onSubmit={submitHumanDecision}
          humanChecks={humanChecks}
          setHumanChecks={setHumanChecks}
          rejectNote={rejectNote}
          setRejectNote={setRejectNote}
          submittingReview={submittingReview}
        />
      )}

      {/* Reject reason dialog */}
      {reasonItem && (
        <ReasonModal
          reasonItem={reasonItem}
          onClose={() => setReasonItem(null)}
        />
      )}

      {/* Readback failure evidence dialog */}
      {evidenceItem && (
        <EvidenceModal
          evidenceItem={evidenceItem}
          onClose={() => setEvidenceItem(null)}
          onReadback={handleReadback}
        />
      )}
    </div>
  )
}
