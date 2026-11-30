import { useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import type { TargetAspect } from '../../types'
import {
  ASPECT_3_4_TOLERANCE,
  MIN_SLOT_HEIGHT,
  MIN_SLOT_WIDTH,
  TARGET_3_4_RATIO,
  formatUploadBytes,
  type LocalPrecheckIssue,
  type LocalPrecheckResult,
} from './slotUploadHelpers'

export interface SlotUploadPrecheckModalProps {
  slotIndex: number
  targetAspect?: TargetAspect
  file: File
  result: LocalPrecheckResult
  onConfirm: () => void
  onCancel: () => void
}

export function SlotUploadPrecheckModal({
  slotIndex,
  targetAspect = '3:4',
  file,
  result,
  onConfirm,
  onCancel,
}: SlotUploadPrecheckModalProps) {
  const { t } = useTranslation()
  const isSquare = targetAspect === '1:1'
  const ratio = isSquare ? 1 : TARGET_3_4_RATIO
  const tolerance = ASPECT_3_4_TOLERANCE
  const range = `${(ratio - tolerance).toFixed(2)}~${(ratio + tolerance).toFixed(2)}`
  const minimum = `${MIN_SLOT_WIDTH}×${isSquare ? MIN_SLOT_WIDTH : MIN_SLOT_HEIGHT}`

  useEffect(() => {
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel()
    }
    window.addEventListener('keydown', handleEscape)
    return () => window.removeEventListener('keydown', handleEscape)
  }, [onCancel])

  const renderIssueText = (issue: LocalPrecheckIssue): string => {
    switch (issue.code) {
      case 'format':
        return t('mainImageWorkbench.slotUpload.precheckFormat', {
          ...issue.params,
          defaultValue: `格式不是 JPG/PNG（实测：${issue.params.value}）`,
        })
      case 'size':
        return t('mainImageWorkbench.slotUpload.precheckSize', {
          ...issue.params,
          defaultValue: `文件大小超过 20MB（实测 ${issue.params.actual}，上限 20MB）`,
        })
      case 'aspect':
        return t('mainImageWorkbench.slotUpload.precheckAspect', {
          ...issue.params,
          targetAspect,
          range,
          defaultValue: `图片比例不是 ${targetAspect}（实测 ${issue.params.width}×${issue.params.height}，比例 ${issue.params.ratio}，要求 ${targetAspect} 约 ${range}）`,
        })
      case 'dimensions':
        return t('mainImageWorkbench.slotUpload.precheckDimensions', {
          ...issue.params,
          minimum,
          defaultValue: `图片尺寸小于 ${minimum}（实测 ${issue.params.width}×${issue.params.height}）`,
        })
      case 'decode':
      default:
        return t(
          'mainImageWorkbench.slotUpload.precheckDecode',
          '无法读取图片宽高（文件可能已损坏或格式不受支持）',
        )
    }
  }

  return (
    <div
      role="alertdialog"
      aria-modal="true"
      data-testid="upload-precheck-dialog"
      className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4"
    >
      <div className="bg-white rounded-xl shadow-2xl max-w-md w-full p-4 space-y-3 text-xs border border-amber-200">
        <div className="flex items-start justify-between gap-2">
          <h4 className="font-semibold text-amber-900 text-sm">
            {t('mainImageWorkbench.slotUpload.precheckTitle', {
              index: slotIndex,
              defaultValue: `本地预检发现规格不符（第 #${slotIndex} 格）`,
            })}
          </h4>
        </div>
        <p className="text-gray-700 leading-relaxed">
          {t('mainImageWorkbench.slotUpload.precheckSubtitle', {
            filename: file.name,
            meta: result.width && result.height
              ? `（${result.width}×${result.height}，${formatUploadBytes(result.sizeBytes)}）`
              : `（${formatUploadBytes(result.sizeBytes)}）`,
            defaultValue: `文件「${file.name}」未通过本地规格预检，是否仍然上传？`,
          })}
        </p>
        <ul className="list-disc list-inside space-y-1 text-rose-700 bg-rose-50 border border-rose-200 rounded-lg p-2.5">
          {result.issues.map((issue, idx) => (
            <li key={`${issue.code}-${idx}`}>{renderIssueText(issue)}</li>
          ))}
        </ul>
        <div className="flex items-center justify-end gap-2 pt-1">
          <button
            type="button"
            data-testid="precheck-cancel-btn"
            onClick={onCancel}
            className="px-3 py-1.5 text-xs font-medium text-gray-700 bg-white border border-gray-300 rounded-lg hover:bg-gray-50"
          >
            {t('mainImageWorkbench.slotUpload.precheckCancel', '取消')}
          </button>
          <button
            type="button"
            data-testid="precheck-confirm-upload-btn"
            onClick={onConfirm}
            className="px-3 py-1.5 text-xs font-medium text-white bg-amber-600 rounded-lg hover:bg-amber-700"
          >
            {t('mainImageWorkbench.slotUpload.precheckConfirm', '仍然上传（我确认）')}
          </button>
        </div>
      </div>
    </div>
  )
}
