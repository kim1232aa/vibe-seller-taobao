import { useEffect, useId, useRef, useState } from 'react'
import { MATERIAL_REJECT_SUGGESTIONS, RejectSuggestionChips } from '../mainImageWorkbench/rejectSuggestions'
import { toInlinePreviewUrl } from '../mainImageWorkbench/slotUploadHelpers'
import {
  hasMaterialPendingWriteback,
  type MaterialCenterCandidate,
  type MaterialCenterItem,
  type MaterialTypeKey,
} from '../../materialCenterTypes'

export interface MaterialReviewModalProps {
  item: MaterialCenterItem
  candidate: MaterialCenterCandidate
  busy: boolean
  onClose: () => void
  onSelectCandidate: (cand: MaterialCenterCandidate) => void
  onApprove: (cand: MaterialCenterCandidate, checklist: Record<string, boolean>) => Promise<void>
  onApproveAll?: () => Promise<void>
  onWriteback?: () => Promise<void>
  onReject: (cand: MaterialCenterCandidate, note: string) => Promise<void>
  onRegenerateWithFeedback?: (cand: MaterialCenterCandidate, note: string) => Promise<void>
  onAiReview: (cand: MaterialCenterCandidate) => Promise<void>
  onCutoutFromWhite?: (whiteCandId: string) => Promise<void>
  onPurifyWhite?: (candId: string) => Promise<void>
}

const TYPE_ORDER: Record<MaterialTypeKey, number> = {
  white_bg: 0,
  transparent: 1,
  scene: 2,
}

const AI_CHECK_LABELS: Record<string, string> = {
  same_product: '商品与原图一致',
  pure_white_bg: '背景纯白无灰边',
  clean_cutout: '透明抠图边缘干净',
  natural_scene: '场景真实自然协调',
  no_collage_or_border: '无拼图/合图/白边',
  no_promotional_text: '无促销文字/水印',
  no_human_parts: '无人体/手指/嘴唇',
  subject_intact: '主体完整无畸变',
  compliance_and_safety: '合规/无违禁元素',
}

const CHECKS_BY_TYPE: Record<MaterialTypeKey, Array<{ key: string; label: string }>> = {
  white_bg: [
    { key: 'pure_white', label: '纯白背景（RGB 255），无灰边杂物' },
    { key: 'no_text_or_body', label: '无促销文字牛皮癣、无人体/手指/嘴唇' },
    { key: 'same_product', label: '单主体正面完整，颜色包装与原图一致' },
  ],
  transparent: [
    { key: 'clean_alpha', label: '棋盘格透明通道干净，无明显白边毛刺' },
    { key: 'intact_subject', label: '内部白色包装/高光未被误抠穿，无文字牛皮癣' },
    { key: 'same_product', label: '商品外观与原图一致' },
  ],
  scene: [
    { key: 'natural_scene', label: '场景真实协调，无生硬拼图/合图/白边' },
    { key: 'no_overlay', label: '无牛皮癣促销大字与价格标签' },
    { key: 'same_product', label: '商品主体突出清晰，与原图一致' },
  ],
}

export function MaterialReviewModal({
  item,
  candidate,
  busy,
  onClose,
  onSelectCandidate,
  onApprove,
  onApproveAll,
  onWriteback,
  onReject,
  onRegenerateWithFeedback,
  onAiReview,
  onCutoutFromWhite,
  onPurifyWhite,
}: MaterialReviewModalProps) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDialogElement | null>(null)
  const [checks, setChecks] = useState<Record<string, boolean>>({})
  const [rejectNote, setRejectNote] = useState('')
  const [checkerOverride, setCheckerOverride] = useState<Record<string, boolean>>({})
  const showChecker =
    checkerOverride[candidate.candidate_id] ?? candidate.material_type === 'transparent'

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

  const verdict = candidate.ai_review?.verdict
  const humanDecision = candidate.human_review?.decision
  const aiChecks = Object.entries(candidate.ai_review?.checks ?? {})
  const aiReasons = candidate.ai_review?.reasons ?? []
  const checklistDefs = CHECKS_BY_TYPE[candidate.material_type]
  const refUrl = candidate.reference_images[0] || item.reference_images[0]?.url || item.cover_url || ''
  const sizeKb = `${Math.round(candidate.size_bytes / 1024)} KB`

  const orderedTabs = (() => {
    const byType = new Map<MaterialTypeKey, MaterialCenterCandidate>()
    for (const c of item.candidates) {
      const existing = byType.get(c.material_type)
      if (!existing) {
        byType.set(c.material_type, c)
      } else if (
        c.human_review?.decision === 'approve' &&
        existing.human_review?.decision !== 'approve'
      ) {
        byType.set(c.material_type, c)
      }
    }
    if (!byType.has(candidate.material_type) || byType.get(candidate.material_type)?.candidate_id !== candidate.candidate_id) {
      byType.set(candidate.material_type, candidate)
    }
    return Array.from(byType.values()).sort(
      (a, b) => TYPE_ORDER[a.material_type] - TYPE_ORDER[b.material_type],
    )
  })()
  const unapprovedCount = orderedTabs.filter(c => c.human_review?.decision !== 'approve').length
  const canWriteback = hasMaterialPendingWriteback(item)

  return (
    <dialog
      ref={dialogRef}
      data-testid="mc-review-dialog"
      aria-labelledby={titleId}
      className="m-auto rounded-xl shadow-2xl border border-gray-200 max-w-4xl w-[94vw] max-h-[92vh] p-0 bg-white text-xs overflow-hidden flex flex-col"
    >
      <div className="px-4 py-3 border-b border-gray-200 bg-gray-50 flex items-center justify-between gap-2 shrink-0">
        <div className="min-w-0">
          <h1 id={titleId} className="text-sm font-semibold text-gray-900">
            素材大图检查与人工确认
          </h1>
          <p className="text-[11px] text-gray-500 truncate mt-0.5">
            {item.title} · ID {item.item_id}
          </p>
        </div>
        <button
          type="button"
          onClick={closeSafely}
          aria-label="关闭弹窗"
          className="text-gray-400 hover:text-gray-700 p-1 text-base leading-none"
        >
          ✕
        </button>
      </div>

      <div className="p-4 overflow-y-auto flex-1 space-y-4">
        {(orderedTabs.length > 1 || humanDecision) && (
          <div className="flex flex-wrap gap-1.5 items-center justify-between">
            {orderedTabs.length > 1 ? (
              <div className="flex flex-wrap gap-1.5">
                {orderedTabs.map(c => (
                  <button
                    key={c.candidate_id}
                    type="button"
                    onClick={() => onSelectCandidate(c)}
                    className={`px-2.5 py-1 rounded border text-[11px] ${
                      c.candidate_id === candidate.candidate_id
                        ? 'border-indigo-600 bg-indigo-50 text-indigo-800 font-semibold'
                        : 'border-gray-200 bg-white text-gray-700 hover:bg-gray-50'
                    }`}
                  >
                    {c.material_type === 'white_bg' ? '白底图' : c.material_type === 'transparent' ? '透明图' : '场景图'}
                    {' · '}
                    {c.width}×{c.height}
                    {c.human_review?.decision === 'approve'
                      ? ' ✓'
                      : c.human_review?.decision === 'reject'
                        ? ' ✗'
                        : ''}
                  </button>
                ))}
              </div>
            ) : <span />}
            {humanDecision === 'approve' ? (
              <span data-testid="mc-human-status-badge" className="px-2 py-0.5 rounded bg-emerald-100 text-emerald-800 font-medium text-[11px]">
                人工状态：已确认可用
              </span>
            ) : humanDecision === 'reject' ? (
              <span data-testid="mc-human-status-badge" className="px-2 py-0.5 rounded bg-rose-100 text-rose-800 font-medium text-[11px]">
                人工状态：已退回{candidate.human_review?.note ? `（${candidate.human_review.note}）` : ''}
              </span>
            ) : null}
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 bg-gray-50 p-3 rounded-lg border border-gray-200">
          <div className="space-y-1.5">
            <div className="font-medium text-gray-800">参考原图</div>
            <div className="aspect-square max-h-72 rounded border border-gray-200 bg-white flex items-center justify-center overflow-hidden">
              {refUrl ? (
                <img src={refUrl} alt="参考原图" className="w-full h-full object-contain" />
              ) : (
                <span className="text-gray-400">暂无参考原图</span>
              )}
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-gray-800">
                候选素材（{candidate.width}×{candidate.height} · {candidate.image_format.toUpperCase()} · {sizeKb}）
              </span>
              {candidate.material_type === 'transparent' && (
                <label className="inline-flex items-center gap-1 text-[11px] text-gray-600 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={showChecker}
                    onChange={e =>
                      setCheckerOverride(prev => ({
                        ...prev,
                        [candidate.candidate_id]: e.target.checked,
                      }))
                    }
                  />
                  棋盘格透明底
                </label>
              )}
            </div>
            <div className={`aspect-square max-h-72 rounded border border-gray-300 flex items-center justify-center overflow-hidden ${showChecker ? 'mc-checkerboard' : 'bg-white'}`}>
              <img
                src={toInlinePreviewUrl(candidate.image_url)}
                alt="候选素材大图"
                className="w-full h-full object-contain"
              />
            </div>
            {candidate.generation_note && (
              <p className="text-[11px] text-gray-600 bg-white rounded border border-gray-200 p-2 break-words">
                生成说明：{candidate.generation_note}
              </p>
            )}
          </div>
        </div>

        <div className={`p-3 rounded-lg border ${
          verdict === 'pass'
            ? 'bg-green-50 border-green-200 text-green-900'
            : verdict === 'reject'
              ? 'bg-rose-50 border-rose-200 text-rose-900'
              : 'bg-purple-50 border-purple-200 text-purple-900'
        }`}>
          <div className="flex items-center justify-between gap-2 mb-1">
            <span className="font-semibold">
              AI 审核结论：{verdict === 'pass' ? '通过' : verdict === 'reject' ? '驳回' : '待人工核对'}
            </span>
            <button
              type="button"
              disabled={busy}
              onClick={() => void onAiReview(candidate)}
              className="px-2 py-0.5 text-[11px] bg-white border border-current/30 rounded hover:bg-white/80 disabled:opacity-50"
            >
              重新 AI 审核
            </button>
          </div>
          {aiChecks.length > 0 && (
            <div className="flex flex-wrap gap-2 mt-1">
              {aiChecks.map(([k, ok]) => (
                <span key={k} className="px-1.5 py-0.5 rounded bg-white/80 text-[11px]">
                  {ok ? '✓' : '✗'} {AI_CHECK_LABELS[k] ?? k}
                </span>
              ))}
            </div>
          )}
          {aiReasons.length > 0 && (
            <ul className="list-disc list-inside mt-1 text-[11px]">
              {aiReasons.map((r, i) => <li key={i}>{r}</li>)}
            </ul>
          )}
        </div>

        <div className="p-3 rounded-lg border border-gray-200 bg-white space-y-2">
          <div className="font-semibold text-gray-800">人工核对项</div>
          {checklistDefs.map(chk => (
            <label key={chk.key} className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={!!checks[chk.key]}
                onChange={e => setChecks(prev => ({ ...prev, [chk.key]: e.target.checked }))}
                className="rounded border-gray-300 text-indigo-600"
              />
              <span className="text-gray-700">{chk.label}</span>
            </label>
          ))}
          <div className="space-y-1.5 pt-1">
            <RejectSuggestionChips
              suggestions={MATERIAL_REJECT_SUGGESTIONS}
              value={rejectNote}
              onChange={setRejectNote}
              testIdPrefix="mc-review-reject-chip"
            />
            <input
              type="text"
              data-testid="mc-review-reject-note"
              value={rejectNote}
              onChange={e => setRejectNote(e.target.value)}
              placeholder="退回备注（可选）"
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded text-xs"
            />
          </div>
        </div>
      </div>

      <div className="px-4 py-3 border-t border-gray-200 bg-gray-50 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 flex-wrap">
          {candidate.material_type === 'white_bg' && onPurifyWhite && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void onPurifyWhite(candidate.candidate_id)}
              className="px-3 py-1.5 text-xs font-medium text-sky-800 bg-sky-50 border border-sky-200 rounded-lg hover:bg-sky-100 disabled:opacity-50"
            >
              白底提纯
            </button>
          )}
          {candidate.material_type === 'white_bg' && onCutoutFromWhite && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void onCutoutFromWhite(candidate.candidate_id)}
              className="px-3 py-1.5 text-xs font-medium text-emerald-800 bg-emerald-50 border border-emerald-200 rounded-lg hover:bg-emerald-100 disabled:opacity-50"
            >
              从白底图抠透明图
            </button>
          )}
          <a
            href={candidate.download_url}
            download
            className="px-3 py-1.5 text-xs font-medium text-blue-700 bg-blue-50 border border-blue-200 rounded-lg hover:bg-blue-100"
          >
            下载单张
          </a>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            disabled={busy}
            onClick={() => void onReject(candidate, rejectNote)}
            className="px-3 py-1.5 text-xs font-medium text-rose-700 bg-rose-50 border border-rose-300 rounded-lg hover:bg-rose-100 disabled:opacity-50"
          >
            退回
          </button>
          {onRegenerateWithFeedback && (
            <button
              type="button"
              data-testid="mc-review-redo-btn"
              disabled={busy}
              onClick={() =>
                void onRegenerateWithFeedback(
                  candidate,
                  rejectNote.trim() || candidate.human_review?.note || '',
                )
              }
              className="px-3 py-1.5 text-xs font-medium text-amber-800 bg-amber-50 border border-amber-300 rounded-lg hover:bg-amber-100 disabled:opacity-50"
            >
              按意见重做
            </button>
          )}
          <button
            type="button"
            autoFocus
            disabled={busy}
            onClick={() => void onApprove(candidate, checks)}
            className="px-4 py-1.5 text-xs font-medium text-white bg-indigo-600 rounded-lg hover:bg-indigo-700 disabled:opacity-50"
          >
            确认可用
          </button>
          {onApproveAll && unapprovedCount > 1 && (
            <button
              type="button"
              data-testid="mc-review-approve-all-btn"
              disabled={busy}
              onClick={() => void onApproveAll()}
              className="px-3 py-1.5 text-xs font-medium text-emerald-800 bg-emerald-50 border border-emerald-300 rounded-lg hover:bg-emerald-100 disabled:opacity-50"
            >
              全部确认 ({unapprovedCount})
            </button>
          )}
          {onWriteback && (
            <button
              type="button"
              data-testid="mc-review-writeback-btn"
              disabled={busy || !canWriteback}
              title={canWriteback ? '上传并保存已确认素材到千牛，随后自动回读核验' : '请先点「确认可用」后再补到千牛'}
              onClick={() => void onWriteback()}
              className="px-3 py-1.5 text-xs font-medium text-white bg-emerald-600 rounded-lg hover:bg-emerald-700 disabled:opacity-50"
            >
              {busy ? '处理中…' : '补到千牛（落位）'}
            </button>
          )}
        </div>
      </div>
    </dialog>
  )
}
