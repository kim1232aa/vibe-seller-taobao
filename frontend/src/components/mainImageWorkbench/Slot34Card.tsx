import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Main34Item } from '../../types'
import { hasCandidateRisk, type ResolvedSlot } from './statusConfig'
import { toInlinePreviewUrl } from './slotUploadHelpers'
import { renderSlotBadgeText, slotCardBorder, slotStateText } from './slotCardHelpers'

export interface SlotCardHandlers {
  busy: boolean
  isSlotBusy: boolean
  isDragTarget: boolean
  isMenuOpen: boolean
  progressPct: number | undefined
  busyLabel: string
  ariaLabel: string
  onTrigger: () => void
  onDragEnter: (e: React.DragEvent) => void
  onDragOver: (e: React.DragEvent) => void
  onDragLeave: (e: React.DragEvent) => void
  onDrop: (e: React.DragEvent) => void
}

interface SlotCardProps {
  item: Main34Item
  slot: ResolvedSlot
  isUploadCandidate: boolean
  interactive: boolean
  onOpenLightbox: (item: Main34Item, slotIndex: number) => void
  handlers?: SlotCardHandlers
}

/**
 * One 3:4 slot box: M36 visual skeleton + M39 drag/progress layer.
 *
 * A filled slot always opens the lightbox on click (M36 contract); the edit
 * menu (replace / withdraw / confirm …) lives behind its own button rendered
 * by SlotStrip. Only an empty slot is itself the menu trigger.
 */
export function Slot34Card({
  item,
  slot,
  isUploadCandidate,
  interactive,
  onOpenLightbox,
  handlers,
}: SlotCardProps) {
  const { t } = useTranslation()
  const badge = renderSlotBadgeText(slot, t)
  const slotWorking = Boolean(handlers?.isSlotBusy)
  const rowWorking = Boolean(handlers && (handlers.busy || handlers.isSlotBusy))
  const viewLargeAriaLabel = interactive
    ? t('mainImageWorkbench.slotUpload.viewLargeAria', {
        index: slot.slotIndex,
        state: slotStateText(slot, t),
        defaultValue: `查看第 ${slot.slotIndex} 格大图，当前状态：${slotStateText(slot, t)}`,
      })
    : undefined
  const methodTag =
    slot.state === 'candidate' && slot.candidate?.generation_method
      ? slot.candidate.generation_method === 'ai'
        ? t('mainImageWorkbench.humanReview.generationMethodAiBadge', 'AI')
        : isUploadCandidate
          ? t('mainImageWorkbench.slotUpload.uploadedBadge', '上传')
          : t('mainImageWorkbench.humanReview.generationMethodExtendBadge', '扩边')
      : null
  const hasRisk = Boolean(slot.state === 'candidate' && hasCandidateRisk(slot.candidate?.risk))
  const hasImage = Boolean(slot.displayUrl)
  const previewUrl = toInlinePreviewUrl(slot.displayUrl)
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null)
  const isBroken = Boolean(previewUrl && brokenUrl === previewUrl)
  const effectiveBadge = isBroken
    ? {
        text: t('mainImageWorkbench.table.slotBrokenBadge', '已失效'),
        tone: 'bg-rose-600/95 text-white',
      }
    : badge
  const dragHandlers = handlers
    ? {
        onDragEnter: handlers.onDragEnter,
        onDragOver: handlers.onDragOver,
        onDragLeave: handlers.onDragLeave,
        onDrop: handlers.onDrop,
      }
    : {}

  return (
    <div
      data-testid={`slot-34-${slot.slotIndex}`}
      data-slot-state={isBroken ? 'broken' : slot.state}
      data-drag-over={handlers?.isDragTarget ? 'true' : undefined}
      {...dragHandlers}
      className={`w-[44px] h-[59px] aspect-[3/4] rounded border relative overflow-hidden shrink-0 transition-all ${
        isBroken ? 'border-rose-300 bg-rose-50' : slotCardBorder(slot, Boolean(handlers?.isDragTarget))
      }`}
    >
      {hasImage ? (
        isBroken ? (
          <button
            type="button"
            data-testid={`slot-34-${slot.slotIndex}-broken`}
            aria-label={viewLargeAriaLabel}
            onClick={() => onOpenLightbox(item, slot.slotIndex)}
            className="w-full h-full flex flex-col items-center justify-center px-0.5 text-center text-rose-700 cursor-pointer focus:outline-none focus:ring-2 focus:ring-rose-500"
            title={t('mainImageWorkbench.table.slotBrokenHint', '千牛该格图片链接已失效（404），请点击改图或重新盘点')}
          >
            <span className="text-[9px] leading-tight font-medium">
              {t('mainImageWorkbench.table.slotBrokenText', '图已失效')}
            </span>
          </button>
        ) : (
        <button
          type="button"
          data-testid={`slot-34-${slot.slotIndex}-img`}
          aria-label={viewLargeAriaLabel}
          aria-busy={interactive ? slotWorking : undefined}
          disabled={interactive ? slotWorking : undefined}
          onClick={() => onOpenLightbox(item, slot.slotIndex)}
          className="w-full h-full block focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:cursor-wait cursor-zoom-in"
          title={t('mainImageWorkbench.lightbox.openZoom', '查看大图对比')}
        >
          <img
            src={previewUrl}
            onError={() => setBrokenUrl(previewUrl || null)}
            onLoad={e => {
              const img = e.currentTarget
              if (img.naturalWidth <= 1 && img.naturalHeight <= 1) {
                setBrokenUrl(previewUrl || null)
              }
            }}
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
        )
      ) : interactive ? (
        <button
          type="button"
          data-testid={`slot-34-${slot.slotIndex}-trigger`}
          data-menu-trigger={slot.slotIndex}
          aria-label={handlers?.ariaLabel}
          aria-haspopup="menu"
          aria-expanded={handlers?.isMenuOpen ?? false}
          aria-busy={rowWorking}
          disabled={rowWorking}
          onClick={() => handlers?.onTrigger()}
          className="w-full h-full block focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:cursor-wait cursor-pointer"
        >
          <div className="w-full h-full flex flex-col items-center justify-center px-0.5 text-center">
            <span aria-hidden="true" className="text-[11px] leading-none mb-0.5 text-indigo-500">
              +
            </span>
            <span className="text-[9px] leading-tight font-medium">
              {handlers?.isDragTarget
                ? t('mainImageWorkbench.slotUpload.dropHint', '松开上传')
                : slot.state === 'no_source'
                  ? t('mainImageWorkbench.table.slotNoSource', '无原图')
                  : t('mainImageWorkbench.table.slotEmpty', '上传图片')}
            </span>
          </div>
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
              : isUploadCandidate
                ? 'bg-sky-600/95 text-white'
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
      {effectiveBadge && (
        <span
          className={`pointer-events-none absolute bottom-0 inset-x-0 px-0.5 py-0.5 text-[9px] leading-none text-center font-medium truncate ${effectiveBadge.tone}`}
        >
          {effectiveBadge.text}
        </span>
      )}
      {interactive && handlers?.isSlotBusy && (
        <div
          data-testid={`slot-34-${slot.slotIndex}-loading`}
          className="absolute inset-0 bg-black/60 text-white flex flex-col items-center justify-center gap-1 px-1"
        >
          <span
            aria-hidden="true"
            className="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin"
          />
          <span
            data-testid={`slot-34-${slot.slotIndex}-progress`}
            className="text-[8px] leading-tight text-center font-medium"
          >
            {handlers.busyLabel}
          </span>
        </div>
      )}
    </div>
  )
}
