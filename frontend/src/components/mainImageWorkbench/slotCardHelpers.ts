import type { TFunction } from 'i18next'
import { hasCandidateRisk, type ResolvedSlot } from './statusConfig'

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
    parts.push(slot.candidate.generation_note)
  }
  return parts.join(' · ')
}
