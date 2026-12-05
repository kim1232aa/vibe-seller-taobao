import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { detailStudioApi } from './detailStudioApi'
import type { DetailProject } from './types'

export interface DetailPreviewModalProps {
  project: DetailProject
  onClose: () => void
}

export function DetailPreviewModal({ project, onClose }: DetailPreviewModalProps) {
  const { t } = useTranslation()
  const titleId = useId()
  const dialogRef = useRef<HTMLDialogElement | null>(null)
  const [viewportMode, setViewportMode] = useState<'mobile' | 'desktop'>('mobile')

  useEffect(() => {
    const dlg = dialogRef.current
    if (!dlg) return
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal()
    } else {
      dlg.setAttribute('open', '')
    }
    const handleClose = () => {
      dlg.returnValue = ''
      onClose()
    }
    dlg.addEventListener('close', handleClose)
    return () => dlg.removeEventListener('close', handleClose)
  }, [onClose])

  const closeSafely = () => {
    const dlg = dialogRef.current
    if (dlg && typeof dlg.close === 'function' && dlg.open) {
      dlg.close()
    } else {
      onClose()
    }
  }

  const orderedSlots = [...project.slots].sort((a, b) => a.index - b.index)
  const generatedCount = orderedSlots.filter(s => Boolean(s.image_url)).length
  const approvedCount = orderedSlots.filter(
    s => s.human_review?.decision === 'approve',
  ).length

  return (
    <dialog
      ref={dialogRef}
      data-testid="detail-long-preview-dialog"
      aria-labelledby={titleId}
      className="m-auto rounded-xl shadow-2xl border border-gray-200 max-w-4xl w-[94vw] max-h-[92vh] p-0 bg-white text-xs overflow-hidden flex flex-col"
    >
      <div className="px-4 py-3 border-b border-gray-200 bg-gray-50 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div>
          <h2 id={titleId} className="text-sm font-semibold text-gray-900">
            {t('detailStudio.longPreviewTitle', '7 段式详情长图拼接预览')}
          </h2>
          <p className="text-[11px] text-gray-500 mt-0.5">
            {project.product_name || project.title} · 已生成 {generatedCount}/7 · 人工已确认 {approvedCount}/7 · 定宽 {project.target_width_px}px
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-lg border border-gray-200 bg-white p-0.5">
            <button
              type="button"
              onClick={() => setViewportMode('mobile')}
              className={`px-2 py-1 rounded text-[11px] ${
                viewportMode === 'mobile'
                  ? 'bg-indigo-600 text-white font-medium'
                  : 'text-gray-600 hover:text-gray-900'
              }`}
            >
              {t('detailStudio.mobilePreview', '手淘无线预览 (375px)')}
            </button>
            <button
              type="button"
              onClick={() => setViewportMode('desktop')}
              className={`px-2 py-1 rounded text-[11px] ${
                viewportMode === 'desktop'
                  ? 'bg-indigo-600 text-white font-medium'
                  : 'text-gray-600 hover:text-gray-900'
              }`}
            >
              {t('detailStudio.desktopPreview', '宽幅预览 (750px)')}
            </button>
          </div>
          <button
            type="button"
            onClick={closeSafely}
            aria-label={t('detailStudio.closeModal', '关闭弹窗')}
            className="text-gray-400 hover:text-gray-700 p-1 text-base leading-none"
          >
            ✕
          </button>
        </div>
      </div>

      <div className="p-4 overflow-y-auto flex-1 bg-slate-100">
        <div
          className={`mx-auto bg-white shadow-sm border border-gray-200 overflow-hidden ${
            viewportMode === 'mobile' ? 'max-w-[375px]' : 'max-w-[750px]'
          }`}
        >
          {project.composition?.prefix && <img src={project.composition.prefix.url} alt={project.composition.prefix.filename} className="block w-full h-auto" />}
          {project.composition?.long ? (
            <img src={project.composition.long.url} alt={project.composition.long.filename} className="block w-full h-auto" />
          ) : orderedSlots.map(slot => (
            <div key={slot.slot_id} className="relative border-b border-gray-100 last:border-b-0">
              {slot.image_url ? (
                <img
                  src={slot.image_url}
                  alt={slot.title}
                  className="w-full h-auto block"
                />
              ) : (
                <div className="py-10 px-4 text-center bg-gray-50 text-gray-400 text-xs">
                  {String(slot.index).padStart(2, '0')} · {slot.stage_name}（尚未生成）
                </div>
              )}
              <div className="px-2.5 py-1 bg-gray-900/75 text-white text-[10px] flex items-center justify-between">
                <span>
                  {String(slot.index).padStart(2, '0')} · {slot.stage_name}
                </span>
                <span>
                  {slot.human_review?.decision === 'approve'
                    ? '✓ 人工确认'
                    : slot.ai_review?.verdict === 'pass'
                      ? 'AI 通过'
                      : slot.ai_review?.verdict === 'reject'
                        ? 'AI 驳回'
                        : '待核对'}
                </span>
              </div>
            </div>
          ))}
          {project.composition?.suffix && <img src={project.composition.suffix.url} alt={project.composition.suffix.filename} className="block w-full h-auto" />}
        </div>
      </div>

      <div className="px-4 py-3 border-t border-gray-200 bg-gray-50 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <span className="text-[11px] text-gray-500">
          {t(
            'detailStudio.previewPublishNote',
            '本工作台不自动发布详情图；确认后请导出 ZIP，或由现有发布流水线人工确认后再提交千牛。',
          )}
        </span>
        <div className="flex items-center gap-2">
          {generatedCount > 0 && (
            <a
              href={detailStudioApi.exportZipUrl(project.id, false)}
              download
              className="px-3 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 text-white hover:bg-indigo-700"
            >
              {t('detailStudio.exportAllZip', '导出全部 ZIP')}
            </a>
          )}
          {approvedCount > 0 && (
            <a
              href={detailStudioApi.exportZipUrl(project.id, true)}
              download
              className="px-3 py-1.5 text-xs font-medium rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100"
            >
              {t('detailStudio.exportApprovedZip', '仅导出已确认 ZIP')} ({approvedCount})
            </a>
          )}
        </div>
      </div>
    </dialog>
  )
}
