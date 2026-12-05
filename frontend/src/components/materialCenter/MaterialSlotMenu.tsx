import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type {
  MaterialCenterCandidate,
  MaterialCenterRefImage,
  MaterialTypeKey,
} from '../../materialCenterTypes'

export interface MaterialSlotMenuProps {
  itemId: string
  materialType: MaterialTypeKey
  candidate: MaterialCenterCandidate | null
  whiteBgCandidate: MaterialCenterCandidate | null
  refs: MaterialCenterRefImage[]
  busy: boolean
  onClose: () => void
  onGenerate: (opts: {
    referenceSlots: number[]
    targetAspect: '1:1' | '3:4'
    customPrompt: string
  }) => void
  onCutoutFromWhite?: (whiteCandidateId: string) => void
  onPurifyWhite?: (candidateId: string) => void
  onUploadLocal: (aspect: '1:1' | '3:4') => void
  onOpenReview: (cand: MaterialCenterCandidate) => void
  onApprove: (cand: MaterialCenterCandidate) => void
  onWithdraw: (cand: MaterialCenterCandidate) => void
}

export function MaterialSlotMenu({
  itemId,
  materialType,
  candidate,
  whiteBgCandidate,
  refs,
  busy,
  onClose,
  onGenerate,
  onCutoutFromWhite,
  onPurifyWhite,
  onUploadLocal,
  onOpenReview,
  onApprove,
  onWithdraw,
}: MaterialSlotMenuProps) {
  const { t } = useTranslation()
  const defaultPicks = refs.filter(r => r.recommended !== false).slice(0, 2).map(r => r.slot)
  const [pickedSlots, setPickedSlots] = useState<number[]>(
    defaultPicks.length > 0 ? defaultPicks : refs.slice(0, 1).map(r => r.slot),
  )
  const [aspect, setAspect] = useState<'1:1' | '3:4'>(candidate?.target_aspect ?? '1:1')
  const [customPrompt, setCustomPrompt] = useState('')

  const toggleSlot = (slot: number) => {
    setPickedSlots(prev => {
      const next = prev.includes(slot) ? prev.filter(s => s !== slot) : [...prev, slot]
      return next.sort((a, b) => a - b)
    })
  }

  const isRejected = Boolean(
    candidate &&
      (candidate.human_review?.decision === 'reject' ||
        candidate.ai_review?.verdict === 'reject'),
  )
  const previousRejectReason = isRejected
    ? (candidate?.human_review?.note?.trim() ||
        candidate?.ai_review?.reasons?.map(r => r.trim()).filter(Boolean).join('；') ||
        '')
    : ''

  return (
    <div
      role="menu"
      data-testid={`mc-slot-menu-${itemId}-${materialType}`}
      className="absolute top-full left-0 mt-1 z-30 w-64 rounded-lg bg-white border border-gray-200 shadow-lg p-2.5 text-left space-y-2"
    >
      <div className="flex items-center justify-between">
        <span className="text-[11px] font-semibold text-gray-800">
          {materialType === 'white_bg' ? '白底图操作' : materialType === 'transparent' ? '透明图操作' : '场景图操作'}
        </span>
        <button type="button" onClick={onClose} className="text-gray-400 hover:text-gray-700 text-xs">✕</button>
      </div>

      {refs.length > 0 && (
        <div className="space-y-1">
          <div className="text-[10px] text-gray-500">选择参考主图（自动避开多字规格图）：</div>
          <div className="flex flex-wrap gap-1.5">
            {refs.map(r => (
              <label key={r.slot} className="inline-flex items-center gap-1 text-[10px] text-gray-700 cursor-pointer">
                <input
                  type="checkbox"
                  checked={pickedSlots.includes(r.slot)}
                  onChange={() => toggleSlot(r.slot)}
                  className="rounded border-gray-300"
                />
                <span>#{r.slot}</span>
                {r.recommended && <span className="text-emerald-700 bg-emerald-50 px-1 rounded">荐</span>}
                {r.is_text_heavy && <span className="text-amber-700 bg-amber-50 px-1 rounded">字多</span>}
              </label>
            ))}
          </div>
        </div>
      )}

      {materialType === 'scene' && (
        <div className="grid gap-1 text-[10px] text-gray-600">
          <span>{t('materialCenter.spec.aspect', '输出比例（每张 ≤3MB）：')}</span>
          {(['1:1', '3:4'] as const).map(a => (
            <label key={a} className="inline-flex items-center gap-1 cursor-pointer shrink-0">
              <input
                type="radio"
                name={`aspect-${itemId}`}
                checked={aspect === a}
                onChange={() => setAspect(a)}
              />
              {a === '1:1'
                ? t('materialCenter.spec.squareChoice', '1:1 推荐 1440×1440，最低 750×750')
                : t('materialCenter.spec.portraitChoice', '3:4 推荐 1440×1920，最低 750×1000')}
            </label>
          ))}
        </div>
      )}

      {isRejected && previousRejectReason && (
        <div
          data-testid={`mc-slot-reject-reason-${itemId}-${materialType}`}
          className="rounded bg-rose-50 border border-rose-200 px-2 py-1.5 text-[10px] text-rose-800 leading-snug break-words"
        >
          <span className="font-semibold">上次退回意见（重生成时将参考）：</span>
          <span>{previousRejectReason}</span>
        </div>
      )}

      <input
        type="text"
        value={customPrompt}
        onChange={e => setCustomPrompt(e.target.value)}
        placeholder="额外要求（可选：如只要单支正面/放浅粉台面）"
        className="w-full px-2 py-1 text-[11px] border border-gray-300 rounded focus:outline-none focus:ring-1 focus:ring-indigo-500"
      />

      <div className="space-y-1">
        <button
          type="button"
          role="menuitem"
          disabled={busy || pickedSlots.length === 0}
          onClick={() => {
            onClose()
            onGenerate({ referenceSlots: pickedSlots, targetAspect: aspect, customPrompt })
          }}
          className="w-full px-2.5 py-1.5 text-[11px] font-medium text-white bg-indigo-600 rounded hover:bg-indigo-700 disabled:opacity-50"
        >
          {candidate ? '按参考重新生成' : 'AI 生成'}
        </button>

        {materialType === 'transparent' && whiteBgCandidate && onCutoutFromWhite && (
          <button
            type="button"
            role="menuitem"
            data-testid={`mc-cutout-from-white-${itemId}`}
            disabled={busy}
            onClick={() => {
              onClose()
              onCutoutFromWhite(whiteBgCandidate.candidate_id)
            }}
            className="w-full px-2.5 py-1.5 text-[11px] font-medium text-emerald-800 bg-emerald-50 border border-emerald-200 rounded hover:bg-emerald-100 disabled:opacity-50"
          >
            从白底图一键抠透明图（真 PNG）
          </button>
        )}

        {materialType === 'white_bg' && candidate && onPurifyWhite && (
          <button
            type="button"
            role="menuitem"
            data-testid={`mc-purify-white-${itemId}`}
            disabled={busy}
            onClick={() => {
              onClose()
              onPurifyWhite(candidate.candidate_id)
            }}
            className="w-full px-2.5 py-1.5 text-[11px] font-medium text-sky-800 bg-sky-50 border border-sky-200 rounded hover:bg-sky-100 disabled:opacity-50"
          >
            白底提纯（外围压平至纯白 #FFFFFF）
          </button>
        )}

        <button
          type="button"
          role="menuitem"
          disabled={busy}
          onClick={() => {
            onClose()
            onUploadLocal(materialType === 'scene' ? aspect : '1:1')
          }}
          className="w-full px-2.5 py-1 text-[11px] text-gray-800 bg-gray-50 border border-gray-200 rounded hover:bg-gray-100 disabled:opacity-50"
        >
          上传本地图片
        </button>
      </div>

      {candidate && (
        <div className="pt-1.5 border-t border-gray-100 flex flex-wrap gap-1.5">
          <button
            type="button"
            onClick={() => {
              onClose()
              onOpenReview(candidate)
            }}
            className="px-2 py-1 text-[10px] font-medium bg-purple-50 text-purple-700 rounded hover:bg-purple-100"
          >
            看大图/审核
          </button>
          {candidate.human_review?.decision !== 'approve' && (
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                onClose()
                onApprove(candidate)
              }}
              className="px-2 py-1 text-[10px] font-medium bg-emerald-600 text-white rounded hover:bg-emerald-700 disabled:opacity-50"
            >
              确认这张
            </button>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              onClose()
              onWithdraw(candidate)
            }}
            className="px-2 py-1 text-[10px] font-medium text-rose-700 hover:bg-rose-50 rounded disabled:opacity-50"
          >
            撤掉
          </button>
        </div>
      )}
    </div>
  )
}
