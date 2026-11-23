import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { main34Api } from '../api'
import type {
  Store,
  Main34Item,
  Main34Counts,
  AIReviewResult,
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

function formatSnapshot(snap?: Record<string, unknown> | string | null): string {
  if (!snap) return ''
  if (typeof snap === 'object') {
    const s = snap as Record<string, unknown>
    if (Array.isArray(s.images_3_4) && s.images_3_4.length > 0) {
      return s.images_3_4
        .map((img: unknown) => {
          if (typeof img === 'string') return img
          if (img && typeof img === 'object') {
            const entry = img as Record<string, unknown>
            return String(entry.url || entry.src || entry.picture_path || JSON.stringify(img))
          }
          return String(img)
        })
        .join(', ')
    }
    return JSON.stringify(snap, null, 2)
  }
  return String(snap)
}

const DEFAULT_MANUAL_UPLOAD_URL = 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20'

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

  // Batch generation loops single-item calls matching M14 transitions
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

  const renderStatusBadge = (item: Main34Item) => {
    // 2. Persisted gate_resolution check instead of volatile state
    const isHumanRequired = item.latest_writeback?.gate_resolution === 'human_required'

    switch (item.status) {
      case 'unscanned':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-700">{t('mainImageWorkbench.status.unscanned', '未盘点')}</span>
      case 'missing_3_4':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-amber-100 text-amber-800">{t('mainImageWorkbench.status.missing_3_4', '缺 3:4')}</span>
      case 'generating':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800 animate-pulse">{t('mainImageWorkbench.status.generating', '生成中')}</span>
      case 'ai_reviewing':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-indigo-100 text-indigo-800">{t('mainImageWorkbench.status.ai_reviewing', 'AI 审核中')}</span>
      case 'ai_rejected':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-rose-100 text-rose-800">{t('mainImageWorkbench.status.ai_rejected', 'AI 驳回')}</span>
      case 'pending_human_review':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-purple-100 text-purple-800">{t('mainImageWorkbench.status.pending_human_review', '待人工看图')}</span>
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
      case 'writing':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800">{t('mainImageWorkbench.status.writing', '补图中')}</span>
      case 'pending_publish':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-cyan-100 text-cyan-800">{t('mainImageWorkbench.status.pending_publish', '已落位（未发布，刷新即丢）')}</span>
      case 'readback_checking':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-indigo-100 text-indigo-800">{t('mainImageWorkbench.status.readback_checking', '回读中')}</span>
      case 'done':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-green-100 text-green-800">{t('mainImageWorkbench.status.done', '已完成')}</span>
      case 'readback_failed':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-red-100 text-red-800">{t('mainImageWorkbench.status.readback_failed', '回读失败')}</span>
      case 'skipped':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-500">{t('mainImageWorkbench.status.skipped', '已跳过')}</span>
      default:
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">{item.status}</span>
    }
  }

  const renderActionButtons = (item: Main34Item) => {
    const isBusy = actionLoading[item.id] || false
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    // 2. Persisted gate_resolution
    const isHumanRequired = item.latest_writeback?.gate_resolution === 'human_required'
    // 10. Read task_id from candidate
    const taskId = candidate?.task_id

    return (
      <div className="flex items-center gap-1.5 flex-wrap">
        {(item.status === 'missing_3_4' || item.status === 'unscanned') && (
          <button
            data-testid="action-generate-btn"
            onClick={() => handleGenerateOrRetry(item)}
            disabled={isBusy}
            className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
          >
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.generate', '生成')}
          </button>
        )}

        {item.status === 'generating' && (
          taskId ? (
            <button
              onClick={() => onOpenTask?.(taskId)}
              className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200"
            >
              {t('mainImageWorkbench.actions.viewTask', '查看任务')}
            </button>
          ) : (
            <span className="text-xs text-blue-600 animate-pulse">{t('mainImageWorkbench.status.generating', '生成中')}</span>
          )
        )}

        {item.status === 'ai_reviewing' && (
          <span className="text-xs text-indigo-600 flex items-center gap-1">
            <span className="animate-spin inline-block">⟳</span>
            {t('mainImageWorkbench.status.ai_reviewing', 'AI 审核中')}
          </span>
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
              onClick={() => handleGenerateOrRetry(item)}
              disabled={isBusy}
              className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
            >
              {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerate', '重新生成')}
            </button>
          </>
        )}

        {item.status === 'pending_human_review' && (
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
            onClick={() => handleGenerateOrRetry(item)}
            disabled={isBusy}
            className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
          >
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerateByFeedback', '按意见重生成')}
          </button>
        )}

        {item.status === 'pending_writeback' && (
          <>
            <button
              data-testid="action-writeback-btn"
              onClick={() => handleWriteback(item)}
              disabled={isBusy}
              className="px-2.5 py-1 text-xs font-medium bg-orange-600 text-white rounded hover:bg-orange-700 disabled:opacity-50"
            >
              {isBusy ? t('mainImageWorkbench.actions.writingBack', '正在落位…') : t('mainImageWorkbench.actions.writeback', '补到千牛（落位）')}
            </button>
            {isHumanRequired && (
              <>
                <a
                  href={item.latest_writeback?.download_url || candidate?.download_url || candidate?.image_path}
                  download={`taobao_3x4_${item.item_id}.png`}
                  target="_blank"
                  rel="noreferrer"
                  className="px-2 py-1 text-xs font-medium bg-blue-50 text-blue-700 rounded border border-blue-200 hover:bg-blue-100"
                >
                  {t('mainImageWorkbench.actions.downloadImage', '下载图片')}
                </a>
                <a
                  href={item.latest_writeback?.manual_upload_url || DEFAULT_MANUAL_UPLOAD_URL}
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

        {item.status === 'writing' && (
          <span className="text-xs text-blue-600 flex items-center gap-1">
            <span className="animate-spin inline-block">⟳</span>
            {t('mainImageWorkbench.status.writing', '补图中')}
          </span>
        )}

        {/* Clear two-step guide for pending_publish: Step 1 publish on Qianniu, Step 2 readback */}
        {item.status === 'pending_publish' && (
          <div className="flex flex-col gap-1 w-full">
            <div className="flex items-center gap-1.5 flex-wrap">
              <a
                href={item.latest_writeback?.manual_upload_url || DEFAULT_MANUAL_UPLOAD_URL}
                target="_blank"
                rel="noreferrer"
                className="px-2.5 py-1 text-xs font-medium bg-amber-500 text-white rounded hover:bg-amber-600 flex items-center gap-1"
              >
                <span>↗</span>
                {t('mainImageWorkbench.actions.goToQianniuPublish', '前往千牛发布')}
              </a>
              <button
                data-testid="action-publish-btn"
                onClick={() => handleReadback(item)}
                disabled={isBusy}
                className="px-2.5 py-1 text-xs font-medium bg-emerald-600 text-white rounded hover:bg-emerald-700 disabled:opacity-50"
              >
                {isBusy ? t('mainImageWorkbench.actions.verifying', '正在回读…') : t('mainImageWorkbench.actions.confirmPublishedAndReadback', '已发布，验证回读')}
              </button>
            </div>
            {/* 4. pendingPublishNotice rendered inline in table row instead of dead modal */}
            <div className="text-[10px] text-amber-800 bg-amber-50 border border-amber-200 rounded p-1 leading-tight mt-0.5">
              {t('mainImageWorkbench.humanReview.pendingPublishNotice', '千牛提示：已在千牛素材位落位，请前往千牛页面点击「发布」，确认生效后再点击「已发布，验证回读」。未发布直接刷新会导致落位丢失！')}
            </div>
          </div>
        )}

        {item.status === 'readback_checking' && (
          <span className="text-xs text-indigo-600 flex items-center gap-1">
            <span className="animate-spin inline-block">⟳</span>
            {t('mainImageWorkbench.status.readback_checking', '回读中')}
          </span>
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

        {item.status === 'done' && (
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
                items.map(item => {
                  const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
                  const isChecked = selectedIds.has(item.id)
                  const candidateReview = candidate?.ai_review as Record<string, unknown> | null
                  const rejectReason =
                    item.last_error ||
                    item.reject_reason ||
                    (typeof candidateReview?.reject_reason === 'string' ? candidateReview.reject_reason : null)

                  // Resolve real AI review verdict (never hardcode)
                  const aiReview = (candidate?.ai_review as AIReviewResult | null) || null
                  const verdict = aiReview?.verdict || (item.status === 'ai_rejected' ? 'reject' : item.status === 'pending_human_review' ? 'needs_human' : undefined)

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

                      {/* Source 1:1 Images (thumbnails) with localized alt */}
                      <td className="py-3 px-3 align-middle">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          {item.source_images && item.source_images.length > 0 ? (
                            item.source_images.slice(0, 5).map((img: unknown, idx) => {
                              const entry = img as Record<string, unknown> | string
                              const url = typeof entry === 'string' ? entry : String(entry?.url || entry?.src || entry?.picture_path || '')
                              return (
                                <img
                                  key={idx}
                                  src={url}
                                  alt={t('mainImageWorkbench.table.originalImageAlt', { index: idx + 1, defaultValue: `原图 ${idx + 1}` })}
                                  className="w-10 h-10 object-cover rounded border border-gray-200 bg-gray-100 shrink-0"
                                />
                              )
                            })
                          ) : (
                            <span className="text-gray-400 text-[11px]">{t('mainImageWorkbench.table.noOriginalImages', '暂无原图')}</span>
                          )}
                        </div>
                      </td>

                      {/* Current Candidate 3:4 Image & Slot State with localized alt */}
                      <td className="py-3 px-3 align-middle">
                        <div className="flex items-center gap-2">
                          {candidate?.download_url || candidate?.image_url || candidate?.image_path ? (
                            <div className="relative group w-12 h-16 rounded overflow-hidden border border-gray-300 bg-gray-100 shadow-sm shrink-0">
                              <img
                                src={candidate.download_url || candidate.image_url || candidate.image_path}
                                alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                                className="w-full h-full object-cover"
                              />
                              {item.status === 'pending_human_review' && (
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
                          <div className="text-[10px] text-gray-400 flex flex-col">
                            <span className="font-mono text-gray-500">{t('mainImageWorkbench.table.qianniu34Slot', '千牛 3:4 位')}</span>
                            <span className={`px-1 py-0.5 rounded text-[9px] w-fit font-medium mt-0.5 ${
                              item.current_3_4_images && item.current_3_4_images.length > 0
                                ? 'bg-green-50 text-green-700 border border-green-200'
                                : 'bg-gray-100 text-gray-500 border border-gray-200'
                            }`}>
                              {item.current_3_4_images && item.current_3_4_images.length > 0
                                ? t('mainImageWorkbench.table.slotFilled', '已填')
                                : t('mainImageWorkbench.table.slotEmpty', '空位')}
                            </span>
                          </div>
                        </div>
                      </td>

                      {/* Status & Latest Reason / Real AI Verdict */}
                      <td className="py-3 px-3 align-middle">
                        <div className="flex flex-col gap-1">
                          <div>{renderStatusBadge(item)}</div>
                          {item.status === 'ai_rejected' && rejectReason && (
                            <div className="text-[11px] text-rose-600 line-clamp-2">
                              {t('mainImageWorkbench.table.reasonPrefix', '原因：')}{rejectReason}
                            </div>
                          )}
                          {item.status === 'pending_human_review' && (
                            <div className="text-[11px] font-medium text-purple-700">
                              {verdict === 'pass'
                                ? t('mainImageWorkbench.table.aiPassedPrefix', 'AI：通过')
                                : t('mainImageWorkbench.table.aiNeedsHumanPrefix', 'AI：需要人工检查')}
                            </div>
                          )}
                          {item.status === 'readback_failed' && (item.last_error || item.latest_writeback?.error) && (
                            <div className="text-[11px] text-red-600 line-clamp-2">
                              {t('mainImageWorkbench.table.evidencePrefix', '证据：')}{item.last_error || item.latest_writeback?.error}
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
      {reviewItem && (() => {
        const candidate = reviewItem.latest_candidate || reviewItem.current_candidate || reviewItem.candidates?.[0]
        const aiReview = (candidate?.ai_review as AIReviewResult | null) || null
        const verdict = aiReview?.verdict || (reviewItem.status === 'pending_human_review' ? 'needs_human' : undefined)
        const isReadOnly = reviewItem.status === 'done'

        return (
          <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
            <div className="bg-white rounded-xl shadow-2xl max-w-2xl w-full max-h-[90vh] flex flex-col overflow-hidden animate-in fade-in duration-150">
              {/* Header */}
              <div className="p-4 border-b border-gray-200 flex items-center justify-between bg-gray-50">
                <div className="min-w-0 pr-4">
                  <h3 className="font-semibold text-gray-900 text-sm">
                    {isReadOnly
                      ? t('mainImageWorkbench.humanReview.viewResultTitle', '查看结果（只读）')
                      : t('mainImageWorkbench.humanReview.title', '人工看图审核')}
                  </h3>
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
                {/* Official specs notice */}
                <div className="p-2.5 bg-amber-50 rounded-lg border border-amber-200 text-amber-800 text-[11px] flex flex-col gap-1">
                  <div className="flex items-center gap-1.5 font-medium">
                    <span>ℹ</span>
                    <span>{t('mainImageWorkbench.humanReview.constraintOfficial', '官方规格：宽高比 3:4，推荐尺寸 1440×1920，至多上传 5 张；文件大小 ≤ 20MB，尺寸 ≥ 200px')}</span>
                  </div>
                </div>

                {/* Images comparison: 1:1 original vs 3:4 candidate with localized alt */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-gray-50 p-3 rounded-lg border border-gray-200">
                  <div>
                    <div className="font-medium text-gray-700 mb-2">{t('mainImageWorkbench.humanReview.originalSection', '原 1:1 主图（最多 5 张）')}</div>
                    <div className="flex flex-wrap gap-2">
                      {reviewItem.source_images && reviewItem.source_images.length > 0 ? (
                        reviewItem.source_images.slice(0, 5).map((img: unknown, idx) => {
                          const entry = img as Record<string, unknown> | string
                          const url = typeof entry === 'string' ? entry : String(entry?.url || entry?.src || entry?.picture_path || '')
                          return (
                            <div key={idx} className="flex flex-col items-center">
                              <img
                                src={url}
                                alt={t('mainImageWorkbench.table.originalImageAlt', { index: idx + 1, defaultValue: `原图 ${idx + 1}` })}
                                className="w-16 h-16 object-cover rounded border border-gray-200 bg-white"
                              />
                              <span className="text-[9px] text-gray-400 mt-0.5">#{idx + 1}</span>
                            </div>
                          )
                        })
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
                          <div key={cand.candidate_id || cand.id || idx} className="w-16 h-22 rounded border border-gray-300 overflow-hidden bg-white shadow-sm flex flex-col shrink-0">
                            <img
                              src={cand.download_url || cand.image_url || cand.image_path}
                              alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                              className="w-full h-full object-cover flex-1"
                            />
                            <span className="text-[9px] text-gray-600 bg-gray-100 text-center py-0.5">#{idx + 1}</span>
                          </div>
                        ))}
                      </div>
                    ) : candidate?.download_url || candidate?.image_url || candidate?.image_path ? (
                      <div className="w-28 h-38 rounded border border-gray-300 overflow-hidden bg-white shadow-sm flex flex-col">
                        <img
                          src={candidate.download_url || candidate.image_url || candidate.image_path}
                          alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                          className="w-full h-full object-cover flex-1"
                        />
                        <span className="text-[9px] text-gray-600 bg-gray-100 text-center py-0.5">#1</span>
                      </div>
                    ) : (
                      <div className="text-gray-400">{t('mainImageWorkbench.table.noCandidateImage', '暂无候选图')}</div>
                    )}
                  </div>
                </div>

                {/* AI Review Results (Dynamic, never hardcoded) */}
                <div className={`p-3 rounded-lg border ${
                  verdict === 'pass'
                    ? 'bg-green-50/60 border-green-200 text-green-900'
                    : verdict === 'reject'
                      ? 'bg-rose-50/60 border-rose-200 text-rose-900'
                      : 'bg-purple-50/60 border-purple-200 text-purple-900'
                }`}>
                  <div className="font-semibold mb-1.5 flex items-center gap-1.5">
                    <span>{verdict === 'pass' ? '✓' : verdict === 'reject' ? '✕' : 'ℹ'}</span>
                    <span>
                      {verdict === 'pass'
                        ? t('mainImageWorkbench.humanReview.aiReviewPassed', 'AI 审核：通过')
                        : verdict === 'reject'
                          ? t('mainImageWorkbench.humanReview.aiReviewRejected', 'AI 审核：未通过')
                          : verdict === 'needs_human'
                            ? t('mainImageWorkbench.humanReview.aiReviewNeedsHuman', 'AI 审核：需要人工检查')
                            : t('mainImageWorkbench.humanReview.aiReviewEmpty', '未执行 AI 审核，需人工核对')}
                    </span>
                  </div>

                  {/* 4. Only render check items when real AI vision checks exist; else show empty notice */}
                  {aiReview?.vision?.checks && aiReview.vision.checks.length > 0 ? (
                    <ul className="space-y-1 list-none pl-0">
                      {aiReview.vision.checks.map(chk => (
                        <li key={chk.key} className="flex items-center gap-1.5">
                          <span className={chk.passed === true ? 'text-green-600' : chk.passed === false ? 'text-red-600 font-bold' : 'text-amber-600'}>
                            {chk.passed === true ? '✓' : chk.passed === false ? '✗' : '?'}
                          </span>
                          <span>{t(`mainImageWorkbench.visionChecks.${chk.key}`, chk.key)}</span>
                          {chk.reason && <span className="text-gray-500 text-[10px]">({chk.reason})</span>}
                        </li>
                      ))}
                    </ul>
                  ) : aiReview?.reasons && aiReview.reasons.length > 0 ? (
                    <ul className="space-y-1 list-disc list-inside">
                      {aiReview.reasons.map((r, idx) => (
                        <li key={idx}>{r}</li>
                      ))}
                    </ul>
                  ) : (
                    <div className="text-purple-700 italic text-[11px]">
                      {t('mainImageWorkbench.humanReview.aiReviewEmpty', '未执行 AI 审核，需人工核对')}
                    </div>
                  )}
                </div>

                {/* 3 Manual Checkboxes (Only enabled in non-read-only review) */}
                {!isReadOnly && (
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
                )}

                {/* Feedback note for reject (Only in non-read-only review) */}
                {!isReadOnly && (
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
                )}
              </div>

              {/* Footer actions: in read-only mode, only show Close; otherwise show Reject/Approve */}
              <div className="p-4 border-t border-gray-200 bg-gray-50 flex items-center justify-between">
                {!isReadOnly ? (
                  <>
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
                  </>
                ) : (
                  <div className="flex justify-end w-full">
                    <button
                      onClick={() => setReviewItem(null)}
                      className="px-4 py-1.5 text-xs font-medium text-gray-700 bg-white border border-gray-300 rounded-lg hover:bg-gray-50"
                    >
                      {t('mainImageWorkbench.humanReview.close', '关闭')}
                    </button>
                  </div>
                )}
              </div>
            </div>
          </div>
        )
      })()}

      {/* Reject reason dialog */}
      {reasonItem && (
        <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
          <div className="bg-white rounded-xl shadow-xl max-w-md w-full p-4 space-y-3">
            <h3 className="font-semibold text-gray-900 text-sm">{t('mainImageWorkbench.actions.viewReason', '查看原因')}</h3>
            <div className="p-3 bg-rose-50 text-rose-800 rounded-lg border border-rose-200 text-xs break-words">
              {reasonItem.last_error ||
                reasonItem.reject_reason ||
                (typeof (reasonItem.latest_candidate?.ai_review as Record<string, unknown> | null)?.reject_reason === 'string'
                  ? ((reasonItem.latest_candidate?.ai_review as Record<string, unknown>).reject_reason as string)
                  : null) ||
                t('common.none', '无')}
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

      {/* Readback failure evidence dialog (Safely stringifies snapshots) */}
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
                {evidenceItem.latest_writeback?.error || evidenceItem.last_error || evidenceItem.error || t('common.none', '无')}
              </div>
              {evidenceItem.latest_writeback?.before_snapshot && (
                <div>
                  <span className="font-medium">{t('mainImageWorkbench.honest.before', '补图前快照')}：</span>
                  <pre className="font-mono text-[11px] bg-white/70 p-1 rounded mt-0.5 overflow-x-auto whitespace-pre-wrap">
                    {formatSnapshot(evidenceItem.latest_writeback.before_snapshot)}
                  </pre>
                </div>
              )}
              {evidenceItem.latest_writeback?.after_snapshot && (
                <div>
                  <span className="font-medium">{t('mainImageWorkbench.honest.after', '回读后快照')}：</span>
                  <pre className="font-mono text-[11px] bg-white/70 p-1 rounded mt-0.5 overflow-x-auto whitespace-pre-wrap">
                    {formatSnapshot(evidenceItem.latest_writeback.after_snapshot)}
                  </pre>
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
