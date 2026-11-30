import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Main34Item } from '../../types'
import {
  MAX_MAIN_SLOTS,
  formatBytes,
  formatCandidateFilename,
  resolveItemSlots,
} from './statusConfig'

export interface ImageLightboxModalProps {
  item: Main34Item
  initialSlotIndex: number
  onClose: () => void
  onOpenReview?: (item: Main34Item, slotIndex: number) => void
}

export function ImageLightboxModal({
  item,
  initialSlotIndex,
  onClose,
  onOpenReview,
}: ImageLightboxModalProps) {
  const { t } = useTranslation()
  const slots = resolveItemSlots(item)
  const [slotIndex, setSlotIndex] = useState(
    Math.min(MAX_MAIN_SLOTS, Math.max(1, initialSlotIndex || 1)),
  )
  const [zoom, setZoom] = useState(1)
  const [naturalDims, setNaturalDims] = useState<Record<string, { w: number; h: number }>>({})

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose()
      } else if (e.key === 'ArrowLeft') {
        setSlotIndex(prev => (prev > 1 ? prev - 1 : MAX_MAIN_SLOTS))
      } else if (e.key === 'ArrowRight') {
        setSlotIndex(prev => (prev < MAX_MAIN_SLOTS ? prev + 1 : 1))
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  const active = slots[slotIndex - 1] ?? slots[0]
  const borrowedLabel = active.referenceSlotIndex && active.referenceSlotIndex !== slotIndex
    ? t('mainImageWorkbench.table.borrowedReference', { index: active.referenceSlotIndex })
    : !active.sourceUrl && active.referenceUrl
      ? t('mainImageWorkbench.table.recordedReference') : null
  const origKey = `orig-${slotIndex}-${active.referenceUrl || ''}`
  const candKey = `cand-${slotIndex}-${active.displayUrl || ''}`

  const origDim = naturalDims[origKey]
  const origWidth = origDim?.w ?? active.sourceWidth
  const origHeight = origDim?.h ?? active.sourceHeight
  const origResolution =
    origWidth && origHeight
      ? `${origWidth}×${origHeight}`
      : t('mainImageWorkbench.lightbox.unknownValue', '--')

  const candDim = naturalDims[candKey]
  const candWidth = candDim?.w ?? active.width
  const candHeight = candDim?.h ?? active.height
  const candResolution =
    candWidth && candHeight
      ? `${candWidth}×${candHeight}`
      : t('mainImageWorkbench.lightbox.unknownValue', '--')

  const origSizeText =
    formatBytes(active.sourceSizeBytes) ?? t('mainImageWorkbench.lightbox.unknownValue', '--')
  const candSizeText =
    formatBytes(active.sizeBytes) ?? t('mainImageWorkbench.lightbox.unknownValue', '--')

  const recordNatural = (key: string, img: HTMLImageElement) => {
    if (img.naturalWidth > 0 && img.naturalHeight > 0) {
      setNaturalDims(prev => {
        const cur = prev[key]
        if (cur && cur.w === img.naturalWidth && cur.h === img.naturalHeight) return prev
        return { ...prev, [key]: { w: img.naturalWidth, h: img.naturalHeight } }
      })
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      data-testid="image-lightbox-modal"
      onClick={onClose}
      className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
    >
      <div
        onClick={e => e.stopPropagation()}
        className="bg-white rounded-xl shadow-2xl max-w-5xl w-full max-h-[92vh] flex flex-col overflow-hidden"
      >
        {/* Header */}
        <div className="px-4 py-3 border-b border-gray-200 bg-gray-50 flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0">
            <h3 className="text-sm font-semibold text-gray-900">
              {t('mainImageWorkbench.lightbox.title', {
                index: slotIndex,
                defaultValue: `大图对比预览 · 第 #${slotIndex} 格`,
              })}
            </h3>
            <p className="text-xs text-gray-500 truncate">{item.title} / ID: {item.item_id}</p>
          </div>

          <div className="flex items-center gap-1.5 flex-wrap">
            <button
              type="button"
              onClick={() => setSlotIndex(prev => (prev > 1 ? prev - 1 : MAX_MAIN_SLOTS))}
              className="px-2 py-1 text-xs rounded border border-gray-300 bg-white hover:bg-gray-100 text-gray-700"
            >
              {t('mainImageWorkbench.lightbox.prevSlot', '上一格')}
            </button>
            <button
              type="button"
              onClick={() => setSlotIndex(prev => (prev < MAX_MAIN_SLOTS ? prev + 1 : 1))}
              className="px-2 py-1 text-xs rounded border border-gray-300 bg-white hover:bg-gray-100 text-gray-700"
            >
              {t('mainImageWorkbench.lightbox.nextSlot', '下一格')}
            </button>

            <span className="h-4 w-px bg-gray-300 mx-1" />

            <button
              type="button"
              onClick={() => setZoom(z => Math.max(0.5, Number((z - 0.5).toFixed(2))))}
              className="px-2 py-1 text-xs rounded border border-gray-300 bg-white hover:bg-gray-100 text-gray-700"
            >
              {t('mainImageWorkbench.lightbox.zoomOut', '缩小')}
            </button>
            <span
              data-testid="lightbox-zoom-level"
              className="text-xs font-mono text-gray-700 min-w-[44px] text-center"
            >
              {Math.round(zoom * 100)}%
            </span>
            <button
              type="button"
              onClick={() => setZoom(z => Math.min(3, Number((z + 0.5).toFixed(2))))}
              className="px-2 py-1 text-xs rounded border border-gray-300 bg-white hover:bg-gray-100 text-gray-700"
            >
              {t('mainImageWorkbench.lightbox.zoomIn', '放大')}
            </button>
            <button
              type="button"
              onClick={() => setZoom(1)}
              className="px-2 py-1 text-xs rounded border border-gray-300 bg-white hover:bg-gray-100 text-gray-700"
            >
              {t('mainImageWorkbench.lightbox.zoomReset', '重置缩放')}
            </button>

            {onOpenReview && (
              <button
                type="button"
                onClick={() => {
                  onClose()
                  onOpenReview(item, slotIndex)
                }}
                className="px-2.5 py-1 text-xs font-medium rounded bg-purple-600 text-white hover:bg-purple-700"
              >
                {t('mainImageWorkbench.actions.review', '去看图')}
              </button>
            )}

            <button
              type="button"
              onClick={onClose}
              aria-label={t('common.close', '关闭')}
              className="px-2 py-1 text-xs rounded border border-gray-300 bg-white hover:bg-gray-100 text-gray-700"
            >
              {t('common.close', '关闭')}
            </button>
          </div>
        </div>

        {/* Slot mini selector */}
        <div className="px-4 py-2 border-b border-gray-100 bg-white flex items-center gap-2 overflow-x-auto">
          {slots.map(s => (
            <button
              key={s.slotIndex}
              type="button"
              onClick={() => setSlotIndex(s.slotIndex)}
              className={`px-2.5 py-1 rounded text-xs font-medium border transition-colors whitespace-nowrap ${
                s.slotIndex === slotIndex
                  ? 'border-indigo-600 bg-indigo-50 text-indigo-700'
                  : 'border-gray-200 bg-gray-50 text-gray-600 hover:bg-gray-100'
              }`}
            >
              #{s.slotIndex}
            </button>
          ))}
        </div>

        {/* Side-by-side large preview */}
        <div className="p-4 overflow-y-auto grid grid-cols-1 md:grid-cols-2 gap-4 flex-1 bg-gray-100">
          {/* Left: 1:1 original */}
          <div className="bg-white rounded-lg border border-gray-200 p-3 flex flex-col gap-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-gray-800">
                {borrowedLabel || t('mainImageWorkbench.lightbox.originalLabel', {
                  index: slotIndex,
                  defaultValue: `第 #${slotIndex} 张 1:1 原图`,
                })}
              </span>
              <div className="flex items-center gap-2 text-[11px] text-gray-500">
                <span>
                  {t('mainImageWorkbench.lightbox.resolution', {
                    value: origResolution,
                    defaultValue: `分辨率：${origResolution}`,
                  })}
                </span>
                <span>
                  {t('mainImageWorkbench.lightbox.fileSize', {
                    value: origSizeText,
                    defaultValue: `文件大小：${origSizeText}`,
                  })}
                </span>
              </div>
            </div>
            <div className="flex-1 min-h-[280px] max-h-[55vh] overflow-auto bg-gray-50 rounded border border-gray-100 flex items-center justify-center p-2">
              {active.referenceUrl ? (
                <img
                  data-testid="lightbox-original-img"
                  src={active.referenceUrl}
                  alt={borrowedLabel || t('mainImageWorkbench.table.originalImageAlt', {
                    index: slotIndex,
                    defaultValue: `原图 ${slotIndex}`,
                  })}
                  onLoad={e => recordNatural(origKey, e.currentTarget)}
                  style={{ transform: `scale(${zoom})`, transformOrigin: 'center center' }}
                  className="max-w-full max-h-[50vh] object-contain transition-transform duration-150"
                />
              ) : (
                <span className="text-xs text-gray-400">
                  {t('mainImageWorkbench.humanReview.slotMissingOriginalNotice', {
                    index: slotIndex,
                    defaultValue: `第 #${slotIndex} 格暂无对应 1:1 原图`,
                  })}
                </span>
              )}
            </div>
          </div>

          {/* Right: 3:4 candidate or Qianniu */}
          <div className="bg-white rounded-lg border border-gray-200 p-3 flex flex-col gap-2">
            <div className="flex items-center justify-between text-xs gap-2">
              <span className="font-semibold text-gray-800">
                {active.state === 'filled_on_qianniu' || active.state === 'unverified'
                  ? t('mainImageWorkbench.lightbox.qianniuLabel', {
                      index: slotIndex,
                      defaultValue: `第 #${slotIndex} 格千牛已有 3:4 图`,
                    })
                  : t('mainImageWorkbench.lightbox.candidateLabel', {
                      index: slotIndex,
                      defaultValue: `第 #${slotIndex} 张 3:4 候选图`,
                    })}
              </span>
              <div className="flex items-center gap-2 text-[11px] text-gray-500">
                <span className="font-mono text-indigo-700 font-medium">
                  {t('mainImageWorkbench.lightbox.resolution', {
                    value: candResolution,
                    defaultValue: `分辨率：${candResolution}`,
                  })}
                </span>
                <span>
                  {t('mainImageWorkbench.lightbox.fileSize', {
                    value: candSizeText,
                    defaultValue: `文件大小：${candSizeText}`,
                  })}
                </span>
              </div>
            </div>
            <div className="flex-1 min-h-[280px] max-h-[55vh] overflow-auto bg-gray-50 rounded border border-gray-100 flex items-center justify-center p-2">
              {active.displayUrl ? (
                <img
                  data-testid="lightbox-candidate-img"
                  src={active.displayUrl}
                  alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                  onLoad={e => recordNatural(candKey, e.currentTarget)}
                  style={{ transform: `scale(${zoom})`, transformOrigin: 'center center' }}
                  className="max-w-full max-h-[50vh] object-contain transition-transform duration-150"
                />
              ) : (
                <span className="text-xs text-gray-400">
                  {active.state === 'no_source'
                    ? t('mainImageWorkbench.humanReview.slotNoSourceNotice', {
                        index: slotIndex,
                        defaultValue: `第 #${slotIndex} 格缺少 1:1 原图，无法生成`,
                      })
                    : t('mainImageWorkbench.humanReview.slotEmptyNotice', {
                        index: slotIndex,
                        defaultValue: `第 #${slotIndex} 格暂无候选图`,
                      })}
                </span>
              )}
            </div>
            {active.candidate && (
              <div className="text-[11px] text-gray-500 font-mono truncate">
                {formatCandidateFilename(item.item_id, slotIndex, 'jpg', active.candidate.generation_method)}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
