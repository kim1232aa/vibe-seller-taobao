import { useTranslation } from 'react-i18next'
import type { Main34BannerNotice, Main34ReviewLoopEntry } from '../../api'
import type { BatchJobOut, Main34Counts, Main34Item, ScanJobOut } from '../../types'
import { batchJobSlotStats } from './batchJobHelpers'
import { DirectWritebackBatch, type DirectWritebackBatchProps } from './DirectWritebackBatch'
import { scanJobProgressPct, scanJobProgressText } from './scanJobHelpers'
import { WorkbenchStatsBar } from './WorkbenchStatsBar'
import { modelOptionLabel, reviewModelOptions } from './workbenchOptions'
import { modelAspectFeedback } from './modelAspectFeedback'

function SpinnerIcon() {
  return (
    <span
      aria-hidden="true"
      className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin shrink-0"
    />
  )
}

export interface WorkbenchToolbarProps {
  storeName: string
  lastScannedText: string
  scanning: boolean
  loading: boolean
  counts: Main34Counts
  statusFilter: string
  setStatusFilter: (status: string) => void
  shelfStatusFilter?: string
  setShelfStatusFilter?: (shelf: string) => void
  shelfCounts?: Record<string, number>
  searchQuery: string
  setSearchQuery: (q: string) => void
  onCommitSearch: (q: string) => void
  selectedCount: number
  onClearSelection?: () => void
  isBatchRunning: boolean
  batchProgress: { submitted: number; total: number } | null
  activeBatchJob?: BatchJobOut | null
  cancellingBatch?: boolean
  onCancelBatch?: () => void
  batchSubmittingText: string
  aiModel: string
  setAiModel: (value: string) => void
  /** Ids discovered from configured gateways / server settings. */
  generationModelIds?: string[]
  /** Display names for `<id>:` model prefixes added in Settings. */
  providerNames?: Record<string, string>
  /** Human-readable display labels from gateway `display_name` metadata. */
  modelLabels?: Record<string, string>
  defaultGenerationModel?: string
  /** Review ids discovered from configured gateways / server settings. */
  reviewModelIds?: string[]
  modelsLoading?: boolean
  onRefreshModels?: () => void
  /** Opens Settings → AI → workbench models. */
  onManageModels?: () => void
  reviewModel: string
  setReviewModel: (value: string) => void
  bannerNotice: Main34BannerNotice | null
  onDismissBanner: () => void
  onLocateBlocked?: (item: Main34Item) => void
  onReviewBlocked?: (item: Main34Item) => void
  reviewLoops: Main34ReviewLoopEntry[]
  activeScanJob?: ScanJobOut | null
  cancellingScan?: boolean
  onCancelScan?: () => void
  openingBrowser?: boolean
  onOpenBrowser?: () => void
  captchaBusy?: boolean
  onSolveCaptcha?: () => void
  onScan: () => void
  onBatchGenerate: () => void
  onBatchClearCandidates?: () => void
  /** Approve every selected item that is waiting for human review. */
  onBatchApprove?: () => void
  /** Write every selected item that is waiting for writeback back to Qianniu. */
  onBatchWriteback?: () => void
  directWritebackBatch?: DirectWritebackBatchProps
}

export function WorkbenchToolbar({
  storeName,
  lastScannedText,
  scanning,
  loading,
  counts,
  statusFilter,
  setStatusFilter,
  shelfStatusFilter = 'all',
  setShelfStatusFilter,
  shelfCounts,
  searchQuery,
  setSearchQuery,
  onCommitSearch,
  selectedCount,
  onClearSelection,
  isBatchRunning,
  batchProgress,
  activeBatchJob,
  cancellingBatch = false,
  onCancelBatch,
  batchSubmittingText,
  aiModel,
  setAiModel,
  generationModelIds,
  providerNames,
  modelLabels,
  defaultGenerationModel,
  reviewModelIds,
  modelsLoading = false,
  onRefreshModels,
  onManageModels,
  reviewModel,
  setReviewModel,
  bannerNotice,
  onDismissBanner,
  onLocateBlocked,
  onReviewBlocked,
  reviewLoops,
  activeScanJob = null,
  cancellingScan = false,
  onCancelScan,
  openingBrowser = false,
  onOpenBrowser,
  captchaBusy = false,
  onSolveCaptcha,
  onScan,
  onBatchGenerate,
  onBatchClearCandidates,
  onBatchApprove,
  onBatchWriteback,
  directWritebackBatch,
}: WorkbenchToolbarProps) {
  const { t } = useTranslation()

  const filterButtons = [
    { key: 'all', label: t('mainImageWorkbench.filters.all', '全部') },
    { key: 'missing_3_4', label: t('mainImageWorkbench.filters.missing_3_4', '缺 3:4') },
    { key: 'ai_rejected', label: t('mainImageWorkbench.filters.ai_rejected', 'AI 驳回') },
    { key: 'pending_human_review', label: t('mainImageWorkbench.filters.pending_human_review', '待人工看图') },
    { key: 'human_rejected', label: t('mainImageWorkbench.filters.human_rejected', '已退回') },
    { key: 'pending_writeback', label: t('mainImageWorkbench.filters.pending_writeback', '待补图') },
    { key: 'done', label: t('mainImageWorkbench.filters.done', '已完成') },
    { key: 'readback_failed', label: t('mainImageWorkbench.filters.readback_failed', '失败') },
    { key: 'skipped', label: t('mainImageWorkbench.filters.skipped', '已跳过') },
  ]

  const shelfFilterButtons = [
    { key: 'all', label: t('mainImageWorkbench.shelfFilters.all', '全部'), count: shelfCounts?.total },
    { key: 'on_sale', label: t('mainImageWorkbench.shelfFilters.on_sale', '出售中'), count: shelfCounts?.on_sale },
    { key: 'in_stock', label: t('mainImageWorkbench.shelfFilters.in_stock', '仓库中'), count: shelfCounts?.in_stock },
    { key: 'delisted', label: t('mainImageWorkbench.shelfFilters.delisted', '已下架'), count: shelfCounts?.delisted },
  ]

  const sizeHint = modelAspectFeedback(t, aiModel || defaultGenerationModel, '3:4')
  const reviewOptions = reviewModelOptions(reviewModelIds, providerNames, modelLabels)

  const batchJobStats = activeBatchJob ? batchJobSlotStats(activeBatchJob) : null
  const batchProgressPct = batchJobStats
    ? batchJobStats.pct
    : batchProgress && batchProgress.total > 0
      ? Math.round((batchProgress.submitted / batchProgress.total) * 100)
      : 0

  return (
    <>
      {bannerNotice && (
        <div
          role={bannerNotice.type === 'error' ? 'alert' : 'status'}
          className={`p-3 border-b text-xs flex items-center justify-between shrink-0 ${
            bannerNotice.type === 'error'
              ? 'bg-red-50 border-red-200 text-red-800'
              : bannerNotice.type === 'success'
                ? 'bg-green-50 border-green-200 text-green-800'
                : 'bg-indigo-50 border-indigo-200 text-indigo-800'
          }`}
        >
          {!bannerNotice.summary && !bannerNotice.details?.length ? <span>{bannerNotice.text}</span> : (
          <div className="min-w-0 space-y-1 break-words">
            {bannerNotice.text && <p>{bannerNotice.text}</p>}
            {bannerNotice.summary && <p className="font-medium">{bannerNotice.summary}</p>}
            {bannerNotice.details?.length ? (
              <ul className="max-h-40 space-y-1.5 overflow-y-auto">
                {bannerNotice.details.map(({ id, text, item, locateOnly }) => (
                  <li key={id}>
                    <span>{text}</span>
                    {item && !locateOnly && (item.status === 'pending_human_review' || item.status === 'ai_rejected') && onReviewBlocked && (
                      <button type="button" onClick={() => onReviewBlocked(item)} className="ml-2 underline">
                        {t('mainImageWorkbench.actions.review')}
                      </button>
                    )}
                    {item && onLocateBlocked && (
                      <button type="button" onClick={() => onLocateBlocked(item)} className="ml-2 underline">
                        {t('mainImageWorkbench.guidance.locateItem')}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
          )}
          <button
            type="button"
            onClick={onDismissBanner}
            aria-label={t('mainImageWorkbench.guidance.dismissNotice')}
            className="text-gray-400 hover:text-gray-700 font-bold ml-2 text-sm leading-none"
          >
            ✕
          </button>
        </div>
      )}

      {reviewLoops.length > 0 && (
        <div
          data-testid="ai-review-loop-banner"
          className="px-4 py-2 bg-indigo-50 border-b border-indigo-200 text-indigo-900 text-xs shrink-0 space-y-1"
        >
          {reviewLoops.map(entry => (
            <div key={entry.itemId} className="flex items-center gap-2">
              <SpinnerIcon />
              <span>
                {entry.phase === 'auto_retrying'
                  ? t('mainImageWorkbench.aiLoop.autoRetrying', {
                      title: entry.title || entry.itemCode,
                      retry: entry.retryCount,
                      max: entry.maxRetries,
                      reason: entry.reason || '',
                      defaultValue: `${entry.title || entry.itemCode}：AI 驳回，自动重试 ${entry.retryCount}/${entry.maxRetries}${entry.reason ? `（${entry.reason}）` : ''}，正在重新审核…`,
                    })
                  : entry.slotCount && entry.slotCount > 1
                    ? t('mainImageWorkbench.aiLoop.reviewingSlots', {
                        title: entry.title || entry.itemCode,
                        count: entry.slotCount,
                        defaultValue: `${entry.title || entry.itemCode}：正在 AI 审核（${entry.slotCount} 格）…`,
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

      {activeScanJob && (
        <div
          data-testid="scan-progress-banner"
          className="px-4 py-2 bg-sky-50 border-b border-sky-200 text-sky-900 text-xs shrink-0 space-y-1.5"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-medium">
              <SpinnerIcon />
              {scanJobProgressText(activeScanJob, t)}
            </span>
            <div className="flex items-center gap-2">
              {(() => {
                const pct = scanJobProgressPct(activeScanJob)
                return pct !== null ? (
                  <span className="tabular-nums text-[11px] font-medium text-sky-700">
                    {pct}%
                  </span>
                ) : null
              })()}
              {onCancelScan && (
                <button
                  type="button"
                  data-testid="cancel-scan-job-btn"
                  disabled={cancellingScan}
                  onClick={onCancelScan}
                  className="px-2 py-0.5 text-[11px] font-medium rounded border border-rose-300 bg-white text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                >
                  {cancellingScan
                    ? t('mainImageWorkbench.scanJob.cancelling', '取消中…')
                    : t('mainImageWorkbench.scanJob.cancel', '取消盘点')}
                </button>
              )}
            </div>
          </div>
          {(() => {
            const pct = scanJobProgressPct(activeScanJob)
            return pct !== null ? (
              <div className="w-full h-1.5 bg-sky-100 rounded-full overflow-hidden">
                <div
                  className="h-full bg-sky-600 transition-all duration-150"
                  style={{ width: `${pct}%` }}
                />
              </div>
            ) : null
          })()}
        </div>
      )}

      {(activeBatchJob || batchProgress) && (
        <div
          data-testid="batch-progress-banner"
          className="px-4 py-2 bg-indigo-50 border-b border-indigo-200 text-indigo-900 text-xs shrink-0 space-y-1.5"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-medium">
              <SpinnerIcon />
              {batchJobStats
                ? t('mainImageWorkbench.batchJobProgress', {
                    completed: batchJobStats.slotsCompleted,
                    total: batchJobStats.slotsTotal,
                    running: batchJobStats.running,
                    queued: batchJobStats.queued,
                    defaultValue: `已完成 ${batchJobStats.slotsCompleted}/${batchJobStats.slotsTotal} 格 · 进行中 ${batchJobStats.running} 件 · 排队 ${batchJobStats.queued} 件`,
                  })
                : t('mainImageWorkbench.batchProgress', {
                    submitted: batchProgress?.submitted ?? 0,
                    total: batchProgress?.total ?? 0,
                    defaultValue: `正在批量提交：已提交 ${batchProgress?.submitted ?? 0} / 共 ${batchProgress?.total ?? 0} 格`,
                  })}
            </span>
            <div className="flex items-center gap-2">
              <span className="tabular-nums text-[11px] font-medium text-indigo-700">
                {batchProgressPct}%
              </span>
              {activeBatchJob && onCancelBatch && (
                <button
                  type="button"
                  data-testid="cancel-batch-job-btn"
                  disabled={cancellingBatch}
                  onClick={onCancelBatch}
                  className="px-2 py-0.5 text-[11px] font-medium rounded border border-rose-300 bg-white text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                >
                  {cancellingBatch
                    ? t('mainImageWorkbench.actions.cancellingBatch', '取消中…')
                    : t('mainImageWorkbench.actions.cancelBatch', '取消批次')}
                </button>
              )}
            </div>
          </div>
          <div className="w-full h-1.5 bg-indigo-100 rounded-full overflow-hidden">
            <div
              className="h-full bg-indigo-600 transition-all duration-150"
              style={{ width: `${batchProgressPct}%` }}
            />
          </div>
        </div>
      )}

      <div className="bg-white border-b border-gray-200 p-4 shrink-0">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-gray-900">{t('mainImageWorkbench.title', '主图补齐')}</h1>
            <p className="text-xs text-gray-500 mt-0.5">
              {t('mainImageWorkbench.subtitle', {
                store: storeName,
                time: lastScannedText,
                defaultValue: `店铺：${storeName} · 千牛商品装修 · 上次盘点 ${lastScannedText}`,
              })}
            </p>
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            {onOpenBrowser && (
              <button
                type="button"
                data-testid="workbench-open-browser-btn"
                onClick={onOpenBrowser}
                disabled={openingBrowser}
                className="px-3 py-1.5 text-xs font-medium bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 flex items-center gap-1.5 disabled:opacity-50 shadow-sm whitespace-nowrap"
              >
                {openingBrowser && <SpinnerIcon />}
                {openingBrowser
                  ? t('taobaoQuick.launchingBrowser', '正在启动浏览器…')
                  : t('taobaoQuick.openBrowserShort', '打开浏览器')}
              </button>
            )}
            {onSolveCaptcha && (
              <button
                type="button"
                onClick={onSolveCaptcha}
                disabled={captchaBusy}
                className="px-3 py-1.5 text-xs font-medium bg-white border border-blue-300 text-blue-700 rounded-lg hover:bg-blue-50 flex items-center gap-1.5 disabled:opacity-50 shadow-sm whitespace-nowrap"
              >
                {captchaBusy
                  ? t('mainImageWorkbench.captchaWaitingSlider', '等待滑块…')
                  : t('mainImageWorkbench.captchaSolve', '过验证')}
              </button>
            )}
            <button
              type="button"
              onClick={onScan}
              disabled={scanning}
              className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 flex items-center gap-1.5 disabled:opacity-50 shadow-sm whitespace-nowrap"
            >
              {scanning ? (
                <>
                  <SpinnerIcon />
                  {t('mainImageWorkbench.scanning', '正在盘点…')}
                </>
              ) : (
                <>
                  <span>↻</span>
                  {t('mainImageWorkbench.rescan', '重新盘点')}
                </>
              )}
            </button>
          </div>
        </div>

        <WorkbenchStatsBar
          counts={counts}
          statusFilter={statusFilter}
          onSelectStatus={setStatusFilter}
        />
      </div>

      <div className="px-4 py-3 bg-white border-b border-gray-200 shrink-0 space-y-2.5">
        {/* Row 1: Filter & Search */}
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            {filterButtons.map(btn => (
              <button
                key={btn.key}
                type="button"
                data-testid={`filter-btn-${btn.key}`}
                aria-pressed={statusFilter === btn.key}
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

          <div className="flex flex-wrap items-center gap-2">
            <input
              type="text"
              value={searchQuery}
              onChange={e => setSearchQuery(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter') {
                  onCommitSearch(searchQuery)
                }
              }}
              placeholder={t('mainImageWorkbench.searchPlaceholder', '搜索：商品名 / 商品ID')}
              className="w-56 sm:w-64 px-3 py-1 text-xs bg-gray-50 border border-gray-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500 focus:bg-white"
            />

            {setShelfStatusFilter && (
              <div
                data-testid="shelf-filter-group"
                className="inline-flex items-center rounded-md border border-gray-300 overflow-hidden bg-white"
              >
                {shelfFilterButtons.map(btn => (
                  <button
                    key={btn.key}
                    type="button"
                    data-testid={`shelf-filter-${btn.key}`}
                    aria-pressed={shelfStatusFilter === btn.key}
                    onClick={() => setShelfStatusFilter(btn.key)}
                    className={`px-2.5 py-1 text-xs whitespace-nowrap transition-colors ${
                      shelfStatusFilter === btn.key
                        ? 'bg-indigo-600 text-white'
                        : 'text-gray-600 hover:bg-gray-100'
                    }`}
                  >
                    {btn.label}
                    {btn.count !== undefined ? ` (${btn.count})` : ''}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* Row 2: Model Pickers + Single Batch Action */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 px-3 py-2 rounded-lg bg-gray-50/90 border border-gray-200">
          <div className="flex items-center gap-2.5 flex-wrap">
            <label className="inline-flex items-center gap-1 text-xs text-gray-600">
              <span>{t('mainImageWorkbench.aiModelLabel', '生图模型：')}</span>
              <select
                data-testid="ai-model-select"
                value={aiModel}
                onChange={e => setAiModel(e.target.value)}
                className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800 focus:outline-none focus:ring-1 focus:ring-indigo-500"
              >
                <option value="">
                  {defaultGenerationModel
                    ? t('mainImageWorkbench.aiModelDefaultNamed', '默认（{{model}}）', {
                        model: modelOptionLabel(defaultGenerationModel, providerNames, modelLabels),
                      })
                    : modelsLoading
                      ? t('mainImageWorkbench.modelsLoading', '正在加载模型…')
                      : t('mainImageWorkbench.aiModelDefaultServer', '默认（服务端默认）')}
                </option>
                {(generationModelIds ?? []).map(id => (
                  <option key={id} value={id}>
                    {modelOptionLabel(id, providerNames, modelLabels)}
                  </option>
                ))}
              </select>
            </label>

            <label className="inline-flex items-center gap-1 text-xs text-gray-600">
              <span>{t('mainImageWorkbench.reviewModelLabel', '审核模型：')}</span>
              <select
                data-testid="review-model-select"
                value={reviewOptions.length > 0 ? reviewModel : ''}
                onChange={e => setReviewModel(e.target.value)}
                className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800 focus:outline-none focus:ring-1 focus:ring-indigo-500"
              >
                {reviewOptions.length === 0 ? (
                  <option value="">
                    {modelsLoading
                      ? t('mainImageWorkbench.modelsLoading', '正在加载模型…')
                      : t('mainImageWorkbench.reviewModelDefaultServer', '默认（服务端默认）')}
                  </option>
                ) : (
                  reviewOptions.map(opt => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))
                )}
              </select>
            </label>

            {onRefreshModels && (
              <button
                type="button"
                data-testid="refresh-models-btn"
                disabled={modelsLoading}
                onClick={onRefreshModels}
                className="inline-flex items-center gap-1 px-2 py-1 text-xs text-gray-700 bg-white border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50 whitespace-nowrap"
              >
                {modelsLoading && <SpinnerIcon />}
                {modelsLoading
                  ? t('mainImageWorkbench.refreshingModels', '刷新中…')
                  : t('mainImageWorkbench.refreshModels', '刷新模型')}
              </button>
            )}

            {onManageModels && (
              <button
                type="button"
                data-testid="manage-models-btn"
                onClick={onManageModels}
                className="px-2 py-1 text-xs text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-50 whitespace-nowrap"
              >
                {t('mainImageWorkbench.manageModels', '管理模型')}
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 ml-auto">
            <span className="text-xs text-gray-500 whitespace-nowrap" data-testid="selected-count-label">
              {selectedCount > 0
                ? t('mainImageWorkbench.selectedCountCrossPage', {
                    count: selectedCount,
                    defaultValue: `已选 ${selectedCount} 件（跨页）`,
                  })
                : t('mainImageWorkbench.selectedCount', { count: 0, defaultValue: '已选 0 件' })}
            </span>
            {selectedCount > 0 && onClearSelection && (
              <button
                type="button"
                data-testid="clear-selection-btn"
                onClick={onClearSelection}
                className="px-2 py-0.5 text-[11px] text-gray-600 bg-white border border-gray-200 hover:bg-gray-100 rounded whitespace-nowrap"
              >
                {t('mainImageWorkbench.clearSelection', '清空选择')}
              </button>
            )}
            {selectedCount > 0 && onBatchClearCandidates && (
              <button
                type="button"
                data-testid="batch-clear-candidates-btn"
                onClick={onBatchClearCandidates}
                disabled={loading || isBatchRunning}
                className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-rose-50 text-rose-700 border border-rose-300 rounded-md hover:bg-rose-100 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
              >
                {t('mainImageWorkbench.batchClearCandidates', '清空所选候选图')}
              </button>
            )}
            {selectedCount === 0 && <span className="text-[11px] text-gray-600">{t('mainImageWorkbench.guidance.selectFirst')}</span>}
            {selectedCount > 0 && onBatchApprove && (
              <button
                type="button"
                data-testid="batch-approve-btn"
                onClick={onBatchApprove}
                disabled={loading || isBatchRunning}
                className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-emerald-600 text-white rounded-md hover:bg-emerald-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap shadow-sm"
              >
                {t('mainImageWorkbench.batchApprove', '批量确认')}
              </button>
            )}
            {selectedCount > 0 && onBatchWriteback && (
              <button
                type="button"
                data-testid="batch-writeback-btn"
                onClick={onBatchWriteback}
                disabled={loading || isBatchRunning}
                className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-orange-600 text-white rounded-md hover:bg-orange-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap shadow-sm"
              >
                {t('mainImageWorkbench.batchWriteback', '批量补到千牛')}
              </button>
            )}
            {selectedCount > 0 && directWritebackBatch && (
              <DirectWritebackBatch batch={directWritebackBatch} disabled={loading || isBatchRunning} />
            )}
            <button
              type="button"
              onClick={onBatchGenerate}
              disabled={loading || isBatchRunning}
              className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-indigo-600 text-white rounded-md hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap shadow-sm"
            >
              {isBatchRunning && <SpinnerIcon />}
              {isBatchRunning ? batchSubmittingText : t('mainImageWorkbench.batchGenerate', '批量生成')}
            </button>
          </div>
        </div>
        <p className={`text-xs ${sizeHint.blocked ? 'text-amber-800' : 'text-gray-600'}`}>{sizeHint.text} {t('imageSizes.taobaoPortrait', '3:4 主图推荐 1440×1920（最低 750×1000），1:1 主图推荐 1440×1440（最低 750×750），≤ 20 MB；当前工作台按推荐 1440×1920 / 1440×1440 输出。')}</p>
      </div>
    </>
  )
}
