import type React from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { CandidateOut, Main34Item } from '../../types'
import { MAIN_34_REJECT_SUGGESTIONS, RejectSuggestionChips } from './rejectSuggestions'
import { SlotUploadPrecheckModal } from './SlotUploadPrecheckModal'
import { precheckImageFile, type LocalPrecheckResult } from './slotUploadHelpers'
import {
  extractCandidateRejectReason,
  resolveItemSlots,
  type ResolvedSlot,
} from './statusConfig'
import { actionHint, canApproveCandidate, canEditSlot, canRegenerateSlot, hasValidOverride, localizeReviewReason, needsAiReview } from './workbenchGuidance'

export interface SquareSlotStripProps {
  item: Main34Item
  slots: ResolvedSlot[]
  busy?: boolean
  onOpenLightbox: (item: Main34Item, slotIndex: number) => void
  onRetrySlot?: (
    item: Main34Item,
    slotIndex: number,
    options?: { feedback?: string },
  ) => void
  onGenerateSlot?: (
    item: Main34Item,
    slotIndex: number,
    options?: {
      borrowSourceSlot?: number
      referenceSlots?: number[]
      targetAspect?: '3:4' | '1:1'
      feedback?: string
    },
  ) => Promise<void> | void
  onUploadSlot?: (
    item: Main34Item,
    slotIndex: number,
    file: File,
    onProgress: (percent: number) => void,
    options?: { targetAspect?: '1:1' | '3:4'; referenceSlots?: number[] },
  ) => Promise<CandidateOut | void>
  onWithdrawSlot?: (item: Main34Item, slotIndex: number, aspect?: '1:1' | '3:4') => Promise<void> | void
  onApproveSlot?: (item: Main34Item, candidateId: string, slotIndex: number) => Promise<void> | void
  onOverrideSlot?: (item: Main34Item, candidateId: string, slotIndex: number) => Promise<void> | void
  onRejectSlot?: (
    item: Main34Item,
    candidateId: string,
    slotIndex: number,
    note?: string,
  ) => Promise<void> | void
  precheckFile?: (file: File, targetAspect?: '1:1' | '3:4') => Promise<LocalPrecheckResult>
}

interface PendingPrecheckItem {
  slotIndex: number
  file: File
  result: LocalPrecheckResult
}

type SlotBusyAction = 'uploading' | 'approving' | 'rejecting' | 'withdrawing' | 'generating'

export function SquareSlotStrip({
  item,
  slots: providedSlots,
  busy = false,
  onOpenLightbox,
  onRetrySlot,
  onGenerateSlot,
  onUploadSlot,
  onWithdrawSlot,
  onApproveSlot,
  onOverrideSlot,
  onRejectSlot,
  precheckFile = precheckImageFile,
}: SquareSlotStripProps) {
  const { t } = useTranslation()
  const editable = canEditSlot(item)
  const canGenerate = canRegenerateSlot(item)
  const reviewable = item.status === 'pending_human_review' || item.status === 'pending_writeback'
  const slots = useMemo(
    () => (providedSlots && providedSlots.length > 0 ? providedSlots : resolveItemSlots(item)),
    [providedSlots, item],
  )

  const [openMenuSlot, setOpenMenuSlot] = useState<number | null>(null)
  const [sqRejectNote, setSqRejectNote] = useState<string | null>(null)
  const [sqFeedbackNote, setSqFeedbackNote] = useState('')
  const [slotBusy, setSlotBusy] = useState<Record<number, SlotBusyAction>>({})
  const [slotErrors, setSlotErrors] = useState<Record<number, string>>({})
  const [precheckQueue, setPrecheckQueue] = useState<PendingPrecheckItem[]>([])

  const inFlightSlotsRef = useRef<Set<number>>(new Set())
  const pendingFileSlotRef = useRef<number | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const containerRef = useRef<HTMLDivElement | null>(null)

  const toggleMenu = useCallback((slotIndex: number) => {
    setSqRejectNote(null)
    setSqFeedbackNote('')
    setOpenMenuSlot(prev => (prev === slotIndex ? null : slotIndex))
  }, [])

  useEffect(() => {
    if (openMenuSlot === null) return
    const openSlot = openMenuSlot
    const menuEl = containerRef.current?.querySelector<HTMLElement>(
      `[data-testid="slot-11-menu-${openSlot}"]`,
    )
    menuEl?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')?.focus()

    const handleOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setSqRejectNote(null)
        setOpenMenuSlot(null)
      }
    }
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      setSqRejectNote(null)
      setOpenMenuSlot(null)
      containerRef.current
        ?.querySelector<HTMLElement>(`[data-menu-trigger="${openSlot}"]:not(:disabled)`)
        ?.focus()
    }
    document.addEventListener('mousedown', handleOutside)
    window.addEventListener('keydown', handleEscape)
    return () => {
      document.removeEventListener('mousedown', handleOutside)
      window.removeEventListener('keydown', handleEscape)
    }
  }, [openMenuSlot])

  const borrowKey = slots.filter(s => s.sourceUrl).map(s => s.slotIndex).join(',')
  const borrowableSourceSlots = useMemo(
    () => (borrowKey ? borrowKey.split(',').map(Number) : []),
    [borrowKey],
  )
  const [squareRefPicks, setSquareRefPicks] = useState<number[]>(() => borrowableSourceSlots)

  useEffect(() => {
    setSquareRefPicks(borrowableSourceSlots)
  }, [borrowableSourceSlots])

  const toggleSquareRef = (n: number) => {
    setSquareRefPicks(prev => {
      const next = prev.includes(n) ? prev.filter(x => x !== n) : [...prev, n]
      return next.sort((a, b) => a - b)
    })
  }

  const runSlotAction = useCallback(
    async (slotIndex: number, kind: SlotBusyAction, fn: () => Promise<void>) => {
      if (busy || inFlightSlotsRef.current.has(slotIndex)) return
      inFlightSlotsRef.current.add(slotIndex)
      setSlotBusy(prev => ({ ...prev, [slotIndex]: kind }))
      setSlotErrors(prev => {
        if (!(slotIndex in prev)) return prev
        const next = { ...prev }
        delete next[slotIndex]
        return next
      })
      try {
        await fn()
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : String(err)
        setSlotErrors(prev => ({ ...prev, [slotIndex]: msg }))
      } finally {
        inFlightSlotsRef.current.delete(slotIndex)
        setSlotBusy(prev => {
          const next = { ...prev }
          delete next[slotIndex]
          return next
        })
      }
    },
    [busy],
  )

  const performUpload = useCallback(
    async (slotIndex: number, file: File) => {
      if (!onUploadSlot || !editable) return
      await runSlotAction(slotIndex, 'uploading', async () => {
        await onUploadSlot(
          item,
          slotIndex,
          file,
          () => {},
          {
            targetAspect: '1:1',
            referenceSlots: [...squareRefPicks],
          },
        )
      })
    },
    [editable, item, onUploadSlot, runSlotAction, squareRefPicks],
  )

  const handleSelectedFileForSlot = useCallback(
    async (slotIndex: number, file: File) => {
      if (busy || inFlightSlotsRef.current.has(slotIndex)) return
      const check = await precheckFile(file, '1:1')
      if (!check.ok) {
        setPrecheckQueue(prev => [...prev, { slotIndex, file, result: check }])
        return
      }
      await performUpload(slotIndex, file)
    },
    [busy, performUpload, precheckFile],
  )

  const openFilePickerForSlot = (slotIndex: number) => {
    setSqRejectNote(null)
    setOpenMenuSlot(null)
    if (busy || inFlightSlotsRef.current.has(slotIndex)) return
    pendingFileSlotRef.current = slotIndex
    if (fileInputRef.current) {
      fileInputRef.current.value = ''
      fileInputRef.current.click()
    }
  }

  const handleFileInputChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    const targetSlot = pendingFileSlotRef.current
    e.target.value = ''
    if (!file || targetSlot === null) return
    await handleSelectedFileForSlot(targetSlot, file)
  }

  const activePrecheck = precheckQueue[0] ?? null
  const effectiveGenerateHandler = onGenerateSlot ?? onRetrySlot

  const rejectedSquareNotes = slots
    .filter(s => !s.sourceUrl && s.squareCandidate)
    .map(s => {
      const sqCand = s.squareCandidate!
      const isRej =
        sqCand.human_review?.decision === 'reject' ||
        (sqCand.ai_review as Record<string, unknown> | null)?.verdict === 'reject'
      if (!isRej || hasValidOverride(sqCand)) return null
      const reason = extractCandidateRejectReason(sqCand)
      return reason ? { slotIndex: s.slotIndex, reason } : null
    })
    .filter((entry): entry is { slotIndex: number; reason: string } => entry !== null)

  return (
    <div ref={containerRef} className="flex flex-col gap-1">
      {/* Five 44px slots never fit one track at panel widths, so the strip
          wraps instead of clipping: every slot stays visible and clickable. */}
      <div
        data-testid={`slot-strip-1-1-${item.id}`}
        className="flex flex-wrap items-start gap-1"
      >
        {onUploadSlot && (
          <input
            ref={fileInputRef}
            type="file"
            accept="image/jpeg,image/png"
            data-testid={`slot-file-input-square-${item.id}`}
            onChange={handleFileInputChange}
            className="hidden"
          />
        )}
        {slots.map(slot => {
          const sqCand = slot.squareCandidate
          const sqUrl = slot.squareDisplayUrl
          const isMenuOpen = openMenuSlot === slot.slotIndex
          const canSupplement11 =
            !slot.sourceUrl &&
            Boolean(onUploadSlot || effectiveGenerateHandler) &&
            (borrowableSourceSlots.length > 0 || Boolean(onUploadSlot))
          const isSlotBusy = Boolean(slotBusy[slot.slotIndex])
          const sqApproved = sqCand?.human_review?.decision === 'approve'
          const sqAiReview = sqCand?.ai_review as {
            verdict?: string
            deterministic?: { ok?: boolean } | null
          } | null
          const sqAiRejected = sqAiReview?.verdict === 'reject'
          const sqDetOk = sqAiReview?.deterministic?.ok !== false
          const sqRejected =
            sqCand?.human_review?.decision === 'reject' || Boolean(sqCand && sqAiRejected && !hasValidOverride(sqCand))
          return (
            <div key={slot.slotIndex} className="relative flex flex-col items-center gap-0.5 w-[44px] shrink-0">
              {slotErrors[slot.slotIndex] && (
                <div role="alert" className="self-start w-36 z-20 p-1.5 rounded bg-rose-50 border border-rose-300 text-rose-700 text-[10px] break-words shadow-sm">
                  {slotErrors[slot.slotIndex]}
                </div>
              )}
              <div
                data-testid={`slot-11-${slot.slotIndex}`}
                data-slot-state={slot.sourceUrl ? 'filled' : sqCand ? 'candidate' : 'empty'}
                className={`w-[44px] h-[44px] aspect-square rounded relative overflow-hidden shrink-0 ${
                  slot.sourceUrl
                    ? 'border border-gray-200 bg-gray-100'
                    : sqCand
                      ? sqApproved
                        ? 'border-2 border-emerald-500 bg-emerald-50'
                        : sqRejected
                          ? 'border-2 border-rose-400 bg-rose-50'
                          : 'border-2 border-indigo-400 bg-indigo-50'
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
                ) : sqCand && sqUrl ? (
                  <button
                    type="button"
                    data-testid={`slot-11-${slot.slotIndex}-trigger`}
                    data-menu-trigger={slot.slotIndex}
                    disabled={busy || isSlotBusy}
                    onClick={() => toggleMenu(slot.slotIndex)}
                    className="w-full h-full block focus:outline-none focus:ring-2 focus:ring-indigo-500 cursor-pointer"
                    title={t('mainImageWorkbench.slotUpload.squareCandidateHint', '点击审核或重做 1:1 补图')}
                  >
                    <img
                      src={sqUrl}
                      data-testid={`slot-11-${slot.slotIndex}-cand-img`}
                      alt={`1:1 #${slot.slotIndex}`}
                      className="w-full h-full object-cover"
                    />
                  </button>
                ) : canSupplement11 ? (
                  <button
                    type="button"
                    data-testid={`slot-11-${slot.slotIndex}-trigger`}
                    data-menu-trigger={slot.slotIndex}
                    disabled={busy || isSlotBusy}
                    onClick={() => toggleMenu(slot.slotIndex)}
                    className="w-full h-full flex flex-col items-center justify-center text-[10px] font-medium text-indigo-600 hover:bg-indigo-50 disabled:opacity-50"
                    title={t('mainImageWorkbench.slotUpload.supplementSquareHint', {
                      index: slot.slotIndex,
                      defaultValue: `为第 ${slot.slotIndex} 格生成 1:1 主图`,
                    })}
                  >
                    {isSlotBusy ? '…' : t('mainImageWorkbench.slotUpload.supplementSquareShort', '补1:1')}
                  </button>
                ) : (
                  <span className="text-[10px] leading-tight">
                    {t('mainImageWorkbench.table.slotEmptyShort', '空位')}
                  </span>
                )}
                <span className="pointer-events-none absolute top-0.5 left-0.5 px-1 rounded bg-black/55 text-white text-[9px] leading-tight font-medium">
                  #{slot.slotIndex}
                </span>
                {!slot.sourceUrl && sqCand && (
                  <span
                    className={`pointer-events-none absolute bottom-0 inset-x-0 text-center text-[8px] leading-tight font-medium text-white ${
                      sqApproved ? 'bg-emerald-600/90' : sqRejected ? 'bg-rose-600/90' : 'bg-indigo-600/90'
                    }`}
                  >
                    {sqApproved ? '1:1已确' : sqRejected ? '1:1重做' : '1:1待审'}
                  </span>
                )}
              </div>

              {slot.sourceUrl && sqCand && item.status !== 'done' && (
                <button
                  type="button"
                  data-testid={`slot-11-stale-${slot.slotIndex}`}
                  data-menu-trigger={slot.slotIndex}
                  disabled={busy || isSlotBusy}
                  onClick={() => toggleMenu(slot.slotIndex)}
                  className="text-[10px] text-gray-600 hover:underline"
                >
                  {t('mainImageWorkbench.slotUpload.viewSavedSquare', '看候选')}
                </button>
              )}
              {isMenuOpen && (!slot.sourceUrl || sqCand) && (
                <div
                  role="menu"
                  data-testid={`slot-11-menu-${slot.slotIndex}`}
                  className={`absolute top-full mt-1 z-30 ${
                    sqRejectNote !== null ? 'min-w-[240px] max-w-[280px]' : 'min-w-[160px]'
                  } rounded-lg bg-white border border-gray-200 shadow-lg p-2 text-left ${
                    slot.slotIndex >= 4 ? 'right-0' : 'left-0'
                  }`}
                >
                  {slot.sourceUrl && sqCand && (
                    <div className="mb-1.5 space-y-1 text-[10px] text-gray-600">
                      <p>{t('mainImageWorkbench.slotUpload.squareAlreadyFilled', '千牛已有方图，候选仅供查看')}</p>
                      {sqUrl && <img src={sqUrl} alt={`1:1 #${slot.slotIndex}`} className="w-16 h-16 object-contain" />}
                    </div>
                  )}
                  {!editable && <p className="mb-1 text-[10px] text-amber-800">{actionHint(item, t)}</p>}
                  {!slot.sourceUrl && sqCand && needsAiReview(sqCand) && editable && (
                    <p className="mb-1 text-[10px] text-amber-800">{t('mainImageWorkbench.guidance.aiMissing', { slots: `#${slot.slotIndex} (1:1)` })}</p>
                  )}
                  {editable && item.status !== 'done' && !slot.sourceUrl && sqCand && sqAiRejected && sqDetOk && onOverrideSlot && !sqApproved && (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid={`slot-11-override-${slot.slotIndex}`}
                      disabled={busy || isSlotBusy}
                      onClick={() => {
                        setSqRejectNote(null)
                        setOpenMenuSlot(null)
                        void runSlotAction(slot.slotIndex, 'approving', async () => {
                          await onOverrideSlot(item, sqCand.candidate_id, slot.slotIndex)
                        })
                      }}
                      className="w-full px-2 py-1 mb-1 text-[11px] font-semibold text-emerald-800 bg-emerald-50 hover:bg-emerald-100 rounded text-left"
                    >
                      {t('mainImageWorkbench.slotUpload.overrideSquareAiReject', '人工放行 1:1（忽略 AI 驳回）')}
                    </button>
                  )}
                  {reviewable && !slot.sourceUrl && sqCand && onApproveSlot && !sqApproved && canApproveCandidate(sqCand) && (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid={`slot-11-approve-${slot.slotIndex}`}
                      disabled={busy || isSlotBusy}
                      onClick={() => {
                        setSqRejectNote(null)
                        setOpenMenuSlot(null)
                        void runSlotAction(slot.slotIndex, 'approving', async () => {
                          await onApproveSlot(item, sqCand.candidate_id, slot.slotIndex)
                        })
                      }}
                      className="w-full px-2 py-1 mb-1 text-[11px] font-medium text-emerald-700 bg-emerald-50 hover:bg-emerald-100 rounded text-left"
                    >
                      {t('mainImageWorkbench.slotUpload.confirmSquare', '确认这张 1:1')}
                    </button>
                  )}
                  {item.status === 'pending_human_review' && !slot.sourceUrl && sqCand && !sqAiRejected && onRejectSlot && (
                    <>
                      <button
                        type="button"
                        role="menuitem"
                        data-testid={`slot-11-reject-${slot.slotIndex}`}
                        disabled={busy || isSlotBusy}
                        onClick={() => {
                          if (sqRejectNote === null) {
                            setSqRejectNote('')
                            return
                          }
                          const noteToSubmit = sqRejectNote
                          setSqRejectNote(null)
                          setOpenMenuSlot(null)
                          void runSlotAction(slot.slotIndex, 'rejecting', async () => {
                            await onRejectSlot(item, sqCand.candidate_id, slot.slotIndex, noteToSubmit)
                          })
                        }}
                        className="w-full px-2 py-1 mb-1 text-[11px] text-rose-700 hover:bg-rose-50 rounded text-left"
                      >
                        {sqRejectNote === null
                          ? t('mainImageWorkbench.slotUpload.rejectSquare', '退回 1:1')
                          : t('mainImageWorkbench.slotUpload.confirmRejectSquare', '确认退回 1:1')}
                      </button>
                      {sqRejectNote !== null && (
                        <div className="mb-1.5 space-y-1.5">
                          <RejectSuggestionChips
                            suggestions={MAIN_34_REJECT_SUGGESTIONS}
                            value={sqRejectNote}
                            onChange={setSqRejectNote}
                            testIdPrefix={`slot-11-reject-chip-${slot.slotIndex}`}
                            compact
                          />
                          <input
                            type="text"
                            data-testid={`slot-11-reject-note-${slot.slotIndex}`}
                            value={sqRejectNote}
                            onChange={e => setSqRejectNote(e.target.value)}
                            onKeyDown={e => {
                              if (e.key === 'Enter') {
                                e.preventDefault()
                                const noteToSubmit = sqRejectNote
                                setSqRejectNote(null)
                                setOpenMenuSlot(null)
                                void runSlotAction(slot.slotIndex, 'rejecting', async () => {
                                  await onRejectSlot(item, sqCand.candidate_id, slot.slotIndex, noteToSubmit)
                                })
                              }
                            }}
                            placeholder={t('mainImageWorkbench.slotUpload.rejectNotePlaceholder', '退回原因（按意见重生成会用到）')}
                            className="w-full px-2 py-1 text-[11px] border border-gray-300 rounded focus:outline-none focus:ring-1 focus:ring-rose-400"
                          />
                        </div>
                      )}
                    </>
                  )}
                  {editable && sqCand && onWithdrawSlot && item.status !== 'done' && (
                    <button
                      type="button"
                      role="menuitem"
                      data-testid={`slot-11-withdraw-${slot.slotIndex}`}
                      disabled={busy || isSlotBusy}
                      onClick={() => {
                        setSqRejectNote(null)
                        setOpenMenuSlot(null)
                        void runSlotAction(slot.slotIndex, 'withdrawing', async () => {
                          await onWithdrawSlot(item, slot.slotIndex, '1:1')
                        })
                      }}
                      className="w-full px-2 py-1 mb-1 text-[11px] font-medium text-rose-700 hover:bg-rose-50 rounded text-left"
                    >
                      {t('mainImageWorkbench.slotUpload.withdrawSlot', '撤掉这一格')}
                    </button>
                  )}
                  {!slot.sourceUrl && (
                    <>
                      <div className="text-[10px] text-gray-500 mb-1">
                        {t('mainImageWorkbench.slotUpload.squareRefPickLabel', '参考前面原图生成 1:1：')}
                      </div>
                      <div className="flex flex-wrap gap-1.5 mb-1.5">
                        {borrowableSourceSlots.map(n => (
                          <label key={n} className="inline-flex items-center gap-0.5 text-[10px] text-gray-700 cursor-pointer">
                            <input
                              type="checkbox"
                              data-testid={`slot-11-ref-${n}`}
                              checked={squareRefPicks.includes(n)}
                              onChange={() => toggleSquareRef(n)}
                              className="rounded border-gray-300"
                            />
                            #{n}
                          </label>
                        ))}
                      </div>
                      {onUploadSlot && (
                        <button
                          type="button"
                          role="menuitem"
                          data-testid={`slot-11-upload-${slot.slotIndex}`}
                          disabled={busy || isSlotBusy || !editable}
                          onClick={() => openFilePickerForSlot(slot.slotIndex)}
                          className="w-full px-2 py-1 mb-1 text-[11px] font-medium text-sky-700 bg-sky-50 hover:bg-sky-100 rounded text-left"
                        >
                          {t('mainImageWorkbench.slotUpload.uploadSquare', '上传本地 1:1 图片')}
                        </button>
                      )}
                      {sqCand && (
                        <input
                          type="text"
                          data-testid={`slot-11-feedback-note-${slot.slotIndex}`}
                          value={sqFeedbackNote}
                          onChange={e => setSqFeedbackNote(e.target.value)}
                          placeholder={t('mainImageWorkbench.slotUpload.feedbackPlaceholder', '输入改图要求，AI 会自动改写提示词重画')}
                          className="w-full px-2 py-1 mb-1.5 text-[11px] border border-gray-300 rounded focus:outline-none focus:ring-1 focus:ring-indigo-500"
                        />
                      )}
                      {editable && !canGenerate && <p className="mb-1 text-[10px] text-amber-800">{t('mainImageWorkbench.guidance.editAfterState')}</p>}
                      {editable && canGenerate && squareRefPicks.length === 0 && <p className="mb-1 text-[10px] text-amber-800">{t(borrowableSourceSlots.length
                        ? 'mainImageWorkbench.guidance.pickReference'
                        : 'mainImageWorkbench.guidance.redoNoReference')}</p>}
                      <button
                        type="button"
                        role="menuitem"
                        data-testid={`slot-11-generate-${slot.slotIndex}`}
                        disabled={busy || isSlotBusy || !canGenerate || !effectiveGenerateHandler || squareRefPicks.length === 0}
                        onClick={() => {
                          const feedback = sqFeedbackNote.trim()
                          setSqRejectNote(null)
                          setSqFeedbackNote('')
                          setOpenMenuSlot(null)
                          if (!effectiveGenerateHandler) return
                          const picked = [...squareRefPicks]
                          void runSlotAction(slot.slotIndex, 'generating', async () => {
                            await effectiveGenerateHandler(item, slot.slotIndex, {
                              referenceSlots: picked,
                              targetAspect: '1:1',
                              ...(feedback ? { feedback } : {}),
                            })
                          })
                        }}
                        className="w-full px-2 py-1 text-[11px] text-white bg-indigo-600 rounded hover:bg-indigo-700 disabled:opacity-40 whitespace-nowrap"
                      >
                        {sqCand
                          ? t('mainImageWorkbench.slotUpload.regenerateSquare', '重做 1:1')
                          : t('mainImageWorkbench.slotUpload.generateSquare', '生成 1:1')}
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {rejectedSquareNotes.length > 0 && (
        <div
          data-testid={`slot-11-reject-reasons-${item.id}`}
          className="w-full rounded bg-rose-50 border border-rose-200 px-2 py-1 text-[11px] text-rose-700 leading-snug space-y-0.5 break-words"
        >
          {rejectedSquareNotes.map(entry => (
            <div key={entry.slotIndex} className="break-words">
              <span className="font-semibold">#{entry.slotIndex}：</span>
              <span>{localizeReviewReason(entry.reason, t)}</span>
            </div>
          ))}
        </div>
      )}

      {activePrecheck && (
        <SlotUploadPrecheckModal
          slotIndex={activePrecheck.slotIndex}
          targetAspect="1:1"
          file={activePrecheck.file}
          result={activePrecheck.result}
          onCancel={() => setPrecheckQueue(prev => prev.slice(1))}
          onConfirm={() => {
            const current = activePrecheck
            setPrecheckQueue(prev => prev.slice(1))
            void performUpload(current.slotIndex, current.file)
          }}
        />
      )}
    </div>
  )
}
