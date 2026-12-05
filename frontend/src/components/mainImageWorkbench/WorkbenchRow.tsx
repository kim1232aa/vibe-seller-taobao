import { useTranslation } from 'react-i18next'
import { useEffect, useMemo, useState } from 'react'
import { main34Api } from '../../api'
import type { BatchJobItem, Main34Item, WritebackPlanSlot } from '../../types'
import { HintTooltip } from './HintTooltip'
import { ItemSkipAction } from './ItemSkipAction'
import { WritebackPlanFilesList } from './ManualFallbackBanner'
import { SlotStrip } from './SlotStrip'
import { formatSlotBreakdownLines, formatSlotSummaryParts } from './slotCardHelpers'
import { actionHint, canClearCandidates, localizeReviewReason, reviewProgress, reviewableSlots } from './workbenchGuidance'
import {
  DEFAULT_MANUAL_UPLOAD_URL,
  computeSlotSummary,
  extractImageUrl,
  getCandidateImageUrl,
  getStatusDescriptionMeta,
  manualGateKind,
} from './statusConfig'
import type { LocalPrecheckResult } from './slotUploadHelpers'
import { useWorkbenchRowActions } from './useWorkbenchRowActions'

export interface WorkbenchRowProps {
  item: Main34Item
  storeId: string
  writebackPlanSlots?: WritebackPlanSlot[]
  writebackBlocker?: string
  isChecked: boolean
  onToggleSelect: (id: string) => void
  actionLoading: boolean
  onGenerateOrRetry: (item: Main34Item) => void
  onSkip?: (item: Main34Item) => void
  onRetrySlot: (
    item: Main34Item,
    slotIndex: number,
    options?: {
      borrowSourceSlot?: number
      referenceSlots?: number[]
      targetAspect?: '3:4' | '1:1'
      feedback?: string
    },
  ) => void
  onResetItem: (item: Main34Item) => void
  onOpenTask?: (taskId: string) => void
  onOpenVideoStudio?: (item: Main34Item) => void
  onViewReason: (item: Main34Item) => void
  onOpenReview: (item: Main34Item, slotIndex?: number) => void
  onOpenLightbox: (item: Main34Item, slotIndex: number) => void
  onWriteback: (item: Main34Item) => void
  onDirectWriteback?: (item: Main34Item) => void
  onReadback: (item: Main34Item) => void
  onUnlockReadback?: (item: Main34Item) => void
  onViewEvidence: (item: Main34Item) => void
  // M39: per-slot local upload layer (optional so M36-only callers keep working).
  onItemUpdated?: (item: Main34Item) => void
  precheckFile?: (file: File, targetAspect?: '1:1' | '3:4') => Promise<LocalPrecheckResult>
  batchItemProgress?: BatchJobItem
}

function BusySpinner() {
  return (
    <span
      aria-hidden="true"
      className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin shrink-0"
    />
  )
}

// An item may legitimately sit in "generating" while its slots are made
// one after another, so the reset button waits until no live job could
// still own it. Must equal RESET_MIN_AGE_S on the server
// (app/routers/main_3_4_stuck.py), which refuses a reset before this age;
// keeping them equal means the button appears at the very moment the
// server starts accepting it. The server rounds its derived bound up to
// whole minutes, so this stays a whole number too.
export const STUCK_RESET_AFTER_MS = 17 * 60 * 1000

function ResetButton({ onClick, busy }: { onClick: () => void; busy: boolean }) {
  const { t } = useTranslation()
  return (
    <button
      type="button"
      data-testid="item-reset-button"
      title={t(
        'mainImageWorkbench.actions.resetStuckHint',
        '这件商品长时间没有进展，重置后可以重新生成',
      )}
      onClick={onClick}
      disabled={busy}
      className="px-2.5 py-1 text-xs font-medium bg-amber-50 text-amber-700 border border-amber-300 rounded hover:bg-amber-100 disabled:opacity-50 whitespace-nowrap"
    >
      {t('mainImageWorkbench.actions.resetStuck', '重置')}
    </button>
  )
}

// Re-evaluates "how long has it been stuck" once a minute so the reset
// button appears on its own without a reload.
function useNowEveryMinute(): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 60_000)
    return () => window.clearInterval(id)
  }, [])
  return now
}

export function WorkbenchRow({
  item,
  storeId,
  writebackPlanSlots,
  writebackBlocker,
  isChecked,
  onToggleSelect,
  actionLoading,
  onGenerateOrRetry,
  onSkip,
  onRetrySlot,
  onResetItem,
  onOpenTask,
  onOpenVideoStudio,
  onViewReason,
  onOpenReview,
  onOpenLightbox,
  onWriteback,
  onDirectWriteback,
  onReadback,
  onUnlockReadback,
  onViewEvidence,
  onItemUpdated,
  precheckFile,
  batchItemProgress,
}: WorkbenchRowProps) {
  const { t } = useTranslation()
  const {
    effectiveItem, isBusy, takingOver, clearError, takeoverError,
    handleUploadSlot, handleUseLibraryImage, handleWithdrawSlot,
    handleHumanTakeover, handleClearCandidates, handleSlotHumanReview,
  } = useWorkbenchRowActions(item, storeId, actionLoading, onItemUpdated)
  const candidate = effectiveItem.latest_candidate || effectiveItem.current_candidate || effectiveItem.candidates?.[0]
  const isHumanRequired = effectiveItem.latest_writeback?.gate_resolution === 'human_required'
  const taskId = candidate?.task_id
  const showTakeover = effectiveItem.status === 'ai_reviewing' &&
    reviewableSlots(effectiveItem).some(({ candidate }) => candidate.ai_review?.verdict == null)

  // A reset is only meaningful for an item nothing is driving any more.
  const nowMinute = useNowEveryMinute()
  const stuckMs = nowMinute - Date.parse(effectiveItem.updated_at)
  const showReset =
    (effectiveItem.status === 'generating' || effectiveItem.status === 'ai_reviewing') &&
    Number.isFinite(stuckMs) &&
    stuckMs >= STUCK_RESET_AFTER_MS

  const summary = useMemo(() => computeSlotSummary(effectiveItem), [effectiveItem])
  const slots = summary.slots
  const firstOriginalUrl = slots[0]?.sourceUrl || extractImageUrl(effectiveItem.source_images?.[0]) || ''
  const storePageUrl = effectiveItem.latest_writeback?.manual_upload_url || DEFAULT_MANUAL_UPLOAD_URL
  const archiveUrl =
    effectiveItem.latest_writeback?.archive_url ||
    effectiveItem.latest_writeback?.manual_fallback?.archive_url ||
    main34Api.getArchiveUrl(storeId, effectiveItem.item_id)

  const candidateReview = candidate?.ai_review as Record<string, unknown> | null
  const rejectReason =
    effectiveItem.last_error ||
    effectiveItem.reject_reason ||
    (typeof candidateReview?.reject_reason === 'string' ? candidateReview.reject_reason : null)

  const statusMeta = getStatusDescriptionMeta(effectiveItem.status)
  const statusDesc = statusMeta ? t(statusMeta.i18nKey, statusMeta.defaultDesc) : ''
  const reviewHint = effectiveItem.status === 'pending_human_review' ? reviewProgress(effectiveItem, t).message : ''
  const statusError = effectiveItem.last_error || clearError || (
    effectiveItem.status === 'ai_rejected' ? rejectReason
      : effectiveItem.status === 'readback_failed' ? effectiveItem.latest_writeback?.error : null
  )
  const canClear = canClearCandidates(effectiveItem)
  const hasAnyCandidates =
    (effectiveItem.candidates?.length ?? 0) > 0 || !!effectiveItem.latest_candidate

  const slotBreakdownLines = formatSlotBreakdownLines(slots, t)
  const slotSummaryParts = formatSlotSummaryParts(summary, t)

  const renderStatusPill = () => {
    switch (effectiveItem.status) {
      case 'unscanned':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-700 whitespace-nowrap">{t('mainImageWorkbench.status.unscanned', '未盘点')}</span>
      case 'missing_3_4':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-amber-100 text-amber-800 whitespace-nowrap">{t('mainImageWorkbench.status.missing_3_4', '缺 3:4')}</span>
      case 'generating':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800 animate-pulse whitespace-nowrap">{t('mainImageWorkbench.status.generating', '生成中')}</span>
      case 'ai_reviewing':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-indigo-100 text-indigo-800 whitespace-nowrap">{t('mainImageWorkbench.status.ai_reviewing', 'AI 审核中')}</span>
      case 'ai_rejected':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-rose-100 text-rose-800 whitespace-nowrap">{t('mainImageWorkbench.status.ai_rejected', 'AI 驳回')}</span>
      case 'pending_human_review':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-purple-100 text-purple-800 whitespace-nowrap">{t('mainImageWorkbench.status.pending_human_review', '待人工看图')}</span>
      case 'human_rejected':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-rose-100 text-rose-800 whitespace-nowrap">{t('mainImageWorkbench.status.human_rejected', '人工退回')}</span>
      case 'pending_writeback':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-orange-100 text-orange-800 whitespace-nowrap">{t('mainImageWorkbench.status.pending_writeback', '待补图')}</span>
      case 'writing':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800 whitespace-nowrap">{t('mainImageWorkbench.status.writing', '补图中')}</span>
      case 'pending_publish':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-cyan-100 text-cyan-800 leading-snug">{t('mainImageWorkbench.status.pending_publish', '已落位（未发布，刷新即丢）')}</span>
      case 'readback_checking':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-indigo-100 text-indigo-800 whitespace-nowrap">{t('mainImageWorkbench.status.readback_checking', '回读中')}</span>
      case 'done':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-green-100 text-green-800 whitespace-nowrap">{t('mainImageWorkbench.status.done', '已完成')}</span>
      case 'readback_failed':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-red-100 text-red-800 whitespace-nowrap">{t('mainImageWorkbench.status.readback_failed', '回读失败')}</span>
      case 'skipped':
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-500 whitespace-nowrap">{t('mainImageWorkbench.status.skipped', '已跳过')}</span>
      default:
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">{effectiveItem.status}</span>
    }
  }

  const renderStatusCell = () => {
    const hasSpecificDetail = Boolean(statusError || reviewHint)

    return (
      <div className="flex flex-col gap-1 items-start min-w-0">
        <div className="flex flex-col gap-0.5 items-start">
          {effectiveItem.video_status === 'missing' && (
            <span data-testid="item-video-status" className="px-2 py-0.5 rounded text-xs font-medium bg-amber-50 text-amber-800 whitespace-nowrap">缺视频</span>
          )}
          {effectiveItem.video_status === 'present' && (
            <span data-testid="item-video-status" className="px-2 py-0.5 rounded text-xs font-medium bg-emerald-50 text-emerald-800 whitespace-nowrap">已有视频</span>
          )}
          <HintTooltip
            text={statusDesc}
            showTriggerIcon={!!statusDesc}
            triggerLabel={t('mainImageWorkbench.actions.statusTooltipLabel', '查看状态说明')}
          >
            {renderStatusPill()}
          </HintTooltip>
          {effectiveItem.status === 'pending_writeback' && isHumanRequired && (
            <span data-testid="human-required-badge" className="px-1.5 py-0.5 rounded text-[10px] bg-red-100 text-red-700 font-normal">
              {t(`mainImageWorkbench.honest.gate.${manualGateKind(effectiveItem.latest_writeback?.gate_code)}`)}
            </span>
          )}
        </div>

        <HintTooltip text={slotBreakdownLines.join(' | ')}>
          <div
            data-testid={`slot-summary-${item.id}`}
            className="text-[11px] text-gray-700 font-medium leading-snug cursor-help"
          >
            {slotSummaryParts.join(' · ')}
          </div>
        </HintTooltip>

        {batchItemProgress && (
          <div
            data-testid={`batch-item-progress-${effectiveItem.id}`}
            className="text-[11px] text-indigo-700 font-medium leading-snug"
          >
            {t('mainImageWorkbench.batchItemSlotsProgress', {
              produced: batchItemProgress.produced_slots ?? 0,
              target: batchItemProgress.target_slots ?? 0,
              reviewed: batchItemProgress.reviewed_slots ?? 0,
              defaultValue: `生成 ${batchItemProgress.produced_slots ?? 0}/${batchItemProgress.target_slots ?? 0} 格 · 审核 ${batchItemProgress.reviewed_slots ?? 0}/${batchItemProgress.target_slots ?? 0} 格`,
            })}
          </div>
        )}

        {effectiveItem.status === 'pending_human_review' &&
          candidate?.generation_method === 'upload' &&
          !candidate.ai_review && (
            <div
              data-testid="user-upload-caption"
              className="text-[11px] font-medium text-sky-700"
            >
              {t('mainImageWorkbench.slotUpload.uploadedLabel', '用户上传')}
            </div>
          )}

        {effectiveItem.slot_occupancy_known === false && (!effectiveItem.slot_states || effectiveItem.slot_states.length === 0) && (
          <div className="text-[10px] text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded border border-amber-200">
            {t('mainImageWorkbench.slotOccupancyUnknown', '格位未知，建议重新盘点')}
          </div>
        )}

        {statusError && (
          <div data-testid="item-status-error" className="text-[11px] text-rose-700 break-words">
            {t(effectiveItem.status === 'readback_failed' ? 'mainImageWorkbench.table.evidencePrefix' : 'mainImageWorkbench.table.reasonPrefix')}{localizeReviewReason(statusError, t)}
          </div>
        )}
        {reviewHint && <p className="text-[11px] text-purple-800 break-words">{reviewHint}</p>}
        {effectiveItem.status === 'readback_failed' && <p className="text-[11px] text-red-700">{actionHint(effectiveItem, t)}</p>}
        {!hasSpecificDetail && statusDesc && (
          <div data-testid="item-status-desc" className="text-[11px] text-gray-500 leading-snug line-clamp-2">
            {statusDesc}
          </div>
        )}
      </div>
    )
  }

  const renderActionButtons = () => {
    const legacyCandUrl = getCandidateImageUrl(candidate)
    return (
      <div className="flex items-center gap-1.5 flex-wrap">
        {onDirectWriteback && (
          <button
            type="button"
            onClick={() => onDirectWriteback(effectiveItem)}
            disabled={isBusy}
            aria-busy={isBusy}
            className="min-h-6 rounded border border-orange-600 px-2.5 py-1 text-xs font-medium text-orange-800 hover:bg-orange-50 disabled:opacity-50 whitespace-nowrap"
          >
            {t('mainImageWorkbench.directWriteback.rowAction')}
          </button>
        )}
        {onOpenVideoStudio && (
          <button
            type="button"
            onClick={() => onOpenVideoStudio(effectiveItem)}
            data-testid="item-video-button"
            disabled={isBusy}
            aria-busy={isBusy}
            title={t('mainImageWorkbench.actions.videoHandoffHint', '沿用这件商品已确认的 3:4 主图；有视频项目时继续制作')}
            className="px-2.5 py-1 text-xs font-medium bg-indigo-50 text-indigo-700 border border-indigo-300 rounded hover:bg-indigo-100 disabled:opacity-50 whitespace-nowrap"
          >
            {t('mainImageWorkbench.actions.openVideoStudio', '建视频')}
          </button>
        )}
        {(effectiveItem.status === 'missing_3_4' || effectiveItem.status === 'unscanned') && (
          <button
            type="button"
            data-testid="action-generate-btn"
            onClick={() => onGenerateOrRetry(effectiveItem)}
            disabled={isBusy}
            aria-busy={isBusy}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
          >
            {isBusy && <BusySpinner />}
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.generate', '生成')}
          </button>
        )}

        {effectiveItem.status === 'generating' && (
          <div className="flex items-center gap-2 flex-wrap">
            {taskId ? (
              <button
                type="button"
                onClick={() => onOpenTask?.(taskId)}
                className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 whitespace-nowrap"
              >
                {t('mainImageWorkbench.actions.viewTask', '查看任务')}
              </button>
            ) : (
              <span className="text-xs text-blue-600 animate-pulse whitespace-nowrap">{t('mainImageWorkbench.status.generating', '生成中')}</span>
            )}
            {showReset ? <ResetButton onClick={() => onResetItem(effectiveItem)} busy={isBusy} /> : (
              <p className="basis-full text-[11px] text-gray-600">{t('mainImageWorkbench.guidance.resetWait', {
                minutes: Math.max(1, Math.ceil((STUCK_RESET_AFTER_MS - Math.max(stuckMs, 0)) / 60_000)) || STUCK_RESET_AFTER_MS / 60_000,
              })}</p>
            )}
          </div>
        )}

        {effectiveItem.status === 'ai_reviewing' && (
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-xs text-indigo-600 flex items-center gap-1 whitespace-nowrap">
              <span className="animate-spin inline-block">⟳</span>
              {t('mainImageWorkbench.status.ai_reviewing', 'AI 审核中')}
            </span>
            {showTakeover && (
              <button
                type="button"
                onClick={() => void handleHumanTakeover()}
                disabled={isBusy}
                aria-busy={takingOver}
                className="px-2.5 py-1 text-xs font-medium bg-purple-600 text-white rounded hover:bg-purple-700 disabled:opacity-50 whitespace-nowrap"
              >
                {t(takingOver ? 'mainImageWorkbench.actions.takingOver' : 'mainImageWorkbench.actions.humanTakeover')}
              </button>
            )}
            {takeoverError && <p role="alert" className="basis-full text-[11px] text-rose-700">{takeoverError}</p>}
            {showReset ? <ResetButton onClick={() => onResetItem(effectiveItem)} busy={isBusy} /> : !showTakeover && (
              <p className="basis-full text-[11px] text-gray-600">{t('mainImageWorkbench.guidance.resetWait', {
                minutes: Math.max(1, Math.ceil((STUCK_RESET_AFTER_MS - Math.max(stuckMs, 0)) / 60_000)) || STUCK_RESET_AFTER_MS / 60_000,
              })}</p>
            )}
          </div>
        )}

        {effectiveItem.status === 'ai_rejected' && (
          <>
            <button
              type="button"
              onClick={() => onViewReason(effectiveItem)}
              className="px-2.5 py-1 text-xs font-medium bg-rose-50 text-rose-700 rounded border border-rose-200 hover:bg-rose-100 whitespace-nowrap"
            >
              {t('mainImageWorkbench.actions.viewReason', '查看原因')}
            </button>
            <button
              type="button"
              data-testid="action-review-btn"
              onClick={() => onOpenReview(effectiveItem)}
              className="px-2.5 py-1 text-xs font-medium bg-purple-600 text-white rounded hover:bg-purple-700 whitespace-nowrap"
            >
              {t('mainImageWorkbench.actions.review', '去看图')}
            </button>
            <button
              type="button"
              onClick={() => onGenerateOrRetry(effectiveItem)}
              disabled={isBusy}
              aria-busy={isBusy}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
            >
              {isBusy && <BusySpinner />}
              {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerate', '重新生成')}
            </button>
          </>
        )}

        {effectiveItem.status === 'pending_human_review' && (
          <button
            type="button"
            data-testid="action-review-btn"
            onClick={() => onOpenReview(effectiveItem)}
            className="px-2.5 py-1 text-xs font-medium bg-purple-600 text-white rounded hover:bg-purple-700 whitespace-nowrap"
          >
            {t('mainImageWorkbench.actions.review', '去看图')}
          </button>
        )}

        {effectiveItem.status === 'human_rejected' && (
          <button
            type="button"
            onClick={() => onGenerateOrRetry(effectiveItem)}
            disabled={isBusy}
            aria-busy={isBusy}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
          >
            {isBusy && <BusySpinner />}
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerateByFeedback', '按意见重生成')}
          </button>
        )}

        {effectiveItem.status === 'pending_writeback' && (
          <div className="flex flex-col gap-1.5 w-full">
            <div className="flex items-center gap-1.5 flex-wrap">
              <button
                type="button"
                data-testid="action-writeback-btn"
                onClick={() => onWriteback(effectiveItem)}
                disabled={isBusy || Boolean(writebackBlocker)}
                aria-busy={isBusy}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-orange-600 text-white rounded hover:bg-orange-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
              >
                {isBusy && <BusySpinner />}
                {isBusy ? t('mainImageWorkbench.actions.writingBack', '正在落位…') : t('mainImageWorkbench.actions.writeback', '补到千牛（落位）')}
              </button>
              <a
                data-testid="action-download-zip-btn"
                href={archiveUrl}
                download={`main34_${effectiveItem.item_id}.zip`}
                className="px-2 py-1 text-xs font-medium bg-blue-50 text-blue-700 rounded border border-blue-200 hover:bg-blue-100 whitespace-nowrap"
              >
                {t('mainImageWorkbench.actions.downloadAllZip', '下载全部（zip）')}
              </a>
            </div>
            {isHumanRequired && (
              <div className="flex items-center gap-1.5 flex-wrap">
                {(effectiveItem.latest_writeback?.download_url || legacyCandUrl) && (
                  <a
                    href={effectiveItem.latest_writeback?.download_url || legacyCandUrl}
                    download={`taobao_3x4_${effectiveItem.item_id}.png`}
                    target="_blank"
                    rel="noreferrer"
                    className="px-2 py-0.5 text-[11px] font-medium bg-blue-50 text-blue-700 rounded border border-blue-200 hover:bg-blue-100 whitespace-nowrap"
                  >
                    {t('mainImageWorkbench.actions.downloadImage', '下载图片')}
                  </a>
                )}
                <a
                  href={storePageUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="px-2 py-0.5 text-[11px] font-medium bg-gray-100 text-gray-700 rounded border border-gray-200 hover:bg-gray-200 whitespace-nowrap"
                >
                  {t('mainImageWorkbench.actions.openStorePage', '打开千牛页面')}
                </a>
              </div>
            )}
            {writebackBlocker && <p className="text-[11px] text-amber-800">{writebackBlocker}</p>}
            <WritebackPlanFilesList item={effectiveItem} planSlots={writebackPlanSlots} />
          </div>
        )}

        {effectiveItem.status === 'writing' && (
          <span className="text-xs text-blue-600 flex items-center gap-1 whitespace-nowrap">
            <span className="animate-spin inline-block">⟳</span>
            {t('mainImageWorkbench.status.writing', '补图中')}
          </span>
        )}

        {effectiveItem.status === 'pending_publish' && (
          <div className="flex flex-col gap-1 w-full">
            <div className="flex items-center gap-1.5 flex-wrap">
              <a
                href={storePageUrl}
                target="_blank"
                rel="noreferrer"
                className="px-2.5 py-1 text-xs font-medium bg-amber-500 text-white rounded hover:bg-amber-600 flex items-center gap-1 whitespace-nowrap"
              >
                <span>↗</span>
                {t('mainImageWorkbench.actions.goToQianniuPublish', '前往千牛发布')}
              </a>
              <button
                type="button"
                data-testid="action-publish-btn"
                onClick={() => onReadback(effectiveItem)}
                disabled={isBusy}
                aria-busy={isBusy}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-emerald-600 text-white rounded hover:bg-emerald-700 disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {isBusy && <BusySpinner />}
                {isBusy ? t('mainImageWorkbench.actions.verifying', '正在回读…') : t('mainImageWorkbench.actions.confirmPublishedAndReadback', '已发布，验证回读')}
              </button>
            </div>
            <div className="text-[10px] text-amber-800 bg-amber-50 border border-amber-200 rounded p-1 leading-tight mt-0.5">
              {t('mainImageWorkbench.humanReview.pendingPublishNotice', '千牛提示：已在千牛素材位落位，请前往千牛页面点击「发布」，确认生效后再点击「已发布，验证回读」。未发布直接刷新会导致落位丢失！')}
            </div>
          </div>
        )}

        {effectiveItem.status === 'readback_checking' && (
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="text-xs text-indigo-600 flex items-center gap-1 whitespace-nowrap">
              <span className="animate-spin inline-block">⟳</span>
              {t('mainImageWorkbench.status.readback_checking', '回读中')}
            </span>
            <button
              type="button"
              data-testid="action-readback-checking-btn"
              onClick={() => onReadback(effectiveItem)}
              disabled={isBusy}
              aria-busy={isBusy}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
            >
              {isBusy && <BusySpinner />}
              {isBusy ? t('mainImageWorkbench.actions.rereading', '正在回读…') : t('mainImageWorkbench.actions.rereadback', '重新回读')}
            </button>
          </div>
        )}

        {onUnlockReadback && (
          effectiveItem.status === 'readback_failed' ||
          effectiveItem.latest_writeback?.gate_code === 'readback_mismatch_locked'
        ) && (
          <button
            type="button"
            onClick={() => onUnlockReadback(effectiveItem)}
            disabled={isBusy}
            className="px-2.5 py-1 text-xs font-medium bg-amber-50 text-amber-900 rounded border border-amber-200 hover:bg-amber-100 disabled:opacity-50 whitespace-nowrap"
          >
            {t('mainImageWorkbench.actions.unlockReadback', '人工解锁回读')}
          </button>
        )}

        {effectiveItem.status === 'readback_failed' && (
          <>
            <button
              type="button"
              onClick={() => onViewEvidence(effectiveItem)}
              className="px-2.5 py-1 text-xs font-medium bg-red-50 text-red-700 rounded border border-red-200 hover:bg-red-100 whitespace-nowrap"
            >
              {t('mainImageWorkbench.actions.viewEvidence', '查看证据')}
            </button>
            <button
              type="button"
              onClick={() => onReadback(effectiveItem)}
              disabled={isBusy}
              aria-busy={isBusy}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
            >
              {isBusy && <BusySpinner />}
              {isBusy ? t('mainImageWorkbench.actions.rereading', '正在回读…') : t('mainImageWorkbench.actions.rereadback', '重新回读')}
            </button>
          </>
        )}

        {effectiveItem.status === 'done' && (
          <button
            type="button"
            onClick={() => onOpenReview(effectiveItem)}
            className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 whitespace-nowrap"
          >
            {t('mainImageWorkbench.actions.viewResult', '查看结果')}
          </button>
        )}

        <ItemSkipAction item={effectiveItem} busy={isBusy} onSkip={onSkip} onResume={onGenerateOrRetry} />
        {hasAnyCandidates && (
          <button
            type="button"
            data-testid="action-clear-candidates-btn"
            onClick={() => void handleClearCandidates(canClear)}
            disabled={isBusy || !canClear}
            className="px-2.5 py-1 text-xs font-medium bg-rose-50 text-rose-700 rounded border border-rose-200 hover:bg-rose-100 disabled:opacity-50 whitespace-nowrap"
          >
            {t('mainImageWorkbench.actions.clearCandidates', '清空候选图')}
          </button>
        )}
        {hasAnyCandidates && !canClear && <p className="basis-full text-[11px] text-amber-800">
          {t(`mainImageWorkbench.guidance.clearWhen.${effectiveItem.status}`, { defaultValue: actionHint(effectiveItem, t) })}
        </p>}
      </div>
    )
  }

  return (
    <tr className="hover:bg-gray-50/80 transition-colors border-b border-gray-100 last:border-b-0">
      {/* 1. Checkbox */}
      <td className="py-2.5 px-2 align-middle">
        <input
          type="checkbox"
          checked={isChecked}
          onChange={() => onToggleSelect(effectiveItem.id)}
          className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
        />
      </td>

      {/* 2. Product Name (thumbnail + 2-line title + ID + Qianniu page link) */}
      <td className="py-2.5 px-2.5 align-middle">
        <div className="flex items-start gap-2.5">
          {firstOriginalUrl ? (
            <button
              type="button"
              onClick={() => onOpenLightbox(effectiveItem, 1)}
              className="w-12 h-12 rounded border border-gray-200 bg-gray-100 overflow-hidden shrink-0 cursor-zoom-in"
              title={t('mainImageWorkbench.lightbox.openZoom', '查看大图对比')}
            >
              <img
                data-testid={`product-thumb-${item.id}`}
                src={firstOriginalUrl}
                alt={effectiveItem.title}
                className="w-full h-full object-cover"
              />
            </button>
          ) : (
            <div className="w-12 h-12 rounded border border-dashed border-gray-200 bg-gray-50 shrink-0 flex items-center justify-center text-[10px] text-gray-400">
              1:1
            </div>
          )}
          <div className="min-w-0 flex-1">
            <div className="font-medium text-gray-900 line-clamp-2 break-words leading-snug" title={effectiveItem.title}>
              {effectiveItem.title}
            </div>
            <div className="flex items-center gap-1.5 mt-0.5 flex-wrap">
              <span className="text-[11px] text-gray-400 font-mono truncate" title={effectiveItem.item_id}>
                {t('mainImageWorkbench.table.itemId', { id: effectiveItem.item_id, defaultValue: `ID: ${effectiveItem.item_id}` })}
              </span>
              {effectiveItem.shelf_status && (
                <span
                  data-testid="shelf-status-badge"
                  className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${
                    effectiveItem.shelf_status === 'on_sale'
                      ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                      : effectiveItem.shelf_status === 'in_stock'
                        ? 'bg-amber-50 text-amber-700 border border-amber-200'
                        : 'bg-gray-100 text-gray-600 border border-gray-200'
                  }`}
                >
                  {effectiveItem.shelf_status === 'on_sale'
                    ? t('mainImageWorkbench.shelfStatus.on_sale', '出售中')
                    : effectiveItem.shelf_status === 'in_stock'
                      ? t('mainImageWorkbench.shelfStatus.in_stock', '仓库中')
                      : effectiveItem.shelf_status === 'delisted'
                        ? t('mainImageWorkbench.shelfStatus.delisted', '已下架')
                        : effectiveItem.shelf_status}
                </span>
              )}
            </div>
            <a
              href={storePageUrl}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-0.5 text-[11px] text-blue-600 hover:text-blue-700 hover:underline mt-0.5"
            >
              {t('mainImageWorkbench.table.qianniuPageLink', '商品装修')}
            </a>
          </div>
        </div>
      </td>

      {/* 3. 1:1 Main Images (5 square horizontal slots) */}
      <td className="py-2.5 px-2 align-middle">
        <SlotStrip
          variant="1-1" item={effectiveItem} slots={slots} busy={isBusy}
          onOpenLightbox={onOpenLightbox} onRetrySlot={onRetrySlot} onGenerateSlot={onRetrySlot}
          onUploadSlot={handleUploadSlot} onWithdrawSlot={handleWithdrawSlot}
          onApproveSlot={handleSlotHumanReview('approve')}
          onOverrideSlot={handleSlotHumanReview('override')}
          onRejectSlot={handleSlotHumanReview('reject')}
          precheckFile={precheckFile}
        />
      </td>

      {/* 4. 3:4 Main Images (5 vertical 3:4 horizontal slots) */}
      <td className="py-2.5 px-2 align-middle">
        <SlotStrip
          variant="3-4" item={effectiveItem} slots={slots} busy={isBusy}
          onOpenLightbox={onOpenLightbox} onRetrySlot={onRetrySlot} onGenerateSlot={onRetrySlot}
          onUploadSlot={handleUploadSlot} onWithdrawSlot={handleWithdrawSlot}
          onUseLibraryImage={handleUseLibraryImage}
          onApproveSlot={handleSlotHumanReview('approve')}
          onOverrideSlot={handleSlotHumanReview('override')}
          onRejectSlot={handleSlotHumanReview('reject')}
          precheckFile={precheckFile}
        />
      </td>

      {/* 5. Status (per-slot summary + tooltip + product status badge) */}
      <td className="py-2.5 px-2 align-middle">
        {renderStatusCell()}
      </td>

      {/* 6. Actions */}
      <td className="py-2.5 px-2 align-middle">
        {renderActionButtons()}
      </td>
    </tr>
  )
}
