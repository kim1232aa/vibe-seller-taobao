import { useTranslation } from 'react-i18next'
import type { Main34Item } from '../../types'
import { HintTooltip } from './HintTooltip'
import { hasCandidateRisk, type ResolvedSlot } from './statusConfig'

export interface SlotStripProps {
  variant: '1-1' | '3-4'
  item: Main34Item
  slots: ResolvedSlot[]
  busy?: boolean
  onOpenLightbox: (item: Main34Item, slotIndex: number) => void
  onRetrySlot?: (item: Main34Item, slotIndex: number) => void
}

export function SlotStrip({
  variant,
  item,
  slots,
  busy = false,
  onOpenLightbox,
  onRetrySlot,
}: SlotStripProps) {
  const { t } = useTranslation()

  if (variant === '1-1') {
    return (
      <div
        data-testid={`slot-strip-1-1-${item.id}`}
        className="flex items-start gap-1.5 flex-nowrap"
      >
        {slots.map(slot => (
          <div
            key={slot.slotIndex}
            data-testid={`slot-11-${slot.slotIndex}`}
            data-slot-state={slot.sourceUrl ? 'filled' : 'empty'}
            className={`w-[54px] h-[54px] aspect-square rounded relative overflow-hidden shrink-0 ${
              slot.sourceUrl
                ? 'border border-gray-200 bg-gray-100'
                : 'border border-dashed border-gray-300 bg-gray-50 flex flex-col items-center justify-center text-gray-400'
            }`}
          >
            {slot.sourceUrl ? (
              <button
                type="button"
                data-testid={`slot-11-${slot.slotIndex}-img`}
                onClick={() => onOpenLightbox(item, slot.slotIndex)}
                className="w-full h-full block focus:outline-none focus:ring-2 focus:ring-indigo-500 cursor-zoom-in"
                title={t('mainImageWorkbench.lightbox.openZoom', '查看大图对比')}
              >
                <img
                  src={slot.sourceUrl}
                  alt={t('mainImageWorkbench.table.originalImageAlt', {
                    index: slot.slotIndex,
                    defaultValue: `原图 ${slot.slotIndex}`,
                  })}
                  className="w-full h-full object-cover"
                />
              </button>
            ) : (
              <span className="text-[10px] leading-tight">
                {t('mainImageWorkbench.table.slotEmptyShort', '空位')}
              </span>
            )}
            <span className="pointer-events-none absolute top-0.5 left-0.5 px-1 rounded bg-black/55 text-white text-[9px] leading-tight font-medium">
              #{slot.slotIndex}
            </span>
          </div>
        ))}
      </div>
    )
  }

  const unverifiedTotal = slots.filter(s => s.state === 'unverified').length

  const renderSlotBadgeText = (slot: ResolvedSlot): { text: string; tone: string } | null => {
    if (slot.state === 'filled_on_qianniu') {
      return {
        text: t('mainImageWorkbench.table.slotQianniuFilled', '千牛已有'),
        tone: 'bg-green-600/90 text-white',
      }
    }
    if (slot.state === 'unverified') {
      return {
        text: t('mainImageWorkbench.table.slotUnverified', '已填 · 规格待确认'),
        tone: 'bg-amber-600/90 text-white',
      }
    }
    if (slot.state !== 'candidate') return null
    if (slot.humanDecision === 'approve') {
      return {
        text: t('mainImageWorkbench.table.slotApproved', '已确认'),
        tone: 'bg-emerald-600/90 text-white',
      }
    }
    if (slot.humanDecision === 'reject') {
      return {
        text: t('mainImageWorkbench.table.slotRejected', '已退回'),
        tone: 'bg-rose-600/90 text-white',
      }
    }
    if (slot.aiVerdict === 'reject') {
      return {
        text: t('mainImageWorkbench.table.slotAiReject', 'AI驳回'),
        tone: 'bg-rose-600/90 text-white',
      }
    }
    if (slot.aiVerdict === 'pass') {
      return {
        text: t('mainImageWorkbench.table.slotAiPass', 'AI通过'),
        tone: 'bg-emerald-600/90 text-white',
      }
    }
    if (slot.aiVerdict === 'needs_human') {
      return {
        text: t('mainImageWorkbench.table.slotAiNeedsHuman', '需人工'),
        tone: 'bg-purple-600/90 text-white',
      }
    }
    return {
      text: t('mainImageWorkbench.table.slotPendingReview', '待审核'),
      tone: 'bg-gray-700/80 text-white',
    }
  }

  return (
    <div
      data-testid={`slot-strip-3-4-${item.id}`}
      className="flex items-start gap-1.5 flex-nowrap"
    >
      {slots.map(slot => {
        const badge = renderSlotBadgeText(slot)
        const rejectReason = slot.humanNote || slot.aiReasons.join('；')
        const cardBorder =
          slot.state === 'filled_on_qianniu'
            ? 'border-green-300 bg-green-50'
            : slot.state === 'unverified'
              ? 'border-amber-300 bg-amber-50'
              : slot.state === 'candidate'
                ? slot.isRejected
                  ? 'border-rose-300 bg-rose-50'
                  : slot.isApproved
                    ? 'border-emerald-300 bg-emerald-50'
                    : 'border-indigo-200 bg-gray-100'
                : slot.state === 'no_source'
                  ? 'border-dashed border-slate-200 bg-slate-50/70 text-slate-400'
                  : 'border-dashed border-gray-300 bg-gray-50 text-gray-400'

        const tooltipParts: string[] = []
        if (slot.state === 'unverified') {
          tooltipParts.push(
            t('mainImageWorkbench.table.slotUnverifiedTooltip', {
              count: unverifiedTotal,
              defaultValue: `已上传 ${unverifiedTotal} 张，但未确认是 3:4 比例`,
            }),
          )
        } else if (slot.state === 'no_source') {
          tooltipParts.push(
            t('mainImageWorkbench.table.slotNoSourceTooltip', {
              index: slot.slotIndex,
              defaultValue: `第 ${slot.slotIndex} 格缺少 1:1 原图`,
            }),
          )
        }
        if (rejectReason) {
          tooltipParts.push(`#${slot.slotIndex}: ${rejectReason}`)
        }
        if (hasCandidateRisk(slot.candidate?.risk) && slot.candidate?.generation_note) {
          tooltipParts.push(slot.candidate.generation_note)
        }
        const tooltipText = tooltipParts.join(' · ')
        const methodTag =
          slot.state === 'candidate' && slot.candidate?.generation_method
            ? slot.candidate.generation_method === 'ai'
              ? t('mainImageWorkbench.humanReview.generationMethodAiBadge', 'AI')
              : t('mainImageWorkbench.humanReview.generationMethodExtendBadge', '扩边')
            : null
        const hasRisk = Boolean(slot.state === 'candidate' && hasCandidateRisk(slot.candidate?.risk))

        const slotBox = (
          <div
            data-testid={`slot-34-${slot.slotIndex}`}
            data-slot-state={slot.state}
            className={`w-[54px] h-[72px] aspect-[3/4] rounded border relative overflow-hidden shrink-0 ${cardBorder}`}
          >
            {slot.displayUrl ? (
              <button
                type="button"
                data-testid={`slot-34-${slot.slotIndex}-img`}
                onClick={() => onOpenLightbox(item, slot.slotIndex)}
                className="w-full h-full block focus:outline-none focus:ring-2 focus:ring-indigo-500 cursor-zoom-in"
                title={t('mainImageWorkbench.lightbox.openZoom', '查看大图对比')}
              >
                <img
                  src={slot.displayUrl}
                  alt={
                    slot.state === 'candidate'
                      ? t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')
                      : t('mainImageWorkbench.table.qianniuImageAlt', {
                          index: slot.slotIndex,
                          defaultValue: `千牛 3:4 主图 ${slot.slotIndex}`,
                        })
                  }
                  className="w-full h-full object-cover"
                />
              </button>
            ) : (
              <div className="w-full h-full flex flex-col items-center justify-center px-0.5 text-center">
                <span className="text-[9px] leading-tight font-medium">
                  {slot.state === 'no_source'
                    ? t('mainImageWorkbench.table.slotNoSource', '无原图')
                    : t('mainImageWorkbench.table.slotEmpty', '上传图片')}
                </span>
              </div>
            )}
            <span className="pointer-events-none absolute top-0.5 left-0.5 px-1 rounded bg-black/60 text-white text-[9px] leading-tight font-medium">
              #{slot.slotIndex}
            </span>
            {methodTag && (
              <span
                data-testid={`slot-34-${slot.slotIndex}-method`}
                className={`pointer-events-none absolute top-0.5 right-0.5 px-1 rounded text-[8px] leading-tight font-semibold ${
                  slot.candidate?.generation_method === 'ai'
                    ? 'bg-violet-600/90 text-white'
                    : 'bg-slate-700/85 text-white'
                }`}
              >
                {methodTag}
              </span>
            )}
            {hasRisk && (
              <span
                data-testid={`slot-34-${slot.slotIndex}-risk`}
                className="pointer-events-none absolute bottom-3.5 right-0.5 px-1 rounded bg-amber-500/95 text-white text-[8px] leading-tight font-semibold shadow-sm"
              >
                {t('mainImageWorkbench.humanReview.riskTextHeavy', '文字多')}
              </span>
            )}
            {badge && (
              <span
                className={`pointer-events-none absolute bottom-0 inset-x-0 px-0.5 py-0.5 text-[9px] leading-none text-center font-medium truncate ${badge.tone}`}
              >
                {badge.text}
              </span>
            )}
          </div>
        )

        return (
          <div key={slot.slotIndex} className="w-[54px] flex flex-col items-center gap-1 shrink-0">
            {tooltipText ? <HintTooltip text={tooltipText}>{slotBox}</HintTooltip> : slotBox}
            {slot.state === 'candidate' && slot.isRejected && (
              <>
                {rejectReason && (
                  <span
                    className="w-full text-[9px] text-rose-600 leading-tight truncate text-center"
                    title={rejectReason}
                  >
                    {rejectReason}
                  </span>
                )}
                {onRetrySlot && (
                  <button
                    type="button"
                    data-testid={`retry-slot-btn-${slot.slotIndex}`}
                    onClick={() => onRetrySlot(item, slot.slotIndex)}
                    disabled={busy}
                    className="w-full px-1 py-0.5 text-[9px] font-medium text-rose-700 bg-rose-50 border border-rose-200 rounded hover:bg-rose-100 disabled:opacity-50 whitespace-nowrap leading-tight"
                  >
                    {t('mainImageWorkbench.actions.regenerateSlot', '重做这一格')}
                  </button>
                )}
              </>
            )}
          </div>
        )
      })}
    </div>
  )
}
