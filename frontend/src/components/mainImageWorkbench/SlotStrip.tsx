import type React from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { CandidateOut, Main34Item } from '../../types'
import { HintTooltip } from './HintTooltip'
import { Slot34Card } from './Slot34Card'
import { slotAriaLabel, slotStateText, slotTooltipText } from './slotCardHelpers'
import { SlotActionMenu } from './SlotActionMenu'
import { SlotUploadPrecheckModal } from './SlotUploadPrecheckModal'
import {
  precheckImageFile,
  type LocalPrecheckResult,
} from './slotUploadHelpers'
import { resolveItemSlots, type ResolvedSlot } from './statusConfig'

export interface SlotStripProps {
  variant: '1-1' | '3-4'
  item: Main34Item
  slots: ResolvedSlot[]
  busy?: boolean
  onOpenLightbox: (item: Main34Item, slotIndex: number) => void
  onRetrySlot?: (item: Main34Item, slotIndex: number) => void
  // M39 upload interaction layer (all optional; M36 layout works without them).
  onGenerateSlot?: (item: Main34Item, slotIndex: number) => Promise<void> | void
  onUploadSlot?: (
    item: Main34Item,
    slotIndex: number,
    file: File,
    onProgress: (percent: number) => void,
  ) => Promise<CandidateOut | void>
  onWithdrawSlot?: (item: Main34Item, slotIndex: number) => Promise<void> | void
  onApproveSlot?: (
    item: Main34Item,
    candidateId: string,
    slotIndex: number,
  ) => Promise<void> | void
  onRejectSlot?: (
    item: Main34Item,
    candidateId: string,
    slotIndex: number,
  ) => Promise<void> | void
  precheckFile?: (file: File) => Promise<LocalPrecheckResult>
}

interface PendingPrecheckItem {
  slotIndex: number
  file: File
  result: LocalPrecheckResult
}

type SlotBusyAction = 'uploading' | 'approving' | 'rejecting' | 'withdrawing' | 'generating'

export function SlotStrip({
  variant,
  item,
  slots: providedSlots,
  busy = false,
  onOpenLightbox,
  onRetrySlot,
  onGenerateSlot,
  onUploadSlot,
  onWithdrawSlot,
  onApproveSlot,
  onRejectSlot,
  precheckFile = precheckImageFile,
}: SlotStripProps) {
  const { t } = useTranslation()
  const slots = useMemo(
    () => (providedSlots && providedSlots.length > 0 ? providedSlots : resolveItemSlots(item)),
    [providedSlots, item],
  )
  const interactive = Boolean(onUploadSlot)

  const [openMenuSlot, setOpenMenuSlot] = useState<number | null>(null)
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
      if (!onUploadSlot) return
      await runSlotAction(slotIndex, 'uploading', async () => {
        setSlotProgress(prev => ({ ...prev, [slotIndex]: 5 }))
        await onUploadSlot(item, slotIndex, file, pct => {
          setSlotProgress(prev => ({ ...prev, [slotIndex]: pct }))
        })
      })
    },
    [item, onUploadSlot, runSlotAction],
  )

  const handleSelectedFileForSlot = useCallback(
    async (slotIndex: number, file: File) => {
      if (busy || inFlightSlotsRef.current.has(slotIndex)) return
      const check = await precheckFile(file)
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
  const effectiveGenerateHandler = onGenerateSlot ?? onRetrySlot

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

      <div
        data-testid={`slot-strip-3-4-${item.id}`}
        className="flex items-start gap-1.5 flex-nowrap"
      >
        {slots.map(slot => {
          const rejectReason = slot.humanNote || slot.aiReasons.join('；')
          const busyAction = slotBusy[slot.slotIndex]
          const isSlotBusy = Boolean(busyAction)
          const progressPct = slotProgress[slot.slotIndex]
          const slotError = slotErrors[slot.slotIndex]
          const isDragTarget = dragOverSlot === slot.slotIndex
          const isMenuOpen = openMenuSlot === slot.slotIndex
          const hasImage = Boolean(slot.displayUrl)
          const isUploadCandidate =
            slot.state === 'candidate' && slot.candidate?.generation_method === 'upload'
          const canWithdraw = Boolean(slot.candidate && onWithdrawSlot && item.status !== 'done')
          const canApprove = Boolean(
            slot.state === 'candidate' &&
              slot.candidate &&
              onApproveSlot &&
              item.status !== 'done' &&
              !slot.isApproved,
          )
          const canReject = Boolean(
            slot.state === 'candidate' &&
              slot.candidate &&
              onRejectSlot &&
              item.status !== 'done',
          )
          const resolutionLabel = slot.width && slot.height ? `${slot.width}×${slot.height}` : null

          const busyLabel =
            busyAction === 'uploading' && typeof progressPct === 'number'
              ? t('mainImageWorkbench.slotUpload.uploading', {
                  percent: progressPct,
                  defaultValue: `上传中 ${progressPct}%`,
                })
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
            <div key={slot.slotIndex} className="w-[54px] flex flex-col items-center gap-1 shrink-0 relative">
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

              {interactive && resolutionLabel && hasImage && (
                <span
                  data-testid={`slot-34-${slot.slotIndex}-resolution`}
                  className="w-full text-[8px] text-gray-500 font-mono leading-tight text-center truncate"
                  title={resolutionLabel}
                >
                  {resolutionLabel}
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
                      onClick={() =>
                        interactive
                          ? void runSlotAction(slot.slotIndex, 'generating', async () => {
                              await onRetrySlot(item, slot.slotIndex)
                            })
                          : onRetrySlot(item, slot.slotIndex)
                      }
                      disabled={busy || isSlotBusy}
                      className="w-full px-1 py-0.5 text-[9px] font-medium text-rose-700 bg-rose-50 border border-rose-200 rounded hover:bg-rose-100 disabled:opacity-50 whitespace-nowrap leading-tight"
                    >
                      {t('mainImageWorkbench.actions.regenerateSlot', '重做这一格')}
                    </button>
                  )}
                </>
              )}

              {interactive && isMenuOpen && (
                <SlotActionMenu
                  slot={slot}
                  hasImage={hasImage}
                  isDone={item.status === 'done'}
                  busy={busy}
                  isSlotBusy={isSlotBusy}
                  canUpload={Boolean(onUploadSlot)}
                  canGenerate={Boolean(effectiveGenerateHandler)}
                  canWithdraw={canWithdraw}
                  canApprove={canApprove}
                  canReject={canReject}
                  onUploadLocal={() => openFilePickerForSlot(slot.slotIndex)}
                  onGenerateFromSource={() => {
                    setOpenMenuSlot(null)
                    if (!effectiveGenerateHandler) return
                    void runSlotAction(slot.slotIndex, 'generating', async () => {
                      await effectiveGenerateHandler(item, slot.slotIndex)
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
                  onReject={() => {
                    setOpenMenuSlot(null)
                    const cid = slot.candidate?.candidate_id
                    if (!cid || !onRejectSlot) return
                    void runSlotAction(slot.slotIndex, 'rejecting', async () => {
                      await onRejectSlot(item, cid, slot.slotIndex)
                    })
                  }}
                  onRedoSlot={() => {
                    setOpenMenuSlot(null)
                    if (!effectiveGenerateHandler) return
                    void runSlotAction(slot.slotIndex, 'generating', async () => {
                      await effectiveGenerateHandler(item, slot.slotIndex)
                    })
                  }}
                />
              )}
            </div>
          )
        })}
      </div>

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
