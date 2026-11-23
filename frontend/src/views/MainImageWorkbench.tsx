import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import {
  main34Api,
  runMain34GenerateAndReview,
  type Main34BannerNotice,
  type Main34ReviewLoopEntry,
} from '../api'
import type {
  Store,
  Main34Item,
  Main34Counts,
} from '../types'
import { HumanReviewModal } from '../components/mainImageWorkbench/HumanReviewModal'
import { WorkbenchRow } from '../components/mainImageWorkbench/WorkbenchRow'
import { ReasonModal, EvidenceModal } from '../components/mainImageWorkbench/WorkbenchModals'
import { WorkbenchStatsBar } from '../components/mainImageWorkbench/WorkbenchStatsBar'

const INITIAL_COUNTS: Main34Counts = {
  missing_3_4: 0, generating: 0, ai_rejected: 0,
  pending_human_review: 0, pending_writeback: 0, readback_failed: 0, done: 0,
}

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

function ButtonSpinner() {
  return (
    <span
      aria-hidden="true"
      className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin shrink-0"
    />
  )
}

export function MainImageWorkbench({
  store,
  onOpenTask,
  className = '',
}: MainImageWorkbenchProps) {
  const { t } = useTranslation()

  const [items, setItems] = useState<Main34Item[]>([])
  const [counts, setCounts] = useState<Main34Counts>(INITIAL_COUNTS)
  const [lastScannedAt, setLastScannedAt] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())

  const [bannerNotice, setBannerNotice] = useState<Main34BannerNotice | null>(null)
  const [batchProgress, setBatchProgress] = useState<{ submitted: number; total: number } | null>(null)
  const [reviewLoops, setReviewLoops] = useState<Record<string, Main34ReviewLoopEntry>>({})

  const [reviewItem, setReviewItem] = useState<Main34Item | null>(null)
  const [evidenceItem, setEvidenceItem] = useState<Main34Item | null>(null)
  const [reasonItem, setReasonItem] = useState<Main34Item | null>(null)
  const [actionLoading, setActionLoading] = useState<Record<string, boolean>>({})

  const inFlightActionsRef = useRef<Set<string>>(new Set())
  const mountedRef = useRef(true)
  const activeStoreIdRef = useRef(store.id)

  const [humanChecks, setHumanChecks] = useState({ check1: false, check2: false, check3: false })
  const [rejectNote, setRejectNote] = useState('')
  const [submittingReview, setSubmittingReview] = useState(false)

  const abortCtrlRef = useRef<AbortController | null>(null)
  const requestIdRef = useRef(0)

  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])

  // P2-3: 300ms debounce on search query to avoid firing on every keystroke
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(searchQuery), 300)
    return () => clearTimeout(timer)
  }, [searchQuery])

  // Reset filter/selection when switching stores
  useEffect(() => {
    activeStoreIdRef.current = store.id
    abortCtrlRef.current?.abort()
    inFlightActionsRef.current.clear()
    setItems([])
    setLastScannedAt(null)
    setSelectedIds(new Set())
    setStatusFilter('all')
    setSearchQuery('')
    setDebouncedQuery('')
    setBannerNotice(null)
    setBatchProgress(null)
    setReviewLoops({})
    setReviewItem(null)
    setEvidenceItem(null)
    setReasonItem(null)
    setActionLoading({})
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

  const patchItemInList = useCallback((updated: Main34Item) => {
    setItems(prev => prev.map(row => (row.id === updated.id ? updated : row)))
  }, [])

  const updateReviewLoop = useCallback((itemId: string, entry: Main34ReviewLoopEntry | null) => {
    setReviewLoops(prev => {
      if (!entry) {
        if (!(itemId in prev)) return prev
        const next = { ...prev }
        delete next[itemId]
        return next
      }
      return { ...prev, [itemId]: entry }
    })
  }, [])

  const withRowAction = async (
    itemId: string,
    label: string,
    fn: (targetStoreId: string) => Promise<void>,
    refreshOnError = false,
  ) => {
    if (inFlightActionsRef.current.has(itemId)) return
    const targetStoreId = store.id
    inFlightActionsRef.current.add(itemId)
    try {
      setActionLoading(prev => ({ ...prev, [itemId]: true }))
      setBannerNotice(null)
      await fn(targetStoreId)
    } catch (err: unknown) {
      console.error(`Failed to ${label}:`, err)
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
        if (refreshOnError) await loadData()
      }
    } finally {
      inFlightActionsRef.current.delete(itemId)
      if (mountedRef.current) setActionLoading(prev => ({ ...prev, [itemId]: false }))
    }
  }

  // 1. Initial generation uses /generate; Retrying rejected items uses /retry; ai_reviewing continues into /ai-review
  const handleGenerateOrRetry = (item: Main34Item) =>
    withRowAction(
      item.id,
      'generate/retry item',
      async targetStoreId => {
        const outcome = await runMain34GenerateAndReview(targetStoreId, item, {
          isActive: () => mountedRef.current && activeStoreIdRef.current === targetStoreId,
          onItemUpdate: patchItemInList,
          onReviewLoopChange: updateReviewLoop,
        })
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        if (outcome?.notice) setBannerNotice(outcome.notice)
        await loadData()
      },
      true,
    )

  // P2-2: Batch generation reports submitted and skipped counts explicitly + live progress
  const handleBatchGenerate = async () => {
    if (selectedIds.size === 0 || batchProgress !== null) return
    const targetStoreId = store.id
    const selectedItems = items.filter(i => selectedIds.has(i.id))
    const eligibleItems = selectedItems.filter(
      i =>
        i.status === 'missing_3_4' ||
        i.status === 'unscanned' ||
        i.status === 'ai_rejected' ||
        i.status === 'human_rejected' ||
        i.status === 'skipped',
    )
    const skippedCount = selectedItems.length - eligibleItems.length

    if (eligibleItems.length === 0) {
      if (skippedCount > 0) {
        setBannerNotice({
          type: 'info',
          text: t('mainImageWorkbench.batchNotice.allSkipped', {
            count: skippedCount,
            defaultValue: `所选 ${skippedCount} 件商品当前状态均不支持生成操作`,
          }),
        })
      }
      setSelectedIds(new Set())
      return
    }

    const totalEligible = eligibleItems.length
    const batchBusyPatch: Record<string, boolean> = {}
    for (const item of eligibleItems) {
      batchBusyPatch[item.id] = true
      inFlightActionsRef.current.add(item.id)
    }

    try {
      setLoading(true)
      setBannerNotice(null)
      setBatchProgress({ submitted: 0, total: totalEligible })
      setActionLoading(prev => ({ ...prev, ...batchBusyPatch }))

      const errors: string[] = []
      const loopNotices: Main34BannerNotice[] = []
      let submittedCount = 0

      await Promise.all(
        eligibleItems.map(async item => {
          try {
            const outcome = await runMain34GenerateAndReview(targetStoreId, item, {
              isActive: () => mountedRef.current && activeStoreIdRef.current === targetStoreId,
              onItemUpdate: patchItemInList,
              onDispatched: () => {
                submittedCount++
                setBatchProgress(prev => (prev ? { ...prev, submitted: prev.submitted + 1 } : null))
              },
              onReviewLoopChange: updateReviewLoop,
            })
            if (outcome?.notice) {
              if (outcome.notice.type === 'error') errors.push(`${item.item_id}: ${outcome.notice.text}`)
              else loopNotices.push(outcome.notice)
            }
          } catch (e: unknown) {
            errors.push(`${item.item_id}: ${e instanceof Error ? e.message : String(e)}`)
          } finally {
            inFlightActionsRef.current.delete(item.id)
            if (mountedRef.current) setActionLoading(prev => ({ ...prev, [item.id]: false }))
          }
        }),
      )

      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      const partialText = skippedCount > 0
        ? t('mainImageWorkbench.batchNotice.partial', {
            submitted: submittedCount,
            skipped: skippedCount,
            defaultValue: `已提交 ${submittedCount} 件，跳过 ${skippedCount} 件（状态不允许）`,
          })
        : ''
      if (errors.length > 0) {
        setBannerNotice({
          type: 'error',
          text: errors.slice(0, 3).join('; ') + (partialText ? ` · ${partialText}` : ''),
        })
      } else if (submittedCount > 0 && skippedCount > 0) {
        setBannerNotice({ type: 'info', text: partialText })
      } else if (loopNotices.length === 1 && submittedCount === 1) {
        setBannerNotice(loopNotices[0])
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
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
      }
    } finally {
      for (const item of eligibleItems) inFlightActionsRef.current.delete(item.id)
      if (mountedRef.current) {
        setBatchProgress(null)
        setLoading(false)
      }
    }
  }

  const handleWriteback = (item: Main34Item) => {
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    return withRowAction(item.id, 'write back to Qianniu', async targetStoreId => {
      const res = await main34Api.writeback(targetStoreId, item.item_id, {
        candidate_id: candidate?.candidate_id || candidate?.id,
      })
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'info',
          text: res.gate?.detail || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要滑块验证或人工确认，系统已为您准备好合规图片：'),
        })
      }
      await loadData()
    })
  }

  const handleReadback = (item: Main34Item) => {
    const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
    return withRowAction(item.id, 'readback from Qianniu', async targetStoreId => {
      const res = await main34Api.readback(targetStoreId, item.item_id, {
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
    })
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

  const toggleSelectAll = () =>
    setSelectedIds(selectedIds.size === items.length && items.length > 0 ? new Set() : new Set(items.map(i => i.id)))

  const toggleSelectItem = (id: string) =>
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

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

  const isBatchRunning = batchProgress !== null
  const batchProgressPct = batchProgress && batchProgress.total > 0
    ? Math.round((batchProgress.submitted / batchProgress.total) * 100)
    : 0
  const batchSubmittingText = batchProgress
    ? t('mainImageWorkbench.actions.batchSubmitting', {
        submitted: batchProgress.submitted,
        total: batchProgress.total,
        defaultValue: `已提交 ${batchProgress.submitted} / 共 ${batchProgress.total}`,
      })
    : ''
  const activeReviewLoopList = Object.values(reviewLoops)

  return (
    <div className={`flex flex-col h-full min-h-0 bg-gray-50 overflow-y-auto ${className}`}>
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
            type="button"
            onClick={() => setBannerNotice(null)}
            className="text-gray-400 hover:text-gray-700 font-bold ml-2 text-sm leading-none"
          >
            ✕
          </button>
        </div>
      )}

      {/* Live AI review & auto-retry banner */}
      {activeReviewLoopList.length > 0 && (
        <div
          data-testid="ai-review-loop-banner"
          className="px-4 py-2 bg-indigo-50 border-b border-indigo-200 text-indigo-900 text-xs shrink-0 space-y-1"
        >
          {activeReviewLoopList.map(entry => (
            <div key={entry.itemId} className="flex items-center gap-2">
              <ButtonSpinner />
              <span>
                {entry.phase === 'auto_retrying'
                  ? t('mainImageWorkbench.aiLoop.autoRetrying', {
                      title: entry.title || entry.itemCode,
                      retry: entry.retryCount,
                      max: entry.maxRetries,
                      reason: entry.reason || '',
                      defaultValue: `${entry.title || entry.itemCode}：AI 驳回，自动重试 ${entry.retryCount}/${entry.maxRetries}${entry.reason ? `（${entry.reason}）` : ''}，正在重新审核…`,
                    })
                  : t('mainImageWorkbench.aiLoop.reviewing', {
                      title: entry.title || entry.itemCode,
                      defaultValue: `${entry.title || entry.itemCode}：正在 AI 审核…`,
                    })}
              </span>
            </div>
          ))}
        </div>
      )}

      {/* Batch progress bar */}
      {batchProgress && (
        <div
          data-testid="batch-progress-banner"
          className="px-4 py-2 bg-indigo-50 border-b border-indigo-200 text-indigo-900 text-xs shrink-0 space-y-1.5"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-medium">
              <ButtonSpinner />
              {t('mainImageWorkbench.batchProgress', {
                submitted: batchProgress.submitted,
                total: batchProgress.total,
                defaultValue: `正在批量提交：已提交 ${batchProgress.submitted} / 共 ${batchProgress.total} 件`,
              })}
            </span>
            <span className="tabular-nums text-[11px] font-medium text-indigo-700">
              {batchProgressPct}%
            </span>
          </div>
          <div className="w-full h-1.5 bg-indigo-100 rounded-full overflow-hidden">
            <div
              className="h-full bg-indigo-600 transition-all duration-150"
              style={{ width: `${batchProgressPct}%` }}
            />
          </div>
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
              type="button"
              onClick={handleScan}
              disabled={scanning}
              className="px-3 py-1.5 text-xs font-medium bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 flex items-center gap-1.5 disabled:opacity-50 shadow-sm whitespace-nowrap"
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
              type="button"
              onClick={handleBatchGenerate}
              disabled={selectedIds.size === 0 || loading || isBatchRunning}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed shadow-sm whitespace-nowrap"
            >
              {isBatchRunning && <ButtonSpinner />}
              {isBatchRunning ? batchSubmittingText : t('mainImageWorkbench.startProcessing', '开始处理')}
            </button>
          </div>
        </div>

        {/* 5.3 Equal-height Statistics Cards */}
        <WorkbenchStatsBar
          counts={counts}
          statusFilter={statusFilter}
          onSelectStatus={setStatusFilter}
        />
      </div>

      {/* 5.2 Filters & Search bar */}
      <div className="px-4 py-3 bg-white border-b border-gray-200 shrink-0">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {filterButtons.map(btn => (
              <button
                key={btn.key}
                type="button"
                data-testid={`filter-btn-${btn.key}`}
                onClick={() => setStatusFilter(btn.key)}
                className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors whitespace-nowrap ${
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
            <span className="text-xs text-gray-500 whitespace-nowrap">
              {t('mainImageWorkbench.selectedCount', { count: selectedIds.size, defaultValue: `已选 ${selectedIds.size} 件` })}
            </span>
            <button
              type="button"
              onClick={handleBatchGenerate}
              disabled={selectedIds.size === 0 || loading || isBatchRunning}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
            >
              {isBatchRunning && <ButtonSpinner />}
              {isBatchRunning ? batchSubmittingText : t('mainImageWorkbench.batchGenerate', '批量生成')}
            </button>
          </div>
        </div>

        <div className="mt-2.5">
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

      {/* 5.2 / 5.4 Full-bleed & Scrollable Item Table */}
      <div className="flex-1 min-h-[300px] p-3 flex flex-col">
        <div className="w-full flex-1 min-h-0 bg-white rounded-lg border border-gray-200 shadow-sm flex flex-col overflow-hidden">
          <div
            tabIndex={0}
            role="region"
            aria-label={t('mainImageWorkbench.table.regionLabel', '商品主图补齐列表')}
            className="flex-1 min-h-0 overflow-auto focus:outline-none"
          >
            <table className="w-full min-w-[672px] table-fixed border-separate border-spacing-0 text-left text-xs">
              <colgroup>
                <col className="w-8" />
                <col className="w-auto" />
                <col className="w-[96px]" />
                <col className="w-[172px]" />
                <col className="w-[132px]" />
                <col className="w-[128px]" />
              </colgroup>
              <thead className="sticky top-0 z-10 bg-gray-50 text-gray-600 font-medium">
                <tr>
                  <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                    <input
                      type="checkbox"
                      checked={selectedIds.size === items.length && items.length > 0}
                      onChange={toggleSelectAll}
                      className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                    />
                  </th>
                  <th className="py-2.5 px-2.5 border-b border-gray-200 whitespace-nowrap">
                    {t('mainImageWorkbench.table.item', '商品')}
                  </th>
                  <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                    {t('mainImageWorkbench.table.originalImages', '原 1:1 主图')}
                  </th>
                  <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                    {t('mainImageWorkbench.table.candidateImage', '候选 3:4')}
                  </th>
                  <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                    {t('mainImageWorkbench.table.status', '状态')}
                  </th>
                  <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                    {t('mainImageWorkbench.table.actions', '操作')}
                  </th>
                </tr>
              </thead>
              <tbody>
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
          {items.length > 0 && (
            <div className="px-3 py-2 border-t border-gray-100 bg-gray-50/70 text-[11px] text-gray-500 shrink-0 flex items-center justify-between">
              <span>
                {t('mainImageWorkbench.table.totalItems', {
                  count: items.length,
                  defaultValue: `共 ${items.length} 件商品`,
                })}
              </span>
            </div>
          )}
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
