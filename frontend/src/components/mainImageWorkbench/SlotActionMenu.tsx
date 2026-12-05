import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { MAIN_34_REJECT_SUGGESTIONS, RejectSuggestionChips } from './rejectSuggestions'
import type { ResolvedSlot } from './statusConfig'

export interface SlotActionMenuProps {
  slot: ResolvedSlot
  hasImage: boolean
  isDone: boolean
  busy: boolean
  isSlotBusy: boolean
  canUpload: boolean
  canGenerate: boolean
  canWithdraw: boolean
  canApprove: boolean
  canOverrideAiReject?: boolean
  canReject: boolean
  editHint?: string
  /** 1-based source slots this item could borrow when its own is missing. */
  borrowSourceOptions?: number[]
  onUploadLocal: () => void
  onChooseLibrary?: () => void
  onGenerateFromSource: () => void
  onGenerateFromBorrowed?: (sourceSlot: number) => void
  onGenerateFromReferences?: (referenceSlots: number[]) => void
  onViewLarge: () => void
  onReplaceImage: () => void
  onWithdraw: () => void
  onApprove: () => void
  onOverrideAiReject?: () => void
  /** Called with the note; empty string when none was typed. */
  onReject: (note: string) => void
  onRedoSlot: () => void
  onRedoWithFeedback?: (feedback: string) => void
}

export function SlotActionMenu({
  slot,
  hasImage,
  isDone,
  busy,
  isSlotBusy,
  canUpload,
  canGenerate,
  canWithdraw,
  canApprove,
  canOverrideAiReject = false,
  canReject,
  editHint,
  borrowSourceOptions,
  onUploadLocal,
  onChooseLibrary,
  onGenerateFromSource,
  onGenerateFromBorrowed,
  onGenerateFromReferences,
  onViewLarge,
  onReplaceImage,
  onWithdraw,
  onApprove,
  onOverrideAiReject,
  onReject,
  onRedoSlot,
  onRedoWithFeedback,
}: SlotActionMenuProps) {
  const { t } = useTranslation()
  const [borrowPick, setBorrowPick] = useState<string | null>(null)
  const [multiRefs, setMultiRefs] = useState<number[]>(() => borrowSourceOptions ?? [])
  const [rejectNote, setRejectNote] = useState<string | null>(null)
  const [feedbackNote, setFeedbackNote] = useState<string | null>(null)
  const alignRight = slot.slotIndex >= 4

  const toggleMultiRef = (n: number) => {
    setMultiRefs(prev => {
      const next = prev.includes(n) ? prev.filter(x => x !== n) : [...prev, n]
      return next.sort((a, b) => a - b)
    })
  }

  return (
    <div
      role="menu"
      data-testid={`slot-menu-${slot.slotIndex}`}
      className={`absolute top-full mt-1 z-30 ${
        rejectNote !== null || feedbackNote !== null
          ? 'min-w-[240px] max-w-[280px]'
          : 'min-w-[144px]'
      } rounded-lg bg-white border border-gray-200 shadow-lg py-1 text-left ${
        alignRight ? 'right-0' : 'left-0'
      }`}
    >
      {editHint && <p className="whitespace-normal px-2.5 py-1.5 text-[11px] text-amber-800">{editHint}</p>}
      {!hasImage ? (
        <>
          <button
            type="button"
            role="menuitem"
            data-testid={`slot-menu-upload-${slot.slotIndex}`}
            disabled={busy || isSlotBusy || !canUpload}
            onClick={onUploadLocal}
            className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed text-left block whitespace-nowrap"
          >
            {t('mainImageWorkbench.slotUpload.uploadLocalImage', '上传本地图片')}
          </button>
          {!slot.sourceUrl && borrowSourceOptions && borrowSourceOptions.length > 0 && onGenerateFromBorrowed ? (
            // This slot has no 1:1 of its own. Rather than a dead button,
            // let the seller name which original to borrow as the reference.
            <div className="px-2.5 py-1.5">
              <label className="block text-[10px] text-gray-500 mb-1">
                {t('mainImageWorkbench.slotUpload.borrowLabel', {
                  index: slot.slotIndex,
                  defaultValue: `第 ${slot.slotIndex} 格无原图，借第几张做参考：`,
                })}
              </label>
              <div className="flex items-center gap-1">
                <select
                  data-testid={`slot-menu-borrow-select-${slot.slotIndex}`}
                  value={borrowPick ?? String(borrowSourceOptions[0])}
                  onChange={e => setBorrowPick(e.target.value)}
                  className="flex-1 px-1 py-px text-[11px] border border-gray-300 rounded bg-white text-gray-800"
                >
                  {borrowSourceOptions.map(n => (
                    <option key={n} value={String(n)}>
                      {t('mainImageWorkbench.slotUpload.borrowOption', {
                        index: n,
                        defaultValue: `第 ${n} 张原图`,
                      })}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  role="menuitem"
                  data-testid={`slot-menu-borrow-${slot.slotIndex}`}
                  disabled={busy || isSlotBusy || !canGenerate}
                  onClick={() =>
                    onGenerateFromBorrowed(
                      Number(borrowPick ?? borrowSourceOptions[0]),
                    )
                  }
                  className="px-2 py-1 text-[11px] text-white bg-indigo-600 rounded hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed whitespace-nowrap"
                >
                  {t('mainImageWorkbench.slotUpload.borrowGenerate', '生成')}
                </button>
              </div>
              {borrowSourceOptions.length > 1 && onGenerateFromReferences && (
                <div className="mt-1.5 pt-1.5 border-t border-gray-100">
                  <div className="text-[10px] text-gray-500 mb-1">
                    {t('mainImageWorkbench.slotUpload.multiRefLabel', '或多图一起参考：')}
                  </div>
                  <div className="flex flex-wrap gap-1 mb-1">
                    {borrowSourceOptions.map(n => (
                      <label key={n} className="inline-flex items-center gap-0.5 text-[10px] text-gray-700 cursor-pointer">
                        <input
                          type="checkbox"
                          data-testid={`slot-menu-multiref-opt-${slot.slotIndex}-${n}`}
                          checked={multiRefs.includes(n)}
                          onChange={() => toggleMultiRef(n)}
                          className="rounded border-gray-300"
                        />
                        #{n}
                      </label>
                    ))}
                  </div>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid={`slot-menu-multiref-${slot.slotIndex}`}
                    disabled={busy || isSlotBusy || !canGenerate || multiRefs.length === 0}
                    onClick={() => onGenerateFromReferences(multiRefs)}
                    className="w-full px-2 py-1 text-[10px] text-indigo-700 bg-indigo-50 border border-indigo-200 rounded hover:bg-indigo-100 disabled:opacity-40 disabled:cursor-not-allowed whitespace-nowrap"
                  >
                    {t('mainImageWorkbench.slotUpload.multiRefGenerate', '多图参考生成 3:4')}
                  </button>
                </div>
              )}
            </div>
          ) : (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-menu-generate-${slot.slotIndex}`}
              disabled={busy || isSlotBusy || !slot.sourceUrl || !canGenerate}
              title={
                !slot.sourceUrl
                  ? t('mainImageWorkbench.slotUpload.generateNoSourceHint', {
                      index: slot.slotIndex,
                      defaultValue: `第 ${slot.slotIndex} 格暂无 1:1 原图`,
                    })
                  : undefined
              }
              onClick={onGenerateFromSource}
              className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.slotUpload.generateFromSource', {
                index: slot.slotIndex,
                defaultValue: `用第 ${slot.slotIndex} 张原图生成`,
              })}
            </button>
          )}
        </>
      ) : (
        <>
          <button
            type="button"
            role="menuitem"
            data-testid={`slot-action-lightbox-${slot.slotIndex}`}
            onClick={onViewLarge}
            className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 text-left block whitespace-nowrap"
          >
            {t('mainImageWorkbench.slotUpload.viewLarge', '看大图')}
          </button>
          <button
            type="button"
            role="menuitem"
            data-testid={`slot-action-replace-${slot.slotIndex}`}
            disabled={busy || isSlotBusy || !canUpload}
            onClick={onReplaceImage}
            className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50 text-left block whitespace-nowrap"
          >
            {t('mainImageWorkbench.slotUpload.replaceImage', '换一张')}
          </button>
          {canWithdraw && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-withdraw-${slot.slotIndex}`}
              disabled={busy || isSlotBusy}
              onClick={onWithdraw}
              className="w-full px-2.5 py-1.5 text-[11px] text-rose-700 hover:bg-rose-50 disabled:opacity-50 text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.slotUpload.withdrawSlot', '撤掉这一格')}
            </button>
          )}
          {slot.state === 'candidate' && slot.candidate && !isDone && (
            <div className="my-1 border-t border-gray-100" />
          )}
          {canOverrideAiReject && onOverrideAiReject && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-override-${slot.slotIndex}`}
              disabled={busy || isSlotBusy}
              onClick={onOverrideAiReject}
              className="w-full px-2.5 py-1.5 text-[11px] font-semibold text-emerald-800 bg-emerald-50 hover:bg-emerald-100 disabled:opacity-50 text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.humanReview.overrideAiReject', '人工放行（忽略 AI 驳回）')}
            </button>
          )}
          {canApprove && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-approve-${slot.slotIndex}`}
              disabled={busy || isSlotBusy}
              onClick={onApprove}
              className="w-full px-2.5 py-1.5 text-[11px] font-medium text-emerald-700 hover:bg-emerald-50 disabled:opacity-50 text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.slotUpload.confirmThisSlot', '确认这张')}
            </button>
          )}
          {canReject && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-reject-${slot.slotIndex}`}
              disabled={busy || isSlotBusy}
              onClick={() => {
                if (rejectNote === null) {
                  setFeedbackNote(null)
                  // First click opens the note field instead of submitting
                  // blind: the note is what 按意见重生成 later relies on.
                  setRejectNote('')
                  return
                }
                onReject(rejectNote)
              }}
              className="w-full px-2.5 py-1.5 text-[11px] text-rose-700 hover:bg-rose-50 disabled:opacity-50 text-left block whitespace-nowrap"
            >
              {rejectNote === null
                ? t('mainImageWorkbench.slotUpload.rejectAndRedo', '退回重做')
                : t('mainImageWorkbench.slotUpload.confirmReject', '确认退回')}
            </button>
          )}
          {rejectNote !== null && (
            <div className="px-2.5 pb-1.5 space-y-1.5">
              <RejectSuggestionChips
                suggestions={MAIN_34_REJECT_SUGGESTIONS}
                value={rejectNote}
                onChange={setRejectNote}
                testIdPrefix={`slot-reject-chip-${slot.slotIndex}`}
                compact
              />
              <input
                type="text"
                data-testid={`slot-reject-note-${slot.slotIndex}`}
                value={rejectNote}
                onChange={e => setRejectNote(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    onReject(rejectNote)
                  }
                }}
                placeholder={t('mainImageWorkbench.slotUpload.rejectNotePlaceholder', '退回原因（按意见重生成会用到）')}
                className="w-full px-2 py-1 text-[11px] border border-gray-300 rounded focus:outline-none focus:ring-1 focus:ring-rose-400"
              />
            </div>
          )}
          {slot.state === 'candidate' && canGenerate && !isDone && (
            <>
              <button
                type="button"
                role="menuitem"
                data-testid={`slot-action-retry-${slot.slotIndex}`}
                disabled={busy || isSlotBusy || !(slot.sourceUrl || slot.referenceSlotIndex)}
                onClick={onRedoSlot}
                className="w-full px-2.5 py-1.5 text-[11px] text-amber-800 hover:bg-amber-50 disabled:opacity-40 text-left block whitespace-nowrap"
              >
                {t('mainImageWorkbench.slotUpload.redoThisSlot', '重做这一格')}
              </button>
              {onRedoWithFeedback && (
                <>
                  <button
                    type="button"
                    role="menuitem"
                    data-testid={`slot-action-feedback-retry-${slot.slotIndex}`}
                    disabled={busy || isSlotBusy || !(slot.sourceUrl || slot.referenceSlotIndex)}
                    onClick={() => {
                      if (feedbackNote === null) {
                        setRejectNote(null)
                        const autoRejectReason =
                          slot.aiVerdict && slot.aiVerdict !== 'pass'
                            ? slot.aiReasons.join('；')
                            : ''
                        setFeedbackNote(slot.humanNote || autoRejectReason || '')
                        return
                      }
                      onRedoWithFeedback(feedbackNote)
                    }}
                    className="w-full px-2.5 py-1.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-50 disabled:opacity-40 text-left block whitespace-nowrap"
                  >
                    {feedbackNote === null
                      ? t('mainImageWorkbench.slotUpload.redoWithFeedback', '按意见改提示词重做')
                      : t('mainImageWorkbench.slotUpload.submitFeedbackRedo', '确认按意见重做')}
                  </button>
                  {feedbackNote !== null && (
                    <div className="px-2.5 pb-1.5 space-y-1.5">
                      <RejectSuggestionChips
                        suggestions={MAIN_34_REJECT_SUGGESTIONS}
                        value={feedbackNote}
                        onChange={setFeedbackNote}
                        testIdPrefix={`slot-feedback-chip-${slot.slotIndex}`}
                        compact
                      />
                      <input
                        type="text"
                        data-testid={`slot-feedback-note-${slot.slotIndex}`}
                        value={feedbackNote}
                        onChange={e => setFeedbackNote(e.target.value)}
                        onKeyDown={e => {
                          if (e.key === 'Enter') {
                            e.preventDefault()
                            onRedoWithFeedback(feedbackNote)
                          }
                        }}
                        placeholder={t('mainImageWorkbench.slotUpload.feedbackPlaceholder', '输入改图要求，AI 会自动改写提示词重画')}
                        className="w-full px-2 py-1 text-[11px] border border-indigo-300 rounded focus:outline-none focus:ring-1 focus:ring-indigo-500"
                      />
                    </div>
                  )}
                </>
              )}
            </>
          )}
        </>
      )}
      {onChooseLibrary && (
        <button
          type="button"
          role="menuitem"
          aria-haspopup="dialog"
          disabled={busy || isSlotBusy || !canUpload}
          onClick={onChooseLibrary}
          className="block w-full whitespace-nowrap px-2.5 py-1.5 text-left text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50"
        >
          {t('mainImageWorkbench.slotLibrary.open', '从图库选成图')}
        </button>
      )}
    </div>
  )
}
