import type React from 'react'
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Main34Item } from '../../types'
import { MAIN_34_REJECT_SUGGESTIONS, RejectSuggestionChips } from './rejectSuggestions'
import {
  formatBytes,
  formatCandidateFilename,
  formatGenerationNoteSummary,
  getCheckCategoryMeta,
  hasCandidateRisk,
  resolveItemSlots,
} from './statusConfig'
import { toInlinePreviewUrl } from './slotUploadHelpers'
import { canApproveCandidate as canApprove, canOverrideCandidate as canOverrideAiReject, canRegenerateSlot, hasValidOverride, localizeReviewReason, needsAiReview, reviewProgress } from './workbenchGuidance'

export interface HumanReviewModalProps {
  reviewItem: Main34Item
  initialSlotIndex?: number
  onClose: () => void
  onSubmit: (decision: 'approve' | 'reject', candidateIds: string[]) => Promise<void> | void
  onOverrideAiReject?: (candidateIds: string[]) => Promise<void> | void
  onResumeAiReview?: (item: Main34Item, candidateId: string) => Promise<void> | void
  reviewError?: string
  writebackBlocker?: string
  onWriteback?: (item: Main34Item) => void
  onRetrySlot?: (
    item: Main34Item,
    slotIndex: number,
    options?: { feedback?: string },
  ) => void
  onOpenLightbox?: (item: Main34Item, slotIndex: number) => void
  humanChecks: { check1: boolean; check2: boolean; check3: boolean }
  setHumanChecks: React.Dispatch<React.SetStateAction<{ check1: boolean; check2: boolean; check3: boolean }>>
  rejectNote: string
  setRejectNote: (note: string) => void
  submittingReview: boolean
}

export function HumanReviewModal({
  reviewItem,
  initialSlotIndex,
  onClose,
  onSubmit,
  onOverrideAiReject,
  onResumeAiReview,
  reviewError,
  writebackBlocker,
  onWriteback,
  onRetrySlot,
  onOpenLightbox,
  humanChecks,
  setHumanChecks,
  rejectNote,
  setRejectNote,
  submittingReview,
}: HumanReviewModalProps) {
  const { t } = useTranslation()
  const slots = useMemo(() => resolveItemSlots(reviewItem), [reviewItem])

  const defaultSlotIndex = useMemo(() => {
    if (initialSlotIndex && initialSlotIndex >= 1 && initialSlotIndex <= 5) {
      return initialSlotIndex
    }
    const pending = slots.find(
      s => s.state === 'candidate' && s.humanDecision === null,
    )
    if (pending) return pending.slotIndex
    const firstCand = slots.find(s => s.state === 'candidate')
    return firstCand?.slotIndex ?? 1
  }, [initialSlotIndex, slots])

  const [activeSlotIndex, setActiveSlotIndex] = useState(defaultSlotIndex)
  const [selectedCandIds, setSelectedCandIds] = useState<Set<string>>(new Set())

  const activeSlot = slots[activeSlotIndex - 1] ?? slots[0]
  const activeCandidate = activeSlot.candidate
  const borrowedLabel = activeSlot.referenceSlotIndex && activeSlot.referenceSlotIndex !== activeSlotIndex
    ? t('mainImageWorkbench.table.borrowedReference', { index: activeSlot.referenceSlotIndex })
    : !activeSlot.sourceUrl && activeSlot.referenceUrl
      ? t('mainImageWorkbench.table.recordedReference') : null
  const aiReview = activeSlot.aiReview
  const verdict = activeSlot.aiVerdict ?? (
    activeSlot.state === 'candidate' && reviewItem.status === 'pending_human_review' && aiReview
      ? 'needs_human'
      : undefined
  )
  const isReadOnly = reviewItem.status === 'done'
  const isReadyToWriteback = reviewItem.status === 'pending_writeback'

  const candidateSlots = slots.filter(s => s.state === 'candidate' && s.candidate)
  const squareSlots = slots.filter(s => !s.sourceUrl && s.squareCandidate && s.squareDisplayUrl)
  const currentCandidates = [
    ...candidateSlots.filter(s => s.displayUrl).map(s => s.candidate!),
    ...squareSlots.map(s => s.squareCandidate!),
  ]
  const approvable = currentCandidates.filter(canApprove)
  const overridableRejectedIds = currentCandidates
    .filter(c => !canApprove(c) && canOverrideAiReject(c))
    .map(c => c.candidate_id)
  const canUseNormalReview = reviewItem.status === 'pending_human_review' || reviewItem.status === 'pending_writeback'
  const remainingUnapprovedIds = canUseNormalReview ? approvable.filter(c => !c.human_review?.decision).map(c => c.candidate_id) : []
  const selectableIds = canUseNormalReview ? approvable.filter(c => selectedCandIds.has(c.candidate_id) && !hasValidOverride(c)).map(c => c.candidate_id) : []
  const canApproveAll = remainingUnapprovedIds.length > 0 || (Boolean(onOverrideAiReject) && overridableRejectedIds.length > 0)
  const canRecheck = reviewItem.status === 'pending_human_review' && currentCandidates.some(c => !hasValidOverride(c)) &&
    currentCandidates.every(c => c.human_review?.decision === 'approve' && canApprove(c))
  const hasReviewStatus = reviewItem.status === 'pending_human_review' || reviewItem.status === 'ai_rejected'
  const progress = hasReviewStatus ? reviewProgress(reviewItem, t) : null
  const canRetryActive = canRegenerateSlot(reviewItem) && Boolean(activeSlot.sourceUrl || activeSlot.referenceSlotIndex)

  const toggleCandidateSelect = (candidateId: string) => {
    setSelectedCandIds(prev => {
      const next = new Set(prev)
      if (next.has(candidateId)) next.delete(candidateId)
      else next.add(candidateId)
      return next
    })
  }

  const submitAndAdvance = async (decision: 'approve' | 'reject', candidateIds: string[]) => {
    if (candidateIds.length === 0) return
    await onSubmit(decision, candidateIds)
    setSelectedCandIds(prev => {
      const next = new Set(prev)
      candidateIds.forEach(id => next.delete(id))
      return next
    })
    const handledSet = new Set(candidateIds)
    const nextUnprocessed = slots.find(
      s =>
        s.slotIndex !== activeSlotIndex &&
        s.state === 'candidate' &&
        s.candidate &&
        !s.isApproved &&
        !s.isRejected &&
        !handledSet.has(s.candidate.candidate_id),
    )
    if (nextUnprocessed) {
      setActiveSlotIndex(nextUnprocessed.slotIndex)
    }
  }

  const slotTabBadge = (slot: typeof activeSlot) => {
    if (slot.state === 'filled_on_qianniu') {
      return {
        label: t('mainImageWorkbench.table.slotQianniuFilled', '千牛已有'),
        cls: 'bg-green-100 text-green-800',
      }
    }
    if (slot.state === 'unverified') {
      return {
        label: t('mainImageWorkbench.table.slotUnverified', '已填 · 规格待确认'),
        cls: 'bg-amber-100 text-amber-800',
      }
    }
    if (slot.state === 'no_source') {
      return {
        label: t('mainImageWorkbench.table.slotNoSource', '无原图'),
        cls: 'bg-slate-100 text-slate-500',
      }
    }
    if (slot.state === 'empty') {
      return {
        label: t('mainImageWorkbench.table.slotEmptyShort', '空位'),
        cls: 'bg-gray-100 text-gray-500',
      }
    }
    if (slot.humanDecision === 'approve') {
      return {
        label: t('mainImageWorkbench.table.slotApproved', '已确认'),
        cls: 'bg-emerald-100 text-emerald-800',
      }
    }
    if (slot.humanDecision === 'reject') {
      return {
        label: t('mainImageWorkbench.table.slotRejected', '已退回'),
        cls: 'bg-rose-100 text-rose-800',
      }
    }
    if (slot.aiVerdict === 'reject') {
      return {
        label: t('mainImageWorkbench.table.slotAiReject', 'AI驳回'),
        cls: 'bg-rose-100 text-rose-800',
      }
    }
    if (slot.aiVerdict === 'pass') {
      return {
        label: t('mainImageWorkbench.table.slotAiPass', 'AI通过'),
        cls: 'bg-emerald-100 text-emerald-700',
      }
    }
    if (slot.aiVerdict === 'needs_human') {
      return {
        label: t('mainImageWorkbench.table.slotAiNeedsHuman', '需人工'),
        cls: 'bg-purple-100 text-purple-800',
      }
    }
    return {
      label: t('mainImageWorkbench.table.slotPendingReview', '待审核'),
      cls: 'bg-gray-100 text-gray-700',
    }
  }

  const candSizeText = formatBytes(activeSlot.sizeBytes)
  const candResolution =
    activeSlot.width && activeSlot.height ? `${activeSlot.width}×${activeSlot.height}` : null
  const checks = aiReview?.vision?.checks ?? []
  const reasons = aiReview?.reasons?.length ? aiReview.reasons : aiReview?.vision?.reasons ?? []
  const complianceIssues = (aiReview?.vision?.compliance_issues ?? [])
    .map(issue => String(issue).trim())
    .filter(Boolean)

  return (
    <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl shadow-2xl max-w-4xl w-full max-h-[92vh] flex flex-col overflow-hidden">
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
            type="button"
            onClick={onClose}
            aria-label={t('mainImageWorkbench.humanReview.closeDialog', '关闭弹窗')}
            className="text-gray-400 hover:text-gray-600 text-lg leading-none p-1"
          >
            ✕
          </button>
        </div>

        {/* Body */}
        <div className="p-4 overflow-y-auto space-y-4 flex-1 text-xs">
          {/* Official specs + remaining status bar */}
          <div className="p-2.5 bg-amber-50 rounded-lg border border-amber-200 text-amber-800 text-[11px] flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 font-medium">
              <span>ℹ</span>
              <span>{t('mainImageWorkbench.humanReview.constraintOfficial', '官方规格：宽高比 3:4，推荐 1440×1920，最低 750×1000，至多上传 5 张；文件大小 ≤ 20MB')}</span>
            </div>
            {!isReadOnly && (isReadyToWriteback || remainingUnapprovedIds.length > 0) && (
              <span
                className={`px-2 py-0.5 rounded font-medium ${
                  isReadyToWriteback
                    ? 'bg-emerald-100 text-emerald-800'
                    : 'bg-white/80 text-amber-900 border border-amber-300'
                }`}
              >
                {isReadyToWriteback
                  ? t('mainImageWorkbench.humanReview.allConfirmedReady', '本次候选图已确认，可以补到千牛')
                  : t('mainImageWorkbench.humanReview.remainingUnconfirmed', {
                      count: remainingUnapprovedIds.length,
                      defaultValue: `还有 ${remainingUnapprovedIds.length} 张候选图待确认`,
                    })}
              </span>
            )}
          </div>

          {reviewError && <p role="alert" className="rounded border border-rose-200 bg-rose-50 p-2 text-rose-800">{reviewError}</p>}
          {progress?.message && <p className="rounded border border-amber-200 bg-amber-50 p-2 text-amber-900">{progress.message}</p>}
          {!isReadOnly && !hasReviewStatus && !canUseNormalReview && <p className="text-amber-800">{t('mainImageWorkbench.guidance.reviewAfterState')}</p>}
          {writebackBlocker && <p className="text-amber-800">{writebackBlocker}</p>}

          {/* Slot Switcher (#1 ~ #5) */}
          <div className="space-y-1.5">
            <div className="font-medium text-gray-700">
              {t('mainImageWorkbench.humanReview.slotSelectorTitle', '格位切换（#1 ~ #5）')}
            </div>
            <div className="grid grid-cols-5 gap-2">
              {slots.map(slot => {
                const isActive = slot.slotIndex === activeSlotIndex
                const candId = slot.candidate?.candidate_id
                const tabBadge = slotTabBadge(slot)
                return (
                  <div
                    key={slot.slotIndex}
                    className={`rounded-lg border p-1.5 transition-all flex flex-col gap-1 ${
                      isActive
                        ? 'border-indigo-600 ring-2 ring-indigo-200 bg-indigo-50/40'
                        : 'border-gray-200 bg-white hover:border-gray-300'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-semibold text-[11px] text-gray-800">
                        #{slot.slotIndex}
                      </span>
                      {canUseNormalReview && slot.state === 'candidate' && candId
                        && slot.candidate && canApprove(slot.candidate) && !hasValidOverride(slot.candidate) && (
                        <input
                          type="checkbox"
                          data-testid={`review-slot-check-${slot.slotIndex}`}
                          checked={selectedCandIds.has(candId)}
                          onChange={() => toggleCandidateSelect(candId)}
                          aria-label={t('mainImageWorkbench.guidance.selectSlot', { index: slot.slotIndex })}
                          className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                        />
                      )}
                    </div>
                    <button
                      type="button"
                      data-testid={`review-slot-tab-${slot.slotIndex}`}
                      onClick={() => setActiveSlotIndex(slot.slotIndex)}
                      aria-pressed={isActive}
                      className="w-full text-left space-y-1 focus-visible:outline-2 focus-visible:outline-indigo-600"
                    >
                      <div className="w-full aspect-[3/4] rounded overflow-hidden border border-gray-200 bg-gray-100 flex items-center justify-center">
                        {slot.displayUrl ? (
                          <img
                            src={toInlinePreviewUrl(slot.displayUrl)}
                            alt={`#${slot.slotIndex}`}
                            className="w-full h-full object-cover"
                          />
                        ) : (
                          <span className="text-[10px] text-gray-400">
                            {tabBadge.label}
                          </span>
                        )}
                      </div>
                      <div className={`text-[10px] font-medium text-center px-1 py-0.5 rounded truncate ${tabBadge.cls}`}>
                        {tabBadge.label}
                      </div>
                    </button>
                  </div>
                )
              })}
            </div>
          </div>

          {squareSlots.length > 0 && (
            <div className="flex flex-wrap gap-3">
              {squareSlots.map(slot => {
                const cand = slot.squareCandidate!
                const label = t('mainImageWorkbench.humanReview.squareCandidate', { index: slot.slotIndex })
                const src = toInlinePreviewUrl(slot.squareDisplayUrl)
                const canReview = remainingUnapprovedIds.includes(cand.candidate_id)
                return (
                  <div key={cand.candidate_id} className="space-y-1 rounded border p-2">
                    <a href={src} target="_blank" rel="noreferrer"><img src={src} alt={label} className="h-28 w-28 object-contain" /></a>
                    <label className="flex items-center gap-1">
                      {!isReadOnly && canReview && <input type="checkbox" checked={selectedCandIds.has(cand.candidate_id)} onChange={() => toggleCandidateSelect(cand.candidate_id)} />}
                      {label}
                    </label>
                    <span>{cand.human_review?.decision === 'approve' ? t('mainImageWorkbench.table.slotApproved')
                      : cand.human_review?.decision === 'reject' ? t('mainImageWorkbench.table.slotRejected')
                      : slot.squareCandidate?.ai_review?.verdict === 'reject' ? t('mainImageWorkbench.table.slotAiReject') : null}</span>
                    {hasReviewStatus && onResumeAiReview && needsAiReview(cand) && (
                      <button type="button" disabled={submittingReview} onClick={() => void onResumeAiReview(reviewItem, cand.candidate_id)}
                        className="block rounded border px-2 py-1 text-indigo-700 disabled:opacity-50">
                        {t(submittingReview ? 'mainImageWorkbench.guidance.reviewingNow' : 'mainImageWorkbench.guidance.resumeAiReview')}
                      </button>
                    )}
                    {!isReadOnly && onOverrideAiReject && slot.squareCandidate?.ai_review?.verdict === 'reject' && canOverrideAiReject(cand) && cand.human_review?.decision !== 'approve' && (
                      <button
                        type="button"
                        disabled={submittingReview}
                        onClick={() => void onOverrideAiReject([cand.candidate_id])}
                        className="block px-2 py-0.5 text-[11px] font-medium text-white bg-emerald-600 rounded hover:bg-emerald-700 disabled:opacity-50"
                      >
                        {t('mainImageWorkbench.humanReview.overrideAiReject', '人工放行（忽略 AI 驳回）')}
                      </button>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {/* Side-by-side comparison for active slot i */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-gray-50 p-3 rounded-lg border border-gray-200">
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-medium text-gray-800">
                  {borrowedLabel || t('mainImageWorkbench.humanReview.slotOriginalTitle', {
                    index: activeSlotIndex,
                    defaultValue: `第 #${activeSlotIndex} 张 1:1 原图`,
                  })}
                </span>
                {activeSlot.referenceUrl && onOpenLightbox && (
                  <button
                    type="button"
                    onClick={() => onOpenLightbox(reviewItem, activeSlotIndex)}
                    className="text-[11px] text-indigo-600 hover:underline"
                  >
                    {t('mainImageWorkbench.lightbox.openZoom', '查看大图对比')}
                  </button>
                )}
              </div>
              <div className="w-full aspect-square max-h-64 rounded border border-gray-200 bg-white overflow-hidden flex items-center justify-center">
                {activeSlot.referenceUrl ? (
                  <img
                    src={activeSlot.referenceUrl}
                    alt={borrowedLabel || t('mainImageWorkbench.table.originalImageAlt', {
                      index: activeSlotIndex,
                      defaultValue: `原图 ${activeSlotIndex}`,
                    })}
                    onClick={() => onOpenLightbox?.(reviewItem, activeSlotIndex)}
                    className="w-full h-full object-contain cursor-zoom-in"
                  />
                ) : (
                  <span className="text-gray-400">
                    {t('mainImageWorkbench.humanReview.slotMissingOriginalNotice', {
                      index: activeSlotIndex,
                      defaultValue: `第 #${activeSlotIndex} 格暂无对应 1:1 原图`,
                    })}
                  </span>
                )}
              </div>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-gray-800">
                  {activeSlot.state === 'filled_on_qianniu' || activeSlot.state === 'unverified'
                    ? t('mainImageWorkbench.humanReview.slotQianniuTitle', {
                        index: activeSlotIndex,
                        defaultValue: `第 #${activeSlotIndex} 格千牛已有 3:4 主图`,
                      })
                    : t('mainImageWorkbench.humanReview.slotCandidateTitle', {
                        index: activeSlotIndex,
                        defaultValue: `第 #${activeSlotIndex} 张 3:4 候选`,
                      })}
                </span>
                <div className="flex items-center gap-1.5 flex-wrap">
                  {activeCandidate?.generation_method && (
                    <span
                      data-testid={
                        activeCandidate.generation_method === 'upload'
                          ? 'review-candidate-upload-badge'
                          : undefined
                      }
                      className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                        activeCandidate.generation_method === 'ai'
                          ? 'bg-violet-100 text-violet-800'
                          : activeCandidate.generation_method === 'upload'
                            ? 'bg-sky-100 text-sky-800'
                            : 'bg-slate-100 text-slate-700'
                      }`}
                    >
                      {activeCandidate.generation_method === 'ai'
                        ? t('mainImageWorkbench.humanReview.generationMethodAi', 'AI 生成')
                        : activeCandidate.generation_method === 'upload'
                          ? t('mainImageWorkbench.slotUpload.uploadedLabel', '用户上传')
                          : t('mainImageWorkbench.humanReview.generationMethodExtend', '智能扩边')}
                    </span>
                  )}
                  {activeSlot.displayUrl && onOpenLightbox && (
                    <button
                      type="button"
                      onClick={() => onOpenLightbox(reviewItem, activeSlotIndex)}
                      className="text-[11px] text-indigo-600 hover:underline"
                    >
                      {t('mainImageWorkbench.lightbox.openZoom', '查看大图对比')}
                    </button>
                  )}
                </div>
              </div>

              <div className="w-full aspect-[3/4] max-h-64 rounded border border-gray-300 bg-white overflow-hidden flex items-center justify-center">
                {activeSlot.displayUrl ? (
                  <img
                    src={toInlinePreviewUrl(activeSlot.displayUrl)}
                    alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                    onClick={() => onOpenLightbox?.(reviewItem, activeSlotIndex)}
                    className="w-full h-full object-contain cursor-zoom-in"
                  />
                ) : (
                  <span className="text-gray-400">
                    {activeSlot.state === 'no_source'
                      ? t('mainImageWorkbench.humanReview.slotNoSourceNotice', {
                          index: activeSlotIndex,
                          defaultValue: `第 #${activeSlotIndex} 格缺少 1:1 原图，无法生成`,
                        })
                      : t('mainImageWorkbench.humanReview.slotEmptyNotice', {
                          index: activeSlotIndex,
                          defaultValue: `第 #${activeSlotIndex} 格暂无候选图`,
                        })}
                  </span>
                )}
              </div>

              {activeCandidate && (
                <div className="text-[11px] text-gray-500 flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="font-mono">
                    {formatCandidateFilename(
                      reviewItem.item_id,
                      activeSlotIndex,
                      'jpg',
                      activeCandidate.generation_method,
                    )}
                  </span>
                  {candResolution && <span>{candResolution}</span>}
                  {candSizeText && <span>{candSizeText}</span>}
                </div>
              )}

              {hasCandidateRisk(activeCandidate?.risk) && (
                <div className="p-2 rounded bg-amber-50 border border-amber-200 text-amber-900 text-[11px]">
                  {t('mainImageWorkbench.humanReview.riskWarning', {
                    risk: activeCandidate!.risk!
                      .split(',')
                      .map(part => part.trim())
                      .filter(part => part && part !== 'none')
                      .map(part =>
                        part === 'text_heavy'
                          ? t('mainImageWorkbench.humanReview.riskTextHeavy', '文字多')
                          : part === 'full_image_text_distortion'
                            ? t('mainImageWorkbench.humanReview.riskFullImageText', '整图文字风险')
                            : part,
                      )
                      .join('、'),
                    defaultValue: `风险提示：${activeCandidate!.risk}`,
                  })}
                </div>
              )}

              {activeCandidate?.generation_note && (
                <div className="p-2 rounded bg-slate-50 border border-slate-200 text-slate-700 text-[11px] break-words">
                  <span className="font-medium">
                    {t('mainImageWorkbench.humanReview.generationNoteLabel', '生成说明：')}
                  </span>
                  {formatGenerationNoteSummary(activeCandidate.generation_note)}
                </div>
              )}

              {/* Per-slot inline Approve / Override / Reject / Feedback-Redo */}
              {!isReadOnly && activeCandidate && activeSlot.state === 'candidate' && (
                <div className="flex items-center gap-2 pt-1 flex-wrap">
                  {hasReviewStatus && onResumeAiReview && needsAiReview(activeCandidate) && (
                    <button type="button" disabled={submittingReview} onClick={() => void onResumeAiReview(reviewItem, activeCandidate.candidate_id)}
                      className="rounded border border-indigo-300 px-3 py-1.5 text-indigo-700 disabled:opacity-50">
                      {t(submittingReview ? 'mainImageWorkbench.guidance.reviewingNow' : 'mainImageWorkbench.guidance.resumeAiReview')}
                    </button>
                  )}
                  {onOverrideAiReject && verdict === 'reject' && !hasValidOverride(activeCandidate) && canOverrideAiReject(activeCandidate) && (
                    <button
                      type="button"
                      data-testid="slot-override-ai-reject-btn"
                      disabled={submittingReview}
                      onClick={() => void onOverrideAiReject([activeCandidate.candidate_id])}
                      className="px-3 py-1.5 text-xs font-medium text-white bg-emerald-600 rounded-lg hover:bg-emerald-700 disabled:opacity-50"
                    >
                      {t('mainImageWorkbench.humanReview.overrideAiReject', '人工放行（忽略 AI 驳回）')}
                    </button>
                  )}
                  <button
                    type="button"
                    data-testid="slot-approve-btn"
                    disabled={submittingReview || !canUseNormalReview || !canApprove(activeCandidate) || hasValidOverride(activeCandidate)}
                    onClick={() => submitAndAdvance('approve', [activeCandidate.candidate_id])}
                    className="px-3 py-1.5 text-xs font-medium text-white bg-indigo-600 rounded-lg hover:bg-indigo-700 disabled:opacity-50"
                  >
                    {t('mainImageWorkbench.humanReview.confirmThisSlot', '确认这张')}
                  </button>
                  <button
                    type="button"
                    data-testid="slot-reject-btn"
                    disabled={submittingReview || reviewItem.status !== 'pending_human_review' || verdict === 'reject'}
                    onClick={() => submitAndAdvance('reject', [activeCandidate.candidate_id])}
                    className="px-3 py-1.5 text-xs font-medium text-rose-700 bg-rose-50 border border-rose-300 rounded-lg hover:bg-rose-100 disabled:opacity-50"
                  >
                    {t('mainImageWorkbench.humanReview.rejectThisSlot', '退回这张')}
                  </button>
                  {onRetrySlot && (
                    <button
                      type="button"
                      data-testid="slot-feedback-retry-btn"
                      disabled={submittingReview || !canRetryActive}
                      onClick={() => onRetrySlot(reviewItem, activeSlotIndex, rejectNote.trim() ? { feedback: rejectNote.trim() } : undefined)}
                      className="px-3 py-1.5 text-xs font-medium text-amber-800 bg-amber-50 border border-amber-300 rounded-lg hover:bg-amber-100 disabled:opacity-50"
                    >
                      {rejectNote.trim()
                        ? t('mainImageWorkbench.actions.regenerateSlotWithFeedback', '按意见重做这一格')
                        : t('mainImageWorkbench.actions.regenerateSlot', '重做这一格')}
                    </button>
                  )}
                </div>
              )}
              {!isReadOnly && activeCandidate && activeSlot.state === 'candidate' && onRetrySlot && !canRetryActive && (
                <p className="text-amber-800">{t(canRegenerateSlot(reviewItem)
                  ? 'mainImageWorkbench.guidance.redoNoReference'
                  : 'mainImageWorkbench.guidance.editAfterState')}</p>
              )}
            </div>
          </div>

          {/* Per-slot AI Review Results (strictly dynamic, no fake checkmarks when aiReview is null) */}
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
                {t('mainImageWorkbench.humanReview.aiReviewTitle', {
                  index: activeSlotIndex,
                  defaultValue: `第 #${activeSlotIndex} 格 AI 审核结论`,
                })}
                {' · '}
                {verdict === 'pass'
                  ? t('mainImageWorkbench.humanReview.aiReviewPassed', 'AI 审核：通过')
                  : verdict === 'reject'
                    ? t('mainImageWorkbench.humanReview.aiReviewRejected', 'AI 审核：未通过')
                    : verdict === 'needs_human'
                      ? t('mainImageWorkbench.humanReview.aiReviewNeedsHuman', 'AI 审核：需要人工检查')
                      : activeCandidate && needsAiReview(activeCandidate)
                        ? t('mainImageWorkbench.guidance.aiReviewMissingTitle')
                        : t('mainImageWorkbench.humanReview.aiReviewEmpty', '未执行 AI 审核，需人工核对')}
              </span>
            </div>

            {checks.length > 0 ? (
              <ul className="space-y-1.5 list-none pl-0">
                {checks.map(chk => {
                  const cat = getCheckCategoryMeta(chk.key)
                  return (
                    <li key={chk.key} className="flex items-center gap-1.5 flex-wrap">
                      <span className={chk.passed === true ? 'text-green-600' : chk.passed === false ? 'text-red-600 font-bold' : 'text-amber-600'}>
                        {chk.passed === true ? '✓' : chk.passed === false ? '✗' : '?'}
                      </span>
                      {cat && (
                        <span className="px-1.5 py-0.5 rounded bg-white/80 border border-current/20 text-[10px] font-medium">
                          {t(cat.i18nKey, cat.defaultLabel)}
                        </span>
                      )}
                      <span>{t(`mainImageWorkbench.visionChecks.${chk.key}`, chk.key)}</span>
                      {chk.reason && <span className="text-gray-600 text-[11px]">({localizeReviewReason(chk.reason, t)})</span>}
                    </li>
                  )
                })}
              </ul>
            ) : reasons.length > 0 ? (
              <ul className="space-y-1 list-disc list-inside">
                {reasons.map((r, idx) => (
                  <li key={idx}>{localizeReviewReason(r, t)}</li>
                ))}
              </ul>
            ) : complianceIssues.length === 0 ? (
              <div className="text-purple-700 italic text-[11px]">
                {activeCandidate && needsAiReview(activeCandidate)
                  ? t('mainImageWorkbench.guidance.resumeAiReviewHint')
                  : t('mainImageWorkbench.humanReview.aiReviewEmpty', '未执行 AI 审核，需人工核对')}
              </div>
            ) : null}

            {complianceIssues.length > 0 && (
              <div
                data-testid="ai-compliance-issues"
                className="mt-2 p-2 rounded bg-amber-50 border border-amber-300 text-amber-900 text-[11px] font-medium break-words"
              >
                <span>{t('mainImageWorkbench.humanReview.complianceIssuesLabel', '合规/安全提示：')}</span>
                <span>{complianceIssues.join('；')}</span>
              </div>
            )}
          </div>

          {/* 3 Manual Checkboxes */}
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

          {/* Reject Feedback Note */}
          {!isReadOnly && (
            <div className="space-y-1.5">
              <label className="block font-medium text-gray-700">
                {t('mainImageWorkbench.humanReview.rejectPromptTitle', '退回重做意见')}
              </label>
              <RejectSuggestionChips
                suggestions={MAIN_34_REJECT_SUGGESTIONS}
                value={rejectNote}
                onChange={setRejectNote}
                testIdPrefix="human-review-reject-chip"
              />
              <textarea
                data-testid="human-review-reject-note"
                value={rejectNote}
                onChange={e => setRejectNote(e.target.value)}
                placeholder={t('mainImageWorkbench.humanReview.rejectPlaceholder', '请写明需要调整的细节（如：背景过暗、商品边缘毛糙、文字有误）')}
                className="w-full h-16 p-2 text-xs border border-gray-300 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500"
              />
            </div>
          )}
        </div>

        {/* Footer actions */}
        <div className="p-4 border-t border-gray-200 bg-gray-50 flex flex-wrap items-center justify-between gap-2">
          {!isReadOnly ? (
            <>
              <div className="flex items-center gap-2 flex-wrap">
                <button
                  type="button"
                  onClick={() => submitAndAdvance('reject', selectableIds)}
                  disabled={submittingReview || reviewItem.status !== 'pending_human_review' || selectableIds.length === 0}
                  className="px-3 py-1.5 text-xs font-medium text-rose-700 bg-rose-50 border border-rose-300 rounded-lg hover:bg-rose-100 disabled:opacity-50"
                >
                  {t('mainImageWorkbench.humanReview.rejectSelectedSlots', '退回所选')}
                </button>
                <button
                  type="button"
                  onClick={() => submitAndAdvance('approve', selectableIds)}
                  disabled={submittingReview || selectableIds.length === 0}
                  className="px-3 py-1.5 text-xs font-medium text-indigo-700 bg-indigo-50 border border-indigo-300 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
                >
                  {t('mainImageWorkbench.humanReview.confirmSelectedSlots', {
                    count: selectableIds.length,
                    defaultValue: `确认已选的 ${selectableIds.length} 张`,
                  })}
                </button>
              </div>

              <div className="flex items-center gap-2 flex-wrap">
                <button
                  type="button"
                  onClick={onClose}
                  className="px-3 py-1.5 text-xs font-medium text-gray-700 bg-white border border-gray-300 rounded-lg hover:bg-gray-50"
                >
                  {t('mainImageWorkbench.humanReview.close', '关闭')}
                </button>
                <button
                  type="button"
                  data-testid="approve-all-slots-btn"
                  onClick={async () => {
                    if (remainingUnapprovedIds.length > 0) {
                      await submitAndAdvance('approve', remainingUnapprovedIds)
                    }
                    if (onOverrideAiReject && overridableRejectedIds.length > 0) {
                      await onOverrideAiReject(overridableRejectedIds)
                    }
                  }}
                  disabled={submittingReview || !canApproveAll}
                  className="px-4 py-1.5 text-xs font-medium text-white bg-indigo-600 rounded-lg hover:bg-indigo-700 disabled:opacity-50 shadow-sm"
                >
                  {submittingReview
                    ? t('mainImageWorkbench.humanReview.submitting', '正在处理…')
                    : t('mainImageWorkbench.humanReview.confirmAllSlots', '全部确认')}
                </button>
                {canRecheck && <button type="button" disabled={submittingReview}
                  onClick={() => submitAndAdvance('approve', currentCandidates.filter(c => !hasValidOverride(c)).map(c => c.candidate_id))}
                  className="px-3 py-1.5 border rounded">{t('mainImageWorkbench.humanReview.recheckApproval')}</button>}
                {isReadyToWriteback && onWriteback && (
                  <button
                    type="button"
                    data-testid="modal-writeback-btn"
                    disabled={submittingReview || Boolean(writebackBlocker)}
                    onClick={() => {
                      onClose()
                      onWriteback(reviewItem)
                    }}
                    className="px-4 py-1.5 text-xs font-medium text-white bg-orange-600 rounded-lg hover:bg-orange-700 disabled:opacity-50 shadow-sm"
                  >
                    {t('mainImageWorkbench.actions.writeback', '补到千牛（落位）')}
                  </button>
                )}
              </div>
            </>
          ) : (
            <div className="flex justify-end w-full">
              <button
                type="button"
                onClick={onClose}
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
}
