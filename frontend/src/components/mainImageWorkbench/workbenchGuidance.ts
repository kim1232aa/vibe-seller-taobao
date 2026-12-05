import type { TFunction } from 'i18next'
import type { Main34BannerNotice } from '../../api'
import type { AIReviewResult, CandidateOut, Main34Item, WritebackPlanResponse } from '../../types'
import { isBatchEligibleStatus } from './batchJobHelpers'
import { hasValidOverride, resolveItemSlots } from './statusConfig'

export { hasValidOverride } from './statusConfig'

export type BatchAction = 'approve' | 'writeback' | 'generate' | 'clear'
const NS = 'mainImageWorkbench.guidance'

const busyStatuses = new Set(['generating', 'ai_reviewing', 'writing', 'pending_publish', 'readback_checking'])

export function isWorkbenchBusy(item: Main34Item) {
  return busyStatuses.has(item.status)
}

export function canClearCandidates(item: Main34Item) {
  return !isWorkbenchBusy(item) && Boolean(
    item.candidates?.length || item.latest_candidate || item.current_candidate,
  )
}

export function canEditSlot(item: Main34Item) {
  return item.status === 'ai_reviewing' || !isWorkbenchBusy(item)
}

export function canRegenerateSlot(item: Main34Item) {
  return isBatchEligibleStatus(item.status) || item.status === 'pending_human_review'
}

export function hasHumanTakeover(candidate: CandidateOut) {
  const review = candidate.human_review
  const takeover = review && 'takeover' in review ? review.takeover : null
  const verdict = candidate.ai_review?.verdict
  return Boolean(takeover && typeof takeover === 'object' &&
    'by' in takeover && typeof takeover.by === 'string' && takeover.by &&
    'at' in takeover && typeof takeover.at === 'string' && takeover.at &&
    verdict !== 'pass' && verdict !== 'needs_human' && verdict !== 'reject' &&
    (candidate.ai_review as AIReviewResult | null)?.deterministic?.ok !== false)
}

export function needsAiReview(candidate: CandidateOut) {
  const method = candidate.generation_method?.trim().toLowerCase()
  const generated = method === 'ai' || (!method && /_ai\.[^./\\]+$/i.test(candidate.image_path))
  const verdict = candidate.ai_review?.verdict
  return generated && !hasValidOverride(candidate) && !hasHumanTakeover(candidate) &&
    verdict !== 'pass' && verdict !== 'needs_human' && verdict !== 'reject'
}

export function canApproveCandidate(candidate: CandidateOut) {
  return hasValidOverride(candidate) ||
    (candidate.ai_review?.verdict !== 'reject' && !needsAiReview(candidate))
}

export function canOverrideCandidate(candidate: CandidateOut) {
  return candidate.ai_review?.verdict === 'reject' &&
    (candidate.ai_review as AIReviewResult | null)?.deterministic?.ok !== false
}

export function reviewableSlots(item: Main34Item) {
  return resolveItemSlots(item).flatMap(slot => {
    const result: { index: number; aspect: '3:4' | '1:1'; candidate: CandidateOut }[] = []
    if (slot.state === 'candidate' && slot.candidate) {
      result.push({ index: slot.slotIndex, aspect: '3:4', candidate: slot.candidate })
    }
    if (!slot.sourceUrl && slot.squareCandidate) {
      result.push({ index: slot.slotIndex, aspect: '1:1', candidate: slot.squareCandidate })
    }
    return result
  })
}

type ReviewSlot = ReturnType<typeof reviewableSlots>[number]

function formatSlots(slots: ReviewSlot[]) {
  return slots.map(({ index, aspect }) => aspect === '1:1' ? `#${index} (1:1)` : `#${index}`).join(', ')
}

export function reviewProgress(item: Main34Item, t: TFunction) {
  const slots = reviewableSlots(item)
  const missing = slots.filter(({ candidate }) =>
    candidate.human_review?.decision !== 'approve' || !canApproveCandidate(candidate),
  )
  const awaitingAi = missing.filter(({ candidate }) => needsAiReview(candidate))
  const rejects = missing.filter(({ candidate }) =>
    candidate.ai_review?.verdict === 'reject' && !canApproveCandidate(candidate),
  )
  const humanRejected = missing.filter(({ candidate }) =>
    candidate.human_review?.decision === 'reject' && canApproveCandidate(candidate),
  )
  const canConfirm = missing.filter(({ candidate }) =>
    candidate.human_review?.decision !== 'reject' && canApproveCandidate(candidate),
  )
  const messages = []
  if (awaitingAi.length) messages.push(t(`${NS}.aiMissing`, { slots: formatSlots(awaitingAi) }))
  const canOverride = rejects.filter(({ candidate }) => canOverrideCandidate(candidate))
  if (canOverride.length) messages.push(t(`${NS}.aiRejectedSlots`, { slots: formatSlots(canOverride) }))
  const specFailure = rejects.filter(({ candidate }) => !canOverrideCandidate(candidate))
  if (specFailure.length) messages.push(t(`${NS}.specFailedSlots`, { slots: formatSlots(specFailure) }))
  if (humanRejected.length) messages.push(t(`${NS}.humanRejectedSlots`, { slots: formatSlots(humanRejected) }))
  if (canConfirm.length) messages.push(t(`${NS}.humanMissing`, { slots: formatSlots(canConfirm) }))
  if (!slots.length) messages.push(t(`${NS}.noCandidates`))
  else if (!missing.length && item.status === 'pending_human_review') {
    messages.push(t(slots.every(({ candidate }) => hasValidOverride(candidate)) ? `${NS}.overviewRecheckBlocked` : `${NS}.recheck`))
  }
  return { slots, missing, awaitingAi, message: messages.join(' · ') }
}

export function writebackPlanBlocker(plan: WritebackPlanResponse | undefined, t: TFunction) {
  if (plan?.ready !== false) return ''
  return plan.missing_slots?.length
    ? t(`${NS}.writebackPlanSlots`, { slots: plan.missing_slots.map(slot => `#${slot}`).join(', ') })
    : t(`${NS}.writebackPlanUnavailable`)
}

export function statusLabel(itemStatus: string, t: TFunction) {
  return t(`mainImageWorkbench.status.${itemStatus}`, itemStatus)
}

export function actionHint(item: Main34Item, t: TFunction): string {
  switch (item.status) {
    case 'pending_human_review': return reviewProgress(item, t).message
    case 'unscanned': return t(`${NS}.scanNext`)
    case 'missing_3_4': return t(`${NS}.generateNext`)
    case 'ai_rejected': return t(`${NS}.aiRejectedNext`)
    case 'human_rejected': return t(`${NS}.humanRejectedNext`)
    case 'pending_writeback': return t(`${NS}.writebackNext`)
    case 'generating':
    case 'ai_reviewing': return t(`${NS}.waitForWork`)
    case 'pending_publish': return t(`${NS}.publishNext`)
    case 'writing':
    case 'readback_checking': return t(`${NS}.waitForWriteback`)
    case 'readback_failed': return t(`${NS}.readbackNext`)
    case 'done': return t(`${NS}.doneNext`)
    case 'skipped': return t(`${NS}.skippedNext`)
    default: return t(`${NS}.refreshNext`)
  }
}

export interface BlockedItem {
  id: string
  item?: Main34Item
  reason: string
  locateOnly?: boolean
}

export function partitionSelection(
  ids: Set<string>, items: Main34Item[], action: BatchAction, t: TFunction, busy: Record<string, boolean>,
  planBlocker?: (item: Main34Item) => string,
) {
  const byId = new Map(items.map(item => [item.id, item]))
  const eligible: Main34Item[] = []
  const blocked: BlockedItem[] = []
  const unloaded: string[] = []
  for (const [id, item] of byId) {
    if (!ids.has(id)) continue
    const reviewable = action === 'approve' && item.status === 'pending_human_review' ? reviewableSlots(item) : []
    const mayRun = action === 'generate' ? isBatchEligibleStatus(item.status)
      : action === 'clear' ? canClearCandidates(item)
        : action === 'writeback' ? item.status === 'pending_writeback'
          : reviewable.some(({ candidate }) => !hasValidOverride(candidate)) &&
            reviewable.every(({ candidate }) =>
              candidate.human_review?.decision !== 'reject' && canApproveCandidate(candidate),
            )
    const writebackBlocker = action === 'writeback' && mayRun ? planBlocker?.(item) : ''
    if (mayRun && !busy[item.id] && !writebackBlocker) eligible.push(item)
    else blocked.push({ id, item, reason: writebackBlocker || (busy[item.id] ? t(`${NS}.waitForWork`)
      : action === 'clear' && !isWorkbenchBusy(item) ? t(`${NS}.nothingToClear`)
        : actionHint(item, t)) })
  }
  for (const id of ids) if (!byId.has(id)) unloaded.push(id)
  return { eligible, blocked, unloaded }
}

export function blockedBatchNotice(
  action: BatchAction, eligible: number, blocked: BlockedItem[], t: TFunction,
  result?: Main34BannerNotice | null, unknownCount = 0,
): Main34BannerNotice | null {
  if (!blocked.length && !unknownCount) return result ?? null
  const allOutside = (status: string) => eligible === 0 && unknownCount === 0 &&
    blocked.length > 0 && blocked.every(row => row.item && !row.locateOnly && row.item.status !== status)
  const text = action === 'writeback' && allOutside('pending_writeback')
    ? t('mainImageWorkbench.batchWritebackNone')
    : action === 'approve' && allOutside('pending_human_review')
      ? t('mainImageWorkbench.batchApproveNone') : ''
  return {
    type: result?.type === 'error' ? 'error' : 'info',
    text: [text, result?.text].filter(Boolean).join(' · '),
    summary: t(`${NS}.batchCounts`, { eligible, blocked: blocked.length + unknownCount }),
    details: [
      ...blocked.map(({ item, reason, id, locateOnly }) => ({
        id: item?.item_id ?? id,
        text: item ? t(`${NS}.blockedItem`, {
          title: item.title || item.item_id, id: item.item_id, status: statusLabel(item.status, t), reason,
        }) : reason,
        item, locateOnly,
      })),
      ...(unknownCount ? [{ id: 'unloaded', text: t(`${NS}.unloaded`, { count: unknownCount }) }] : []),
    ],
  }
}

export function localizeReviewReason(text: string, t: TFunction): string {
  return text
    .replace(/^还差格位未确认:\s*(.*)$/, (_, slots: string) => t(`${NS}.unconfirmedDetail`, { slots }))
    .replace(/^已退回格位:\s*/, t(`${NS}.returnedDetail`))
    .replace(/\b[a-z]+(?:_[a-z\d]+)+\b/g, code => t(`${NS}.reason.${code}`, code))
}
