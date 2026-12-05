import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { RejectSuggestionChips } from '../mainImageWorkbench/rejectSuggestions'
import {
  DETAIL_HUMAN_CHECKLIST,
  DETAIL_REJECT_SUGGESTIONS,
  type DetailHumanDecision,
  type DetailReference,
  type DetailSlot,
} from './types'

export interface DetailReviewModalProps {
  slot: DetailSlot
  references: DetailReference[]
  productName: string
  busy: boolean
  onClose: () => void
  onAiReview: (slotId: string) => Promise<void>
  onHumanReview: (
    slotId: string,
    decision: DetailHumanDecision,
    note: string,
    checklist: Record<string, boolean>,
  ) => Promise<void>
  onRefineAndRegenerate: (slotId: string, note: string) => Promise<void>
}

const CHECK_LABELS: Record<string, string> = {
  same_product: '商品主体一致',
  layout_and_section_fit: '版式契合详情卡位',
  no_garbled_text: '无乱码/虚构认证',
  no_collage_artifacts: '无拼图割裂/白边伪影',
  compliance_and_safety: '广告法及平台合规',
}

export function DetailReviewModal({
  slot,
  references,
  productName,
  busy,
  onClose,
  onAiReview,
  onHumanReview,
  onRefineAndRegenerate,
}: DetailReviewModalProps) {
  const { t } = useTranslation()
  const titleId = useId()
  const dialogRef = useRef<HTMLDialogElement | null>(null)
  const [checklist, setChecklist] = useState<Record<string, boolean>>(
    slot.human_review?.checklist ?? {},
  )
  const [rejectNote, setRejectNote] = useState(slot.human_review?.note ?? '')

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

  const refItem =
    references[slot.ref_image_index] ?? references[0] ?? null
  const verdict = slot.ai_review?.verdict
  const aiChecks = Object.entries(slot.ai_review?.checks ?? {})
  const aiReasons = slot.ai_review?.reasons ?? []
  const complianceIssues = slot.ai_review?.compliance_issues ?? []

  return (
    <dialog
      ref={dialogRef}
      data-testid="detail-review-dialog"
      aria-labelledby={titleId}
      className="m-auto rounded-xl shadow-2xl border border-gray-200 max-w-4xl w-[94vw] max-h-[92vh] p-0 bg-white text-xs overflow-hidden flex flex-col"
    >
      <div className="px-4 py-3 border-b border-gray-200 bg-gray-50 flex items-center justify-between gap-2 shrink-0">
        <div className="min-w-0">
          <h2 id={titleId} className="text-sm font-semibold text-gray-900">
            {t('detailStudio.reviewModalTitle', '详情图检查与人工确认')} · {slot.stage_name}
          </h2>
          <p className="text-[11px] text-gray-500 truncate mt-0.5">
            {productName || '未命名商品'} · {slot.title}
          </p>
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

      <div className="p-4 overflow-y-auto flex-1 space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-gray-50 p-3 rounded-lg border border-gray-200">
          <div className="space-y-1.5">
            <div className="font-medium text-gray-800">
              {t('detailStudio.refOriginal', '参考原图')}
              {refItem ? `（${refItem.filename}）` : ''}
            </div>
            <div className="aspect-[3/4] max-h-80 rounded border border-gray-200 bg-white flex items-center justify-center overflow-hidden">
              {refItem?.preview_url ? (
                <img
                  src={refItem.preview_url}
                  alt={refItem.filename}
                  className="w-full h-full object-contain"
                />
              ) : (
                <span className="text-gray-400">暂无参考图</span>
              )}
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="font-medium text-gray-800">
              {t('detailStudio.generatedCandidate', '生成详情切片')}
              {slot.width && slot.height ? `（${slot.width}×${slot.height}）` : ''}
              {slot.aspect_ratio
                ? ` · ${slot.aspect_ratio}${slot.resolution ? ` / ${slot.resolution}` : ''}`
                : ''}
            </div>
            <div className="aspect-[3/4] max-h-80 rounded border border-gray-300 bg-white flex items-center justify-center overflow-hidden">
              {slot.image_url ? (
                <img
                  src={slot.image_url}
                  alt={slot.title}
                  className="w-full h-full object-contain"
                />
              ) : (
                <span className="text-gray-400">暂无生成图片</span>
              )}
            </div>
          </div>
        </div>

        <div
          className={`p-3 rounded-lg border ${
            verdict === 'pass'
              ? 'bg-green-50 border-green-200 text-green-900'
              : verdict === 'reject'
                ? 'bg-rose-50 border-rose-200 text-rose-900'
                : 'bg-purple-50 border-purple-200 text-purple-900'
          }`}
        >
          <div className="flex items-center justify-between gap-2 mb-1">
            <span className="font-semibold">
              AI 审核结论：
              {verdict === 'pass'
                ? '通过'
                : verdict === 'reject'
                  ? '驳回'
                  : '待人工核对'}
              {slot.ai_review?.model ? `（${slot.ai_review.model}）` : ''}
            </span>
            <button
              type="button"
              disabled={busy}
              onClick={() => void onAiReview(slot.slot_id)}
              className="px-2 py-0.5 text-[11px] bg-white border border-current/30 rounded hover:bg-white/80 disabled:opacity-50"
            >
              重新 AI 审核
            </button>
          </div>
          {slot.ai_review?.observed_subject && (
            <p className="text-[11px] mb-1">
              模型识别主体：{slot.ai_review.observed_subject}
            </p>
          )}
          {aiChecks.length > 0 && (
            <div className="flex flex-wrap gap-1.5 mt-1">
              {aiChecks.map(([k, ok]) => (
                <span key={k} className="px-1.5 py-0.5 rounded bg-white/80 text-[11px]">
                  {ok ? '✓' : '✗'} {CHECK_LABELS[k] ?? k}
                </span>
              ))}
            </div>
          )}
          {(aiReasons.length > 0 || complianceIssues.length > 0) && (
            <ul className="list-disc list-inside mt-1 text-[11px]">
              {[...aiReasons, ...complianceIssues].map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          )}
        </div>

        <div className="p-3 rounded-lg border border-gray-200 bg-white space-y-2">
          <div className="font-semibold text-gray-800">
            {t('detailStudio.humanChecklistTitle', '人工核对项')}
          </div>
          {DETAIL_HUMAN_CHECKLIST.map(chk => (
            <label key={chk.key} className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={!!checklist[chk.key]}
                onChange={e =>
                  setChecklist(prev => ({ ...prev, [chk.key]: e.target.checked }))
                }
                className="rounded border-gray-300 text-indigo-600"
              />
              <span className="text-gray-700">{chk.label}</span>
            </label>
          ))}
          <div className="space-y-1.5 pt-1">
            <RejectSuggestionChips
              suggestions={[...DETAIL_REJECT_SUGGESTIONS]}
              value={rejectNote}
              onChange={setRejectNote}
              testIdPrefix="detail-reject-chip"
            />
            <input
              type="text"
              data-testid="detail-review-reject-note"
              value={rejectNote}
              onChange={e => setRejectNote(e.target.value)}
              placeholder={t('detailStudio.rejectNotePlaceholder', '退回或重做修改意见（可选）')}
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded text-xs"
            />
          </div>
        </div>
      </div>

      <div className="px-4 py-3 border-t border-gray-200 bg-gray-50 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div>
          {slot.download_url && (
            <a
              href={slot.download_url}
              download
              className="px-3 py-1.5 text-xs font-medium text-blue-700 bg-blue-50 border border-blue-200 rounded-lg hover:bg-blue-100"
            >
              {t('detailStudio.downloadSingle', '下载单张')}
            </a>
          )}
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            disabled={busy}
            onClick={() => void onHumanReview(slot.slot_id, 'reject', rejectNote, checklist)}
            className="px-3 py-1.5 text-xs font-medium text-rose-700 bg-rose-50 border border-rose-300 rounded-lg hover:bg-rose-100 disabled:opacity-50"
          >
            {t('detailStudio.humanRejectBtn', '退回')}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void onRefineAndRegenerate(slot.slot_id, rejectNote)}
            className="px-3 py-1.5 text-xs font-medium text-amber-800 bg-amber-50 border border-amber-300 rounded-lg hover:bg-amber-100 disabled:opacity-50"
          >
            {t('detailStudio.redoWithNoteBtn', '按意见润色重做')}
          </button>
          <button
            type="button"
            data-testid="detail-review-approve-btn"
            disabled={busy}
            onClick={() => void onHumanReview(slot.slot_id, 'approve', rejectNote, checklist)}
            className="px-4 py-1.5 text-xs font-medium text-white bg-indigo-600 rounded-lg hover:bg-indigo-700 disabled:opacity-50"
          >
            {t('detailStudio.humanApproveBtn', '确认可用')}
          </button>
        </div>
      </div>
    </dialog>
  )
}
