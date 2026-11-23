import type React from 'react'
import { useTranslation } from 'react-i18next'
import type { Main34Item, AIReviewResult } from '../../types'

export interface HumanReviewModalProps {
  reviewItem: Main34Item
  onClose: () => void
  onSubmit: (decision: 'approve' | 'reject') => void
  humanChecks: { check1: boolean; check2: boolean; check3: boolean }
  setHumanChecks: React.Dispatch<React.SetStateAction<{ check1: boolean; check2: boolean; check3: boolean }>>
  rejectNote: string
  setRejectNote: (note: string) => void
  submittingReview: boolean
}

export function HumanReviewModal({
  reviewItem,
  onClose,
  onSubmit,
  humanChecks,
  setHumanChecks,
  rejectNote,
  setRejectNote,
  submittingReview,
}: HumanReviewModalProps) {
  const { t } = useTranslation()
  const candidate = reviewItem.latest_candidate || reviewItem.current_candidate || reviewItem.candidates?.[0]
  const aiReview = (candidate?.ai_review as AIReviewResult | null) || null
  const verdict = aiReview?.verdict || (reviewItem.status === 'pending_human_review' ? 'needs_human' : undefined)
  const isReadOnly = reviewItem.status === 'done'

  return (
    <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl shadow-2xl max-w-2xl w-full max-h-[90vh] flex flex-col overflow-hidden animate-in fade-in duration-150">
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
            onClick={onClose}
            className="text-gray-400 hover:text-gray-600 text-lg leading-none p-1"
          >
            ✕
          </button>
        </div>

        {/* Body */}
        <div className="p-4 overflow-y-auto space-y-4 flex-1 text-xs">
          {/* Official specs notice */}
          <div className="p-2.5 bg-amber-50 rounded-lg border border-amber-200 text-amber-800 text-[11px] flex flex-col gap-1">
            <div className="flex items-center gap-1.5 font-medium">
              <span>ℹ</span>
              <span>{t('mainImageWorkbench.humanReview.constraintOfficial', '官方规格：宽高比 3:4，推荐尺寸 1440×1920，至多上传 5 张；文件大小 ≤ 20MB，尺寸 ≥ 200px')}</span>
            </div>
          </div>

          {/* Images comparison: 1:1 original vs 3:4 candidate with localized alt */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-gray-50 p-3 rounded-lg border border-gray-200">
            <div>
              <div className="font-medium text-gray-700 mb-2">{t('mainImageWorkbench.humanReview.originalSection', '原 1:1 主图（最多 5 张）')}</div>
              <div className="flex flex-wrap gap-2">
                {reviewItem.source_images && reviewItem.source_images.length > 0 ? (
                  reviewItem.source_images.slice(0, 5).map((img: unknown, idx) => {
                    const entry = img as Record<string, unknown> | string
                    const url = typeof entry === 'string' ? entry : String(entry?.url || entry?.src || entry?.picture_path || '')
                    return (
                      <div key={idx} className="flex flex-col items-center">
                        <img
                          src={url}
                          alt={t('mainImageWorkbench.table.originalImageAlt', { index: idx + 1, defaultValue: `原图 ${idx + 1}` })}
                          className="w-16 h-16 object-cover rounded border border-gray-200 bg-white"
                        />
                        <span className="text-[9px] text-gray-400 mt-0.5">#{idx + 1}</span>
                      </div>
                    )
                  })
                ) : (
                  <div className="text-gray-400">{t('mainImageWorkbench.table.noOriginalImages', '暂无原图')}</div>
                )}
              </div>
            </div>

            <div>
              <div className="font-medium text-gray-700 mb-2">{t('mainImageWorkbench.humanReview.candidateSection', '候选 3:4（对应顺序，最多 5 张）')}</div>
              {reviewItem.candidates && reviewItem.candidates.length > 0 ? (
                <div className="flex flex-wrap gap-2">
                  {reviewItem.candidates.slice(0, 5).map((cand, idx) => (
                    <div key={cand.candidate_id || cand.id || idx} className="w-16 h-22 rounded border border-gray-300 overflow-hidden bg-white shadow-sm flex flex-col shrink-0">
                      <img
                        src={cand.download_url || cand.image_url || cand.image_path}
                        alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                        className="w-full h-full object-cover flex-1"
                      />
                      <span className="text-[9px] text-gray-600 bg-gray-100 text-center py-0.5">#{idx + 1}</span>
                    </div>
                  ))}
                </div>
              ) : candidate?.download_url || candidate?.image_url || candidate?.image_path ? (
                <div className="w-28 h-38 rounded border border-gray-300 overflow-hidden bg-white shadow-sm flex flex-col">
                  <img
                    src={candidate.download_url || candidate.image_url || candidate.image_path}
                    alt={t('mainImageWorkbench.table.candidateImageAlt', '3:4 候选图')}
                    className="w-full h-full object-cover flex-1"
                  />
                  <span className="text-[9px] text-gray-600 bg-gray-100 text-center py-0.5">#1</span>
                </div>
              ) : (
                <div className="text-gray-400">{t('mainImageWorkbench.table.noCandidateImage', '暂无候选图')}</div>
              )}
            </div>
          </div>

          {/* AI Review Results (Dynamic, never hardcoded) */}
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
                {verdict === 'pass'
                  ? t('mainImageWorkbench.humanReview.aiReviewPassed', 'AI 审核：通过')
                  : verdict === 'reject'
                    ? t('mainImageWorkbench.humanReview.aiReviewRejected', 'AI 审核：未通过')
                    : verdict === 'needs_human'
                      ? t('mainImageWorkbench.humanReview.aiReviewNeedsHuman', 'AI 审核：需要人工检查')
                      : t('mainImageWorkbench.humanReview.aiReviewEmpty', '未执行 AI 审核，需人工核对')}
              </span>
            </div>

            {/* Render check items only when real AI vision checks exist */}
            {aiReview?.vision?.checks && aiReview.vision.checks.length > 0 ? (
              <ul className="space-y-1 list-none pl-0">
                {aiReview.vision.checks.map(chk => (
                  <li key={chk.key} className="flex items-center gap-1.5">
                    <span className={chk.passed === true ? 'text-green-600' : chk.passed === false ? 'text-red-600 font-bold' : 'text-amber-600'}>
                      {chk.passed === true ? '✓' : chk.passed === false ? '✗' : '?'}
                    </span>
                    <span>{t(`mainImageWorkbench.visionChecks.${chk.key}`, chk.key)}</span>
                    {chk.reason && <span className="text-gray-500 text-[10px]">({chk.reason})</span>}
                  </li>
                ))}
              </ul>
            ) : aiReview?.reasons && aiReview.reasons.length > 0 ? (
              <ul className="space-y-1 list-disc list-inside">
                {aiReview.reasons.map((r, idx) => (
                  <li key={idx}>{r}</li>
                ))}
              </ul>
            ) : (
              <div className="text-purple-700 italic text-[11px]">
                {t('mainImageWorkbench.humanReview.aiReviewEmpty', '未执行 AI 审核，需人工核对')}
              </div>
            )}
          </div>

          {/* 3 Manual Checkboxes (Only enabled in non-read-only review) */}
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

          {/* Feedback note for reject (Only in non-read-only review) */}
          {!isReadOnly && (
            <div>
              <label className="block font-medium text-gray-700 mb-1">
                {t('mainImageWorkbench.humanReview.rejectPromptTitle', '退回重做意见')}
              </label>
              <textarea
                value={rejectNote}
                onChange={e => setRejectNote(e.target.value)}
                placeholder={t('mainImageWorkbench.humanReview.rejectPlaceholder', '请写明需要调整的细节（如：背景过暗、商品边缘毛糙、文字有误）')}
                className="w-full h-16 p-2 text-xs border border-gray-300 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500"
              />
            </div>
          )}
        </div>

        {/* Footer actions: in read-only mode, only show Close; otherwise show Reject/Approve */}
        <div className="p-4 border-t border-gray-200 bg-gray-50 flex items-center justify-between">
          {!isReadOnly ? (
            <>
              <button
                onClick={() => onSubmit('reject')}
                disabled={submittingReview}
                className="px-3.5 py-1.5 text-xs font-medium text-rose-700 bg-rose-50 border border-rose-300 rounded-lg hover:bg-rose-100 disabled:opacity-50"
              >
                {submittingReview ? t('mainImageWorkbench.humanReview.submitting', '正在处理…') : t('mainImageWorkbench.humanReview.rejectAndRedo', '退回重做')}
              </button>

              <div className="flex items-center gap-2">
                <button
                  onClick={onClose}
                  className="px-3.5 py-1.5 text-xs font-medium text-gray-700 bg-white border border-gray-300 rounded-lg hover:bg-gray-50"
                >
                  {t('mainImageWorkbench.humanReview.close', '关闭')}
                </button>
                <button
                  onClick={() => onSubmit('approve')}
                  disabled={submittingReview}
                  className="px-4 py-1.5 text-xs font-medium text-white bg-indigo-600 rounded-lg hover:bg-indigo-700 disabled:opacity-50 shadow-sm"
                >
                  {submittingReview ? t('mainImageWorkbench.humanReview.submitting', '正在处理…') : t('mainImageWorkbench.humanReview.confirmUse', '确认使用这张图')}
                </button>
              </div>
            </>
          ) : (
            <div className="flex justify-end w-full">
              <button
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
