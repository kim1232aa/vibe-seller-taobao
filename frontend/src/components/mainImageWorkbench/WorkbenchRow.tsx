import { useTranslation } from 'react-i18next'
import type { Main34Item, AIReviewResult } from '../../types'
import { HintTooltip } from './HintTooltip'
import { getStatusDescriptionMeta, resolveSlotState } from './statusConfig'

const DEFAULT_MANUAL_UPLOAD_URL = 'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20'

export interface WorkbenchRowProps {
  item: Main34Item
  isChecked: boolean
  onToggleSelect: (id: string) => void
  actionLoading: boolean
  onGenerateOrRetry: (item: Main34Item) => void
  onOpenTask?: (taskId: string) => void
  onViewReason: (item: Main34Item) => void
  onOpenReview: (item: Main34Item) => void
  onWriteback: (item: Main34Item) => void
  onReadback: (item: Main34Item) => void
  onViewEvidence: (item: Main34Item) => void
}

function BusySpinner() {
  return (
    <span
      aria-hidden="true"
      className="inline-block w-3 h-3 border-2 border-current border-t-transparent rounded-full animate-spin shrink-0"
    />
  )
}

export function WorkbenchRow({
  item,
  isChecked,
  onToggleSelect,
  actionLoading,
  onGenerateOrRetry,
  onOpenTask,
  onViewReason,
  onOpenReview,
  onWriteback,
  onReadback,
  onViewEvidence,
}: WorkbenchRowProps) {
  const { t } = useTranslation()
  const candidate = item.latest_candidate || item.current_candidate || item.candidates?.[0]
  const isHumanRequired = item.latest_writeback?.gate_resolution === 'human_required'
  const taskId = candidate?.task_id
  const isBusy = actionLoading

  const candidateReview = candidate?.ai_review as Record<string, unknown> | null
  const rejectReason =
    item.last_error ||
    item.reject_reason ||
    (typeof candidateReview?.reject_reason === 'string' ? candidateReview.reject_reason : null)

  const aiReview = (candidate?.ai_review as AIReviewResult | null) || null
  const verdict = aiReview?.verdict || (item.status === 'ai_rejected' ? 'reject' : item.status === 'pending_human_review' ? 'needs_human' : undefined)

  const statusMeta = getStatusDescriptionMeta(item.status)
  const statusDesc = statusMeta ? t(statusMeta.i18nKey, statusMeta.defaultDesc) : ''
  const slot = resolveSlotState(item)

  const renderStatusPill = () => {
    switch (item.status) {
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
        return <span data-testid="item-status-badge" className="px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">{item.status}</span>
    }
  }

  const renderStatusCell = () => {
    const hasSpecificDetail =
      (item.status === 'ai_rejected' && !!rejectReason) ||
      item.status === 'pending_human_review' ||
      (item.status === 'readback_failed' && !!(item.last_error || item.latest_writeback?.error))

    return (
      <div className="flex flex-col gap-1 items-start">
        <div className="flex flex-col gap-0.5 items-start">
          <HintTooltip
            text={statusDesc}
            showTriggerIcon={!!statusDesc}
            triggerLabel={t('mainImageWorkbench.actions.statusTooltipLabel', '查看状态说明')}
          >
            {renderStatusPill()}
          </HintTooltip>
          {item.status === 'pending_writeback' && isHumanRequired && (
            <span data-testid="human-required-badge" className="px-1.5 py-0.5 rounded text-[10px] bg-red-100 text-red-700 font-normal">
              {t('mainImageWorkbench.honest.humanRequiredTitle', '需要人工补图')}
            </span>
          )}
        </div>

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
        {!hasSpecificDetail && statusDesc && (
          <div data-testid="item-status-desc" className="text-[11px] text-gray-500 leading-snug line-clamp-2">
            {statusDesc}
          </div>
        )}
      </div>
    )
  }

  const renderSlotBadge = () => {
    if (slot.state === 'filled') {
      const tip = t('mainImageWorkbench.table.slotFilledTooltip', {
        count: slot.count,
        defaultValue: `已上传 ${slot.count} 张，且已确认为合规 3:4 主图`,
      })
      return (
        <HintTooltip text={tip}>
          <span
            data-testid="slot-status-badge"
            data-slot-state="filled"
            className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap bg-green-50 text-green-700 border border-green-200"
          >
            {t('mainImageWorkbench.table.slotFilled', '已填')}
          </span>
        </HintTooltip>
      )
    }
    if (slot.state === 'unverified') {
      const tip = t('mainImageWorkbench.table.slotUnverifiedTooltip', {
        count: slot.count,
        defaultValue: `已上传 ${slot.count} 张，但未确认是 3:4 比例`,
      })
      return (
        <HintTooltip text={tip}>
          <span
            data-testid="slot-status-badge"
            data-slot-state="unverified"
            className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap cursor-help bg-amber-50 text-amber-800 border border-amber-200"
          >
            {t('mainImageWorkbench.table.slotUnverified', '已填 · 规格待确认')}
          </span>
        </HintTooltip>
      )
    }
    const emptyTip = t('mainImageWorkbench.table.slotEmptyTooltip', '千牛 3:4 主图槽位暂无图片')
    return (
      <HintTooltip text={emptyTip}>
        <span
          data-testid="slot-status-badge"
          data-slot-state="empty"
          className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap bg-gray-100 text-gray-600 border border-gray-200"
        >
          {t('mainImageWorkbench.table.slotEmptyBadge', '空')}
        </span>
      </HintTooltip>
    )
  }

  const renderActionButtons = () => {
    return (
      <div className="flex items-center gap-1.5 flex-wrap">
        {(item.status === 'missing_3_4' || item.status === 'unscanned') && (
          <button
            type="button"
            data-testid="action-generate-btn"
            onClick={() => onGenerateOrRetry(item)}
            disabled={isBusy}
            aria-busy={isBusy}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
          >
            {isBusy && <BusySpinner />}
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.generate', '生成')}
          </button>
        )}

        {item.status === 'generating' && (
          taskId ? (
            <button
              type="button"
              onClick={() => onOpenTask?.(taskId)}
              className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 whitespace-nowrap"
            >
              {t('mainImageWorkbench.actions.viewTask', '查看任务')}
            </button>
          ) : (
            <span className="text-xs text-blue-600 animate-pulse whitespace-nowrap">{t('mainImageWorkbench.status.generating', '生成中')}</span>
          )
        )}

        {item.status === 'ai_reviewing' && (
          <span className="text-xs text-indigo-600 flex items-center gap-1 whitespace-nowrap">
            <span className="animate-spin inline-block">⟳</span>
            {t('mainImageWorkbench.status.ai_reviewing', 'AI 审核中')}
          </span>
        )}

        {item.status === 'ai_rejected' && (
          <>
            <button
              type="button"
              onClick={() => onViewReason(item)}
              className="px-2.5 py-1 text-xs font-medium bg-rose-50 text-rose-700 rounded border border-rose-200 hover:bg-rose-100 whitespace-nowrap"
            >
              {t('mainImageWorkbench.actions.viewReason', '查看原因')}
            </button>
            <button
              type="button"
              onClick={() => onGenerateOrRetry(item)}
              disabled={isBusy}
              aria-busy={isBusy}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
            >
              {isBusy && <BusySpinner />}
              {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerate', '重新生成')}
            </button>
          </>
        )}

        {item.status === 'pending_human_review' && (
          <button
            type="button"
            data-testid="action-review-btn"
            onClick={() => onOpenReview(item)}
            className="px-2.5 py-1 text-xs font-medium bg-purple-600 text-white rounded hover:bg-purple-700 whitespace-nowrap"
          >
            {t('mainImageWorkbench.actions.review', '去看图')}
          </button>
        )}

        {item.status === 'human_rejected' && (
          <button
            type="button"
            onClick={() => onGenerateOrRetry(item)}
            disabled={isBusy}
            aria-busy={isBusy}
            className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
          >
            {isBusy && <BusySpinner />}
            {isBusy ? t('mainImageWorkbench.actions.generating', '正在提交…') : t('mainImageWorkbench.actions.regenerateByFeedback', '按意见重生成')}
          </button>
        )}

        {item.status === 'pending_writeback' && (
          <>
            <button
              type="button"
              data-testid="action-writeback-btn"
              onClick={() => onWriteback(item)}
              disabled={isBusy}
              aria-busy={isBusy}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-orange-600 text-white rounded hover:bg-orange-700 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isBusy && <BusySpinner />}
              {isBusy ? t('mainImageWorkbench.actions.writingBack', '正在落位…') : t('mainImageWorkbench.actions.writeback', '补到千牛（落位）')}
            </button>
            {isHumanRequired && (
              <>
                <a
                  href={item.latest_writeback?.download_url || candidate?.download_url || candidate?.image_path}
                  download={`taobao_3x4_${item.item_id}.png`}
                  target="_blank"
                  rel="noreferrer"
                  className="px-2 py-1 text-xs font-medium bg-blue-50 text-blue-700 rounded border border-blue-200 hover:bg-blue-100 whitespace-nowrap"
                >
                  {t('mainImageWorkbench.actions.downloadImage', '下载图片')}
                </a>
                <a
                  href={item.latest_writeback?.manual_upload_url || DEFAULT_MANUAL_UPLOAD_URL}
                  target="_blank"
                  rel="noreferrer"
                  className="px-2 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded border border-gray-200 hover:bg-gray-200 whitespace-nowrap"
                >
                  {t('mainImageWorkbench.actions.openStorePage', '打开千牛页面')}
                </a>
              </>
            )}
          </>
        )}

        {item.status === 'writing' && (
          <span className="text-xs text-blue-600 flex items-center gap-1 whitespace-nowrap">
            <span className="animate-spin inline-block">⟳</span>
            {t('mainImageWorkbench.status.writing', '补图中')}
          </span>
        )}

        {item.status === 'pending_publish' && (
          <div className="flex flex-col gap-1 w-full">
            <div className="flex items-center gap-1.5 flex-wrap">
              <a
                href={item.latest_writeback?.manual_upload_url || DEFAULT_MANUAL_UPLOAD_URL}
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
                onClick={() => onReadback(item)}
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

        {item.status === 'readback_checking' && (
          <span className="text-xs text-indigo-600 flex items-center gap-1 whitespace-nowrap">
            <span className="animate-spin inline-block">⟳</span>
            {t('mainImageWorkbench.status.readback_checking', '回读中')}
          </span>
        )}

        {item.status === 'readback_failed' && (
          <>
            <button
              type="button"
              onClick={() => onViewEvidence(item)}
              className="px-2.5 py-1 text-xs font-medium bg-red-50 text-red-700 rounded border border-red-200 hover:bg-red-100 whitespace-nowrap"
            >
              {t('mainImageWorkbench.actions.viewEvidence', '查看证据')}
            </button>
            <button
              type="button"
              onClick={() => onReadback(item)}
              disabled={isBusy}
              aria-busy={isBusy}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
            >
              {isBusy && <BusySpinner />}
              {isBusy ? t('mainImageWorkbench.actions.rereading', '正在回读…') : t('mainImageWorkbench.actions.rereadback', '重新回读')}
            </button>
          </>
        )}

        {item.status === 'done' && (
          <button
            type="button"
            onClick={() => onOpenReview(item)}
            className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 whitespace-nowrap"
          >
            {t('mainImageWorkbench.actions.viewResult', '查看结果')}
          </button>
        )}
      </div>
    )
  }

  return (
    <tr className="hover:bg-gray-50/80 transition-colors border-b border-gray-100 last:border-b-0">
      <td className="py-2.5 px-2 align-middle">
        <input
          type="checkbox"
          checked={isChecked}
          onChange={() => onToggleSelect(item.id)}
          className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
        />
      </td>

      <td className="py-2.5 px-2.5 align-middle">
        <div className="font-medium text-gray-900 line-clamp-2 break-words" title={item.title}>
          {item.title}
        </div>
        <div className="text-[11px] text-gray-400 font-mono mt-0.5 truncate" title={item.item_id}>
          {t('mainImageWorkbench.table.itemId', { id: item.item_id, defaultValue: `ID: ${item.item_id}` })}
        </div>
      </td>

      <td className="py-2.5 px-2 align-middle">
        <div className="flex items-center gap-1 flex-wrap">
          {item.source_images && item.source_images.length > 0 ? (
            item.source_images.slice(0, 5).map((img: unknown, idx) => {
              const entry = img as Record<string, unknown> | string
              const url = typeof entry === 'string' ? entry : String(entry?.url || entry?.src || entry?.picture_path || '')
              return (
                <img
                  key={idx}
                  src={url}
                  alt={t('mainImageWorkbench.table.originalImageAlt', { index: idx + 1, defaultValue: `原图 ${idx + 1}` })}
                  className="w-9 h-9 object-cover rounded border border-gray-200 bg-gray-100 shrink-0"
                />
              )
            })
          ) : (
            <span className="text-gray-400 text-[11px] whitespace-nowrap">{t('mainImageWorkbench.table.noOriginalImages', '暂无原图')}</span>
          )}
        </div>
      </td>

      <td className="py-2.5 px-2 align-middle">
        <div className="flex items-center gap-2 min-w-0">
          {candidate?.download_url || candidate?.image_url || candidate?.image_path ? (
            <div className="relative group w-11 h-[58px] rounded overflow-hidden border border-gray-300 bg-gray-100 shadow-sm shrink-0">
              <img
                src={candidate.download_url || candidate.image_url || candidate.image_path}
                alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                className="w-full h-full object-cover"
              />
              {item.status === 'pending_human_review' && (
                <button
                  type="button"
                  data-testid="thumbnail-preview-btn"
                  onClick={() => onOpenReview(item)}
                  className="absolute inset-0 bg-black/40 text-white text-[10px] flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity"
                >
                  {t('mainImageWorkbench.actions.viewCandidate', '查看')}
                </button>
              )}
            </div>
          ) : (
            <div className="w-11 h-[58px] rounded border border-dashed border-gray-300 bg-gray-50 flex items-center justify-center text-gray-400 text-[10px] font-medium shrink-0">
              3:4
            </div>
          )}
          <div className="min-w-0 flex flex-col items-start gap-1">
            <span className="text-[11px] text-gray-500 font-medium whitespace-nowrap">
              {slot.state === 'empty'
                ? t('mainImageWorkbench.table.slotEmptyShort', '3:4 空位')
                : t('mainImageWorkbench.table.qianniu34Slot', '千牛 3:4 位')}
            </span>
            {renderSlotBadge()}
          </div>
        </div>
      </td>

      <td className="py-2.5 px-2 align-middle">
        {renderStatusCell()}
      </td>

      <td className="py-2.5 px-2 align-middle">
        {renderActionButtons()}
      </td>
    </tr>
  )
}
