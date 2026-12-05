import type React from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { CandidateOut, Main34Item } from '../../types'
import { HintTooltip } from './HintTooltip'
import { Slot34Card } from './Slot34Card'
import { slotAriaLabel, slotStateText, slotTooltipText } from './slotCardHelpers'
import { SlotActionMenu } from './SlotActionMenu'
import { SlotLibraryPicker } from './SlotLibraryPicker'
import { SlotUploadPrecheckModal } from './SlotUploadPrecheckModal'
import {
  precheckImageFile,
  type LocalPrecheckResult,
} from './slotUploadHelpers'
import { SquareSlotStrip } from './SquareSlotStrip'
import { actionHint, canApproveCandidate, canEditSlot, canOverrideCandidate, canRegenerateSlot, localizeReviewReason, needsAiReview } from './workbenchGuidance'
import {
  extractCandidateRejectReason,
  resolveItemSlots,
  type ResolvedSlot,
} from './statusConfig'

export interface SlotStripProps {
  variant: '1-1' | '3-4'
  item: Main34Item
  slots: ResolvedSlot[]
  busy?: boolean
  onOpenLightbox: (item: Main34Item, slotIndex: number) => void
  onRetrySlot?: (
    item: Main34Item,
    slotIndex: number,
    options?: { feedback?: string },
  ) => void
  // M39 upload interaction layer (all optional; M36 layout works without them).
  // The third argument names a borrow source for a slot that has no 1:1 image
  // of its own; the server requires it explicitly and never infers one.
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
  onUseLibraryImage?: (item: Main34Item, slotIndex: number, imageId: string) => Promise<void>
  onWithdrawSlot?: (item: Main34Item, slotIndex: number, aspect?: '1:1' | '3:4') => Promise<void> | void
  onApproveSlot?: (
    item: Main34Item,
    candidateId: string,
    slotIndex: number,
  ) => Promise<void> | void
  onOverrideSlot?: (
    item: Main34Item,
    candidateId: string,
    slotIndex: number,
  ) => Promise<void> | void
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

export function SlotStrip(props: SlotStripProps) {
  if (props.variant === '1-1') {
    return (
      <SquareSlotStrip
        item={props.item}
        slots={props.slots}
        busy={props.busy}
        onOpenLightbox={props.onOpenLightbox}
        onRetrySlot={props.onRetrySlot}
        onGenerateSlot={props.onGenerateSlot}
        onUploadSlot={props.onUploadSlot}
        onWithdrawSlot={props.onWithdrawSlot}
        onApproveSlot={props.onApproveSlot}
        onOverrideSlot={props.onOverrideSlot}
        onRejectSlot={props.onRejectSlot}
        precheckFile={props.precheckFile}
      />
    )
  }
  return <PortraitSlotStrip {...props} />
}

function PortraitSlotStrip({
  item,
  slots: providedSlots,
  busy = false,
  onOpenLightbox,
  onRetrySlot,
  onGenerateSlot,
  onUploadSlot,
  onUseLibraryImage,
  onWithdrawSlot,
  onApproveSlot,
  onOverrideSlot,
  onRejectSlot,
  precheckFile = precheckImageFile,
}: SlotStripProps) {
  const { t } = useTranslation()
  const slots = useMemo(
    () => (providedSlots && providedSlots.length > 0 ? providedSlots : resolveItemSlots(item)),
    [providedSlots, item],
  )
  const interactive = Boolean(onUploadSlot)
  const editable = canEditSlot(item)
  const reviewable = item.status === 'pending_human_review' || item.status === 'pending_writeback'
  const statusHint = !editable ? actionHint(item, t) : ''

  const [openMenuSlot, setOpenMenuSlot] = useState<number | null>(null)
  const [librarySlot, setLibrarySlot] = useState<number | null>(null)
  const [dragOverSlot, setDragOverSlot] = useState<number | null>(null)
  const [slotBusy, setSlotBusy] = useState<Record<number, SlotBusyAction>>({})
  const [slotProgress, setSlotProgress] = useState<Record<number, number>>({})
  const [slotErrors, setSlotErrors] = useState<Record<number, string>>({})
  const [dropNotice, setDropNotice] = useState<string | null>(null)
  const [precheckQueue, setPrecheckQueue] = useState<PendingPrecheckItem[]>([])

  const inFlightSlotsRef = useRef<Set<number>>(new Set())
  const pendingFileSlotRef = useRef<number | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const containerRef = useRef<HTMLDivElement | null>(null)

  const toggleMenu = useCallback((slotIndex: number) => {
    setOpenMenuSlot(prev => (prev === slotIndex ? null : slotIndex))
  }, [])

  useEffect(() => {
    if (openMenuSlot === null) return
    const openSlot = openMenuSlot
    const menuEl = containerRef.current?.querySelector<HTMLElement>(
      `[data-testid="slot-menu-${openSlot}"]`,
    )
    menuEl?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')?.focus()

    const handleOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpenMenuSlot(null)
      }
    }
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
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

  const activePrecheck = precheckQueue[0] ?? null
  const borrowableSourceSlots = slots.filter(s => s.sourceUrl).map(s => s.slotIndex)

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
        setSlotProgress(prev => {
          if (!(slotIndex in prev)) return prev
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
        setSlotProgress(prev => ({ ...prev, [slotIndex]: 5 }))
        await onUploadSlot(
          item,
          slotIndex,
          file,
          pct => {
            setSlotProgress(prev => ({ ...prev, [slotIndex]: pct }))
          },
          { targetAspect: '3:4' },
        )
      })
    },
    [editable, item, onUploadSlot, runSlotAction],
  )

  const handleSelectedFileForSlot = useCallback(
    async (slotIndex: number, file: File) => {
      if (busy || inFlightSlotsRef.current.has(slotIndex)) return
      const check = await precheckFile(file, '3:4')
      if (!check.ok) {
        setPrecheckQueue(prev => [...prev, { slotIndex, file, result: check }])
        return
      }
      await performUpload(slotIndex, file)
    },
    [busy, performUpload, precheckFile],
  )

  const openFilePickerForSlot = (slotIndex: number) => {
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

  const handleDropOnSlot = async (e: React.DragEvent, startSlotIndex: number) => {
    e.preventDefault()
    e.stopPropagation()
    setDragOverSlot(null)
    if (busy || !onUploadSlot) return
    if (!editable) {
      setDropNotice(statusHint)
      return
    }
    const dropped = Array.from(e.dataTransfer?.files || [])
    if (dropped.length === 0) return

    if (dropped.length === 1) {
      setDropNotice(null)
      await handleSelectedFileForSlot(startSlotIndex, dropped[0])
      return
    }

    const emptyAfter = slots
      .filter(
        s => s.slotIndex > startSlotIndex && (s.state === 'empty' || s.state === 'no_source'),
      )
      .map(s => s.slotIndex)
    const targetSlots = [startSlotIndex, ...emptyAfter].slice(0, dropped.length)
    const skippedCount = dropped.length - targetSlots.length
    const slotLabels = targetSlots.map(n => `#${n}`).join('、')
    setDropNotice(
      skippedCount > 0
        ? t('mainImageWorkbench.slotUpload.multiDropOverflow', {
            slots: slotLabels,
            skipped: skippedCount,
            defaultValue: `已按顺序填第 ${slotLabels} 格（另有 ${skippedCount} 张超出可用空位未上传）`,
          })
        : t('mainImageWorkbench.slotUpload.multiDropSummary', {
            slots: slotLabels,
            defaultValue: `已按顺序填第 ${slotLabels} 格`,
          }),
    )

    for (let i = 0; i < targetSlots.length; i++) {
      await handleSelectedFileForSlot(targetSlots[i], dropped[i])
    }
  }

  const effectiveGenerateHandler = onGenerateSlot ?? onRetrySlot
  const unverifiedTotal = slots.filter(s => s.state === 'unverified').length
  const rejectedSlotReasons = slots
    .filter(s => s.state === 'candidate' && s.isRejected)
    .map(s => {
      const reason = s.humanNote || localizeReviewReason(s.aiReasons.join('；') || extractCandidateRejectReason(s.candidate), t)
      return reason ? { slotIndex: s.slotIndex, reason } : null
    })
    .filter((entry): entry is { slotIndex: number; reason: string } => entry !== null)

  return (
    <div ref={containerRef} className="flex flex-col gap-1">
      {interactive && (
        <input
          ref={fileInputRef}
          type="file"
          accept="image/jpeg,image/png"
          data-testid={`slot-file-input-${item.id}`}
          onChange={handleFileInputChange}
          className="hidden"
        />
      )}

      {/* Five 44px slots need ~236px, more than this track holds at panel
          widths, so the strip wraps onto further rows and the row grows
          taller. It never clips (a clipped slot would be unreachable) and
          never overflows the track (that painted over the 状态 column).
          No ancestor may clip: the 改图 menu is absolute top-full. */}
      <div
        data-testid={`slot-strip-3-4-${item.id}`}
        className="flex flex-wrap items-start gap-1"
      >
        {slots.map(slot => {
          const busyAction = slotBusy[slot.slotIndex]
          const isSlotBusy = Boolean(busyAction)
          const progressPct = slotProgress[slot.slotIndex]
          const slotError = slotErrors[slot.slotIndex]
          const isDragTarget = dragOverSlot === slot.slotIndex
          const isMenuOpen = openMenuSlot === slot.slotIndex
          const hasImage = Boolean(slot.displayUrl)
          const isUploadCandidate =
            slot.state === 'candidate' && slot.candidate?.generation_method === 'upload'
          const candidate = slot.state === 'candidate' ? slot.candidate : null
          const canWithdraw = Boolean(editable && slot.candidate && onWithdrawSlot && item.status !== 'done')
          const canApprove = Boolean(reviewable && candidate && onApproveSlot && !slot.isApproved && canApproveCandidate(candidate))
          const canOverride = Boolean(editable && candidate && onOverrideSlot && item.status !== 'done' && !slot.isApproved && canOverrideCandidate(candidate))
          const canReject = Boolean(item.status === 'pending_human_review' && candidate && onRejectSlot && slot.aiVerdict !== 'reject')
          const canGenerate = Boolean(effectiveGenerateHandler && canRegenerateSlot(item))
          const editHint = statusHint || (candidate && needsAiReview(candidate)
            ? t('mainImageWorkbench.guidance.aiMissing', { slots: `#${slot.slotIndex}` })
            : !canGenerate && effectiveGenerateHandler ? t('mainImageWorkbench.guidance.editAfterState')
              : hasImage && candidate && !slot.sourceUrl && !slot.referenceSlotIndex ? t('mainImageWorkbench.guidance.redoNoReference') : '')
          const resolutionLabel = slot.width && slot.height ? `${slot.width}×${slot.height}` : null

          const busyLabel =
            busyAction === 'uploading' && typeof progressPct === 'number'
              ? t('mainImageWorkbench.slotUpload.uploading', {
                  percent: progressPct,
                  defaultValue: `上传中 ${progressPct}%`,
                })
              : busyAction === 'generating'
                ? t('mainImageWorkbench.slotUpload.generatingBusy', 'AI构思/生图…')
                : t('mainImageWorkbench.slotUpload.processing', '处理中…')

          const slotBox = (
            <Slot34Card
              item={item}
              slot={slot}
              isUploadCandidate={isUploadCandidate}
              interactive={interactive}
              onOpenLightbox={onOpenLightbox}
              handlers={
                interactive
                  ? {
                      busy,
                      isSlotBusy,
                      isDragTarget,
                      isMenuOpen,
                      progressPct,
                      busyLabel,
                      ariaLabel: slotAriaLabel(slot, t),
                      onTrigger: () => {
                        if (busy || isSlotBusy) return
                        toggleMenu(slot.slotIndex)
                      },
                      onDragEnter: e => {
                        e.preventDefault()
                        e.stopPropagation()
                        if (!busy) setDragOverSlot(slot.slotIndex)
                      },
                      onDragOver: e => {
                        e.preventDefault()
                        e.stopPropagation()
                        if (!busy && dragOverSlot !== slot.slotIndex) setDragOverSlot(slot.slotIndex)
                      },
                      onDragLeave: e => {
                        e.preventDefault()
                        e.stopPropagation()
                        if (dragOverSlot === slot.slotIndex) setDragOverSlot(null)
                      },
                      onDrop: e => void handleDropOnSlot(e, slot.slotIndex),
                    }
                  : undefined
              }
            />
          )

          return (
            <div key={slot.slotIndex} className="w-[44px] flex flex-col items-center gap-1 shrink-0 relative">
              {interactive && slotError && (
                <div
                  role="alert"
                  data-testid={`slot-34-${slot.slotIndex}-error`}
                  className="w-36 sm:w-44 z-20 mb-0.5 p-1.5 rounded bg-rose-50 border border-rose-300 text-rose-700 text-[10px] leading-snug shadow-sm flex items-start justify-between gap-1"
                >
                  <span className="break-words">{slotError}</span>
                  <button
                    type="button"
                    aria-label={t('mainImageWorkbench.slotUpload.dismissError', '关闭错误提示')}
                    onClick={() =>
                      setSlotErrors(prev => {
                        const next = { ...prev }
                        delete next[slot.slotIndex]
                        return next
                      })
                    }
                    className="text-rose-500 hover:text-rose-800 shrink-0 leading-none font-bold"
                  >
                    ×
                  </button>
                </div>
              )}

              <HintTooltip text={slotTooltipText(slot, unverifiedTotal, t)}>
                {slotBox}
              </HintTooltip>

              {interactive && hasImage && (
                <span
                  data-testid={resolutionLabel ? `slot-34-${slot.slotIndex}-resolution` : undefined}
                  className="w-full min-h-[12px] text-[8px] text-gray-500 font-mono leading-tight text-center truncate"
                  title={resolutionLabel ?? undefined}
                >
                  {resolutionLabel || '—'}
                </span>
              )}

              {interactive && hasImage && (
                <button
                  type="button"
                  data-testid={`slot-34-${slot.slotIndex}-edit`}
                  data-menu-trigger={slot.slotIndex}
                  aria-label={t('mainImageWorkbench.slotUpload.editSlotAria', {
                    index: slot.slotIndex,
                    state: slotStateText(slot, t),
                    defaultValue: `编辑第 ${slot.slotIndex} 格（${slotStateText(slot, t)}）：换图、撤掉、确认或重做`,
                  })}
                  aria-haspopup="menu"
                  aria-expanded={isMenuOpen}
                  aria-busy={busy || isSlotBusy}
                  disabled={busy || isSlotBusy}
                  onClick={() => toggleMenu(slot.slotIndex)}
                  className="w-full px-1 py-px text-[9px] leading-tight font-medium text-gray-600 bg-white border border-gray-300 rounded hover:bg-gray-50 hover:text-indigo-700 focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:opacity-50 disabled:cursor-wait whitespace-nowrap"
                >
                  {t('mainImageWorkbench.slotUpload.editSlot', '改图')} ▾
                </button>
              )}

              {slot.state === 'candidate' && slot.isRejected && onRetrySlot && (
                <button
                  type="button"
                  data-testid={`retry-slot-btn-${slot.slotIndex}`}
                  onClick={() =>
                    interactive
                      ? void runSlotAction(slot.slotIndex, 'generating', async () => {
                          await onRetrySlot(item, slot.slotIndex)
                        })
                      : onRetrySlot(item, slot.slotIndex)
                  }
                  disabled={busy || isSlotBusy || !canGenerate || !(slot.sourceUrl || slot.referenceSlotIndex)}
                  title={editHint || undefined}
                  className="w-full px-1 py-0.5 text-[9px] font-medium text-rose-700 bg-rose-50 border border-rose-200 rounded hover:bg-rose-100 disabled:opacity-50 whitespace-nowrap leading-tight"
                >
                  {t('mainImageWorkbench.actions.regenerateSlot', '重做这一格')}
                </button>
              )}

              {interactive && isMenuOpen && (
                <SlotActionMenu
                  slot={slot}
                  hasImage={hasImage}
                  isDone={item.status === 'done'}
                  busy={busy}
                  isSlotBusy={isSlotBusy}
                  canUpload={editable && Boolean(onUploadSlot)}
                  canGenerate={canGenerate}
                  editHint={editHint}
                  canWithdraw={canWithdraw}
                  canApprove={canApprove}
                  canOverrideAiReject={canOverride}
                  canReject={canReject}
                  borrowSourceOptions={borrowableSourceSlots}
                  onUploadLocal={() => openFilePickerForSlot(slot.slotIndex)}
                  onChooseLibrary={onUseLibraryImage && (() => {
                    containerRef.current?.querySelector<HTMLElement>(`[data-menu-trigger="${slot.slotIndex}"]`)?.focus()
                    setOpenMenuSlot(null)
                    setLibrarySlot(slot.slotIndex)
                  })}
                  onGenerateFromSource={() => {
                    setOpenMenuSlot(null)
                    if (!effectiveGenerateHandler) return
                    void runSlotAction(slot.slotIndex, 'generating', async () => {
                      await effectiveGenerateHandler(item, slot.slotIndex)
                    })
                  }}
                  onGenerateFromBorrowed={borrowed => {
                    setOpenMenuSlot(null)
                    if (!effectiveGenerateHandler) return
                    void runSlotAction(slot.slotIndex, 'generating', async () => {
                      await effectiveGenerateHandler(item, slot.slotIndex, {
                        borrowSourceSlot: borrowed,
                      })
                    })
                  }}
                  onGenerateFromReferences={refs => {
                    setOpenMenuSlot(null)
                    if (!effectiveGenerateHandler) return
                    void runSlotAction(slot.slotIndex, 'generating', async () => {
                      await effectiveGenerateHandler(item, slot.slotIndex, {
                        referenceSlots: refs,
                        targetAspect: '3:4',
                      })
                    })
                  }}
                  onViewLarge={() => {
                    setOpenMenuSlot(null)
                    onOpenLightbox(item, slot.slotIndex)
                  }}
                  onReplaceImage={() => openFilePickerForSlot(slot.slotIndex)}
                  onWithdraw={() => {
                    setOpenMenuSlot(null)
                    if (!onWithdrawSlot) return
                    void runSlotAction(slot.slotIndex, 'withdrawing', async () => {
                      await onWithdrawSlot(item, slot.slotIndex)
                    })
                  }}
                  onApprove={() => {
                    setOpenMenuSlot(null)
                    const cid = slot.candidate?.candidate_id
                    if (!cid || !onApproveSlot) return
                    void runSlotAction(slot.slotIndex, 'approving', async () => {
                      await onApproveSlot(item, cid, slot.slotIndex)
                    })
                  }}
                  onOverrideAiReject={() => {
                    setOpenMenuSlot(null)
                    const cid = slot.candidate?.candidate_id
                    if (!cid || !onOverrideSlot) return
                    void runSlotAction(slot.slotIndex, 'approving', async () => {
                      await onOverrideSlot(item, cid, slot.slotIndex)
                    })
                  }}
                  onReject={note => {
                    setOpenMenuSlot(null)
                    const cid = slot.candidate?.candidate_id
                    if (!cid || !onRejectSlot) return
                    void runSlotAction(slot.slotIndex, 'rejecting', async () => {
                      await onRejectSlot(item, cid, slot.slotIndex, note)
                    })
                  }}
                  onRedoSlot={() => {
                    setOpenMenuSlot(null)
                    if (!effectiveGenerateHandler) return
                    void runSlotAction(slot.slotIndex, 'generating', async () => {
                      await effectiveGenerateHandler(item, slot.slotIndex)
                    })
                  }}
                  onRedoWithFeedback={feedback => {
                    setOpenMenuSlot(null)
                    if (!effectiveGenerateHandler) return
                    void runSlotAction(slot.slotIndex, 'generating', async () => {
                      await effectiveGenerateHandler(item, slot.slotIndex, { feedback })
                    })
                  }}
                />
              )}
            </div>
          )
        })}
      </div>

      {rejectedSlotReasons.length > 0 && (
        <div
          data-testid={`slot-reject-reasons-${item.id}`}
          className="w-full rounded bg-rose-50 border border-rose-200 px-2 py-1 text-[11px] text-rose-700 leading-snug space-y-0.5 break-words"
        >
          {rejectedSlotReasons.map(entry => (
            <div key={entry.slotIndex} className="break-words">
              <span className="font-semibold">#{entry.slotIndex}：</span>
              <span>{entry.reason}</span>
            </div>
          ))}
        </div>
      )}

      {interactive && dropNotice && (
        <div
          role="status"
          data-testid="slot-drop-summary"
          className="px-2 py-1 rounded bg-indigo-50 border border-indigo-200 text-indigo-800 text-[10px] leading-snug flex items-center justify-between gap-2"
        >
          <span>{dropNotice}</span>
          <button
            type="button"
            onClick={() => setDropNotice(null)}
            className="text-indigo-500 hover:text-indigo-800 font-bold leading-none"
          >
            ×
          </button>
        </div>
      )}

      {librarySlot !== null && onUseLibraryImage && (
        <SlotLibraryPicker
          item={item}
          slotIndex={librarySlot}
          busy={busy || !editable || Boolean(slotBusy[librarySlot])}
          onClose={() => setLibrarySlot(null)}
          onUse={imageId => onUseLibraryImage(item, librarySlot, imageId)}
        />
      )}

      {activePrecheck && (
        <SlotUploadPrecheckModal
          slotIndex={activePrecheck.slotIndex}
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
