import type { TFunction } from 'i18next'
import {
  formatGenerationNoteSummary,
  hasCandidateRisk,
  type ResolvedSlot,
  type SlotSummary,
} from './statusConfig'
import { hasHumanTakeover, localizeReviewReason, needsAiReview } from './workbenchGuidance'

export function renderSlotBadgeText(
  slot: ResolvedSlot,
  t: TFunction<'translation'>,
): { text: string; tone: string } | null {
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

export function slotCardBorder(slot: ResolvedSlot, isDragTarget: boolean): string {
  if (isDragTarget) {
    return 'border-indigo-500 ring-2 ring-indigo-400 bg-indigo-50'
  }
  if (slot.state === 'filled_on_qianniu') {
    return 'border-green-300 bg-green-50'
  }
  if (slot.state === 'unverified') {
    return 'border-amber-300 bg-amber-50'
  }
  if (slot.state === 'candidate') {
    if (slot.isRejected) return 'border-rose-300 bg-rose-50'
    if (slot.isApproved) return 'border-emerald-300 bg-emerald-50'
    return 'border-indigo-200 bg-gray-100'
  }
  if (slot.state === 'no_source') {
    return 'border-dashed border-slate-200 bg-slate-50/70 text-slate-400'
  }
  return 'border-dashed border-gray-300 bg-gray-50 text-gray-400'
}

export function slotStateText(
  slot: ResolvedSlot,
  t: TFunction<'translation'>,
): string {
  if (slot.state === 'filled_on_qianniu') {
    return t('mainImageWorkbench.slotUpload.slotStateQianniu', '千牛已有')
  }
  if (slot.state === 'unverified') {
    return t('mainImageWorkbench.slotUpload.slotStateUnverified', '已填但规格待确认')
  }
  if (slot.state === 'no_source') {
    return t('mainImageWorkbench.slotUpload.slotStateNoSource', '无原图，可上传本地图片')
  }
  if (slot.state === 'empty') {
    return t('mainImageWorkbench.slotUpload.slotStateEmpty', '空位，可上传或生成')
  }
  if (slot.humanDecision === 'approve') {
    return t('mainImageWorkbench.slotUpload.slotStateApproved', '候选图已确认')
  }
  if (slot.isRejected) {
    return t('mainImageWorkbench.slotUpload.slotStateRejected', '候选图已退回')
  }
  return t('mainImageWorkbench.slotUpload.slotStateCandidate', '候选图待审核')
}

export function slotAriaLabel(
  slot: ResolvedSlot,
  t: TFunction<'translation'>,
): string {
  const stateText = slotStateText(slot, t)
  return t('mainImageWorkbench.slotUpload.slotAriaLabel', {
    index: slot.slotIndex,
    state: stateText,
    defaultValue: `第 ${slot.slotIndex} 格 3:4 主图，当前状态：${stateText}`,
  })
}

export function slotTooltipText(
  slot: ResolvedSlot,
  unverifiedTotal: number,
  t: TFunction<'translation'>,
): string {
  const rejectReason = slot.humanNote || slot.aiReasons.join('；')
  const parts: string[] = []
  if (slot.state === 'unverified') {
    parts.push(
      t('mainImageWorkbench.table.slotUnverifiedTooltip', {
        count: unverifiedTotal,
        defaultValue: `已上传 ${unverifiedTotal} 张，但未确认是 3:4 比例`,
      }),
    )
  } else if (slot.state === 'no_source') {
    parts.push(
      t('mainImageWorkbench.table.slotNoSourceTooltip', {
        index: slot.slotIndex,
        defaultValue: `第 ${slot.slotIndex} 格缺少 1:1 原图`,
      }),
    )
  }
  if (rejectReason) parts.push(`#${slot.slotIndex}: ${rejectReason}`)
  if (hasCandidateRisk(slot.candidate?.risk) && slot.candidate?.generation_note) {
    const summary = formatGenerationNoteSummary(slot.candidate.generation_note)
    if (summary) parts.push(summary)
  }
  return parts.join(' · ')
}

export function formatSlotBreakdownLines(
  slots: ResolvedSlot[],
  t: TFunction<'translation'>,
): string[] {
  return slots.map(s => {
    if (s.state === 'filled_on_qianniu') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.slotQianniuFilled', '千牛已有')}`
    }
    if (s.state === 'unverified') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.slotUnverified', '已填 · 规格待确认')}`
    }
    if (s.state === 'no_source') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.slotNoSource', '无原图')}`
    }
    if (s.state === 'empty') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.slotEmptyShort', '空位')}`
    }
    if (s.humanDecision === 'approve') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.slotApproved', '已确认')}`
    }
    if (s.humanDecision === 'reject') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.slotRejected', '已退回')}${s.humanNote ? ` (${s.humanNote})` : ''}`
    }
    if (s.aiVerdict === 'pass') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.aiPassedPrefix', 'AI：通过')}`
    }
    if (s.aiVerdict === 'reject') {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.table.slotAiReject', 'AI驳回')}${s.aiReasons.length ? ` (${localizeReviewReason(s.aiReasons.join(', '), t)})` : ''}`
    }
    if (s.candidate && needsAiReview(s.candidate)) {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.guidance.aiReviewMissingTitle')}`
    }
    if (s.candidate && hasHumanTakeover(s.candidate)) {
      return `#${s.slotIndex}: ${t('mainImageWorkbench.guidance.humanTookOver')}`
    }
    return `#${s.slotIndex}: ${t('mainImageWorkbench.table.aiNeedsHumanPrefix', 'AI：需要人工检查')}`
  })
}

export function formatSlotSummaryParts(
  summary: SlotSummary,
  t: TFunction<'translation'>,
): string[] {
  const parts: string[] = [
    t('mainImageWorkbench.table.slotSummaryFilled', {
      filled: summary.covered,
      total: summary.total,
      defaultValue: `已补 ${summary.covered}/${summary.total} 格`,
    }),
  ]
  if (summary.aiPassedCount > 0) {
    parts.push(
      t('mainImageWorkbench.table.slotSummaryAiPass', {
        count: summary.aiPassedCount,
        defaultValue: `AI 通过 ${summary.aiPassedCount}`,
      }),
    )
  }
  if (summary.aiNeedsHumanCount > 0) {
    parts.push(
      t('mainImageWorkbench.table.slotSummaryNeedsHuman', {
        count: summary.aiNeedsHumanCount,
        defaultValue: `需人工 ${summary.aiNeedsHumanCount}`,
      }),
    )
  }
  if (summary.aiRejectedCount > 0) {
    parts.push(
      t('mainImageWorkbench.table.slotSummaryAiReject', {
        count: summary.aiRejectedCount,
        defaultValue: `AI 驳回 ${summary.aiRejectedCount}`,
      }),
    )
  }
  if (summary.humanRejectedCount > 0) {
    parts.push(
      t('mainImageWorkbench.table.slotSummaryHumanReject', {
        count: summary.humanRejectedCount,
        defaultValue: `已退回 ${summary.humanRejectedCount}`,
      }),
    )
  }
  if (summary.approvedCount > 0) {
    parts.push(
      t('mainImageWorkbench.table.slotSummaryApproved', {
        count: summary.approvedCount,
        defaultValue: `已确认 ${summary.approvedCount}`,
      }),
    )
  }
  return parts
}
