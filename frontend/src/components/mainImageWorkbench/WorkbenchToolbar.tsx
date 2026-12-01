import { useTranslation } from 'react-i18next'
import type { Main34AiGenerationMode, Main34BannerNotice, Main34ReviewLoopEntry } from '../../api'
import type { BatchJobOut, GenerationMethod, Main34Counts, ScanJobOut } from '../../types'
import { batchJobSlotStats } from './batchJobHelpers'
import { scanJobProgressPct, scanJobProgressText } from './scanJobHelpers'
import { WorkbenchStatsBar } from './WorkbenchStatsBar'
import type { PromptStyleValue } from './workbenchOptions'
import { REVIEW_MODEL_OPTIONS } from './workbenchOptions'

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
  generationMethod: GenerationMethod
  setGenerationMethod: (m: GenerationMethod) => void
  aiMode: Main34AiGenerationMode
  setAiMode: (mode: Main34AiGenerationMode) => void
  promptStyle: PromptStyleValue
  setPromptStyle: (value: PromptStyleValue) => void
  aiModel: string
  setAiModel: (value: string) => void
  /** Ids from the server's catalogue; omit to fall back to the built-ins. */
  generationModelIds?: string[]
  defaultGenerationModel?: string
  reviewModel: string
  setReviewModel: (value: string) => void
  bannerNotice: Main34BannerNotice | null
  onDismissBanner: () => void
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
  generationMethod,
  setGenerationMethod,
  aiMode,
  setAiMode,
  promptStyle,
  setPromptStyle,
  aiModel,
  setAiModel,
  generationModelIds,
  defaultGenerationModel,
  reviewModel,
  setReviewModel,
  bannerNotice,
  onDismissBanner,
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
            onClick={onDismissBanner}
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

        {/* Row 2: Generation & Review Controls + Single Batch Action */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 px-3 py-2 rounded-lg bg-gray-50/90 border border-gray-200">
          <div className="flex items-center gap-2.5 flex-wrap">
            <label className="inline-flex items-center gap-1 text-xs text-gray-600">
              <span>{t('mainImageWorkbench.generationMethodLabel', '生成方式：')}</span>
              <select
                data-testid="generation-method-select"
                value={generationMethod}
                onChange={e => setGenerationMethod(e.target.value as GenerationMethod)}
                className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800 focus:outline-none focus:ring-1 focus:ring-indigo-500"
              >
                <option value="ai">{t('mainImageWorkbench.generationMethodAi', 'AI 生成（默认）')}</option>
                <option value="extend">{t('mainImageWorkbench.generationMethodExtend', '智能扩边')}</option>
              </select>
            </label>

            {generationMethod === 'ai' && (
              <label className="inline-flex items-center gap-1 text-xs text-gray-600">
                <span>{t('mainImageWorkbench.aiModeLabel', 'AI 生成模式：')}</span>
                <select
                  data-testid="ai-mode-select"
                  value={aiMode}
                  onChange={e => setAiMode(e.target.value as Main34AiGenerationMode)}
                  className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800 focus:ring-1 focus:ring-indigo-500"
                >
                  <option value="outpaint">{t('mainImageWorkbench.aiModeOutpaint', '保留原图扩展')}</option>
                  <option value="full_image">{t('mainImageWorkbench.aiModeFullImage', '整图重绘（可能改变原图）')}</option>
                </select>
              </label>
            )}

            {generationMethod === 'ai' && (
              <div
                role="group"
                aria-label={t('mainImageWorkbench.promptStyleLabel', '图生图提示词方案')}
                data-testid="prompt-style-group"
                className="inline-flex items-center rounded border border-gray-300 overflow-hidden"
              >
                {([
                  ['extend', t('mainImageWorkbench.promptStyleExtend', '延展')],
                  ['white', t('mainImageWorkbench.promptStyleWhite', '白底')],
                  ['scene', t('mainImageWorkbench.promptStyleScene', '场景')],
                ] as const).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    data-testid={`prompt-style-${value}`}
                    aria-pressed={promptStyle === value}
                    onClick={() => setPromptStyle(value)}
                    className={`px-2 py-1 text-xs ${
                      promptStyle === value
                        ? 'bg-indigo-600 text-white'
                        : 'bg-white text-gray-700 hover:bg-gray-50'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}

            {generationMethod === 'ai' && (
              <button
                type="button"
                data-testid="prompt-style-auto"
                aria-pressed={promptStyle === 'auto'}
                onClick={() => setPromptStyle('auto')}
                className={`px-2 py-1 text-xs rounded border border-gray-300 ${promptStyle === 'auto' ? 'bg-indigo-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}
              >
                {t('mainImageWorkbench.promptStyleAuto', 'AI 自拟')}
              </button>
            )}

            {generationMethod === 'ai' && (
              <label className="inline-flex items-center gap-1 text-xs text-gray-600">
                <span>{t('mainImageWorkbench.aiModelLabel', '模型：')}</span>
                <select
                  data-testid="ai-model-select"
                  value={aiModel}
                  onChange={e => setAiModel(e.target.value)}
                  className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800 focus:outline-none focus:ring-1 focus:ring-indigo-500"
                >
                  <option value="">
                    {defaultGenerationModel
                      ? t('mainImageWorkbench.aiModelDefaultNamed', '默认（{{model}}）', { model: defaultGenerationModel })
                      : t('mainImageWorkbench.aiModelDefault', '默认（gpt-image-2.6）')}
                  </option>
                  {(generationModelIds && generationModelIds.length > 0
                    ? generationModelIds
                    : [
                        'gptfree-pool/gpt-image-2.6-sunburst',
                        'gptfree-pool/gpt-image-2.6-flare',
                        'gptfree-pool/gpt-image-2',
                        'auto/MiniMax-Image',
                      ]
                  ).map(id => (
                    <option key={id} value={id}>{id}</option>
                  ))}
                </select>
              </label>
            )}

            <label className="inline-flex items-center gap-1 text-xs text-gray-600">
              <span>{t('mainImageWorkbench.reviewModelLabel', '审核模型：')}</span>
              <select
                data-testid="review-model-select"
                value={reviewModel}
                onChange={e => setReviewModel(e.target.value)}
                className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800 focus:outline-none focus:ring-1 focus:ring-indigo-500"
              >
                {REVIEW_MODEL_OPTIONS.map(opt => (
                  <option key={opt.value} value={opt.value}>
                    {t(`mainImageWorkbench.reviewModels.${opt.key}`, opt.label)}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="flex items-center gap-2 shrink-0 ml-auto">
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
            <button
              type="button"
              onClick={onBatchGenerate}
              disabled={selectedCount === 0 || loading || isBatchRunning}
              className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-indigo-600 text-white rounded-md hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap shadow-sm"
            >
              {isBatchRunning && <SpinnerIcon />}
              {isBatchRunning ? batchSubmittingText : t('mainImageWorkbench.batchGenerate', '批量生成')}
            </button>
          </div>
        </div>
      </div>
    </>
  )
}
