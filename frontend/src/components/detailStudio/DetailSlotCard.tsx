import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { DetailSizingContext } from './slotSizeCapabilities'
import type { DetailReference, DetailSlot } from './types'

export interface DetailSlotCardProps {
  slot: DetailSlot
  references: DetailReference[]
  sizing: DetailSizingContext
  defaultResolution: string
  sizeLockedBy?: string
  busy: boolean
  onSavePrompt: (slotId: string, prompt: string) => Promise<void>
  onChangeSlotSize: (slotId: string, resolution: string, aspect: string) => Promise<void>
  onChangeRefIndex: (slotId: string, refIndex: number) => Promise<void>
  onRefinePrompt: (slotId: string, feedback: string) => Promise<void>
  onGenerateOne: (slotId: string, prompt: string) => Promise<void>
  onAiReview: (slotId: string) => Promise<void>
  onOpenReviewModal: (slot: DetailSlot) => void
}

function StatusChip({ status }: { status: DetailSlot['status'] }) {
  const { t } = useTranslation()
  const styles: Record<DetailSlot['status'], string> = {
    idle: 'bg-gray-100 text-gray-700',
    generating: 'bg-sky-100 text-sky-800',
    succeeded: 'bg-emerald-100 text-emerald-800',
    failed: 'bg-rose-100 text-rose-800',
    stopped: 'bg-amber-100 text-amber-800',
  }
  const labels: Record<DetailSlot['status'], string> = {
    idle: t('detailStudio.slotStatus.idle', '待生成'),
    generating: t('detailStudio.slotStatus.generating', '生成中…'),
    succeeded: t('detailStudio.slotStatus.succeeded', '已生成'),
    failed: t('detailStudio.slotStatus.failed', '生成失败'),
    stopped: t('detailStudio.slotStatus.stopped', '已停止'),
  }
  return (
    <span className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${styles[status]}`}>
      {labels[status]}
    </span>
  )
}

export function DetailSlotCard({
  slot,
  references,
  sizing,
  defaultResolution,
  sizeLockedBy,
  busy,
  onSavePrompt,
  onChangeSlotSize,
  onChangeRefIndex,
  onRefinePrompt,
  onGenerateOne,
  onAiReview,
  onOpenReviewModal,
}: DetailSlotCardProps) {
  const { t } = useTranslation()
  const [draftPrompt, setDraftPrompt] = useState(slot.prompt)
  const [syncedPrompt, setSyncedPrompt] = useState(slot.prompt)
  const [refineFeedback, setRefineFeedback] = useState('')
  const [showRefineInput, setShowRefineInput] = useState(false)

  if (slot.prompt !== syncedPrompt) {
    setSyncedPrompt(slot.prompt)
    setDraftPrompt(slot.prompt)
  }

  const promptDirty = draftPrompt.trim() !== slot.prompt.trim()
  const aiVerdict = slot.ai_review?.verdict
  const humanDecision = slot.human_review?.decision
  const slotBusy = busy || slot.status === 'generating'
  const clamped = sizing.clamp(slot.resolution || defaultResolution, slot.aspect_ratio)
  const aspectOptions = sizing.getAspectOptions(clamped.resolution)
  const singleRes = sizing.resolutions.length <= 1
  const modelBlocked = aspectOptions.length === 0
  const sizeDisabled = slotBusy || modelBlocked || Boolean(sizeLockedBy)

  return (
    <div
      data-testid={`detail-slot-card-${slot.slot_id}`}
      className="rounded-xl border border-gray-200 bg-white p-3.5 shadow-xs space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 flex flex-wrap items-center gap-2">
          <span className="px-2 py-0.5 rounded bg-indigo-600 text-white text-[11px] font-semibold">
            {String(slot.index).padStart(2, '0')} · {slot.stage_name}
          </span>
          <span className="text-xs font-semibold text-gray-900 truncate">
            {slot.title}
          </span>
          {slot.is_custom && (
            <span className="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800 text-[10px]">
              {t('detailStudio.customTemplate', '已自定义模板')}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5 flex-wrap">
          <StatusChip status={slot.status} />
          {aiVerdict && (
            <span
              className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${
                aiVerdict === 'pass'
                  ? 'bg-green-100 text-green-800'
                  : aiVerdict === 'reject'
                    ? 'bg-rose-100 text-rose-800'
                    : 'bg-purple-100 text-purple-800'
              }`}
            >
              {aiVerdict === 'pass'
                ? t('detailStudio.aiPass', 'AI 审核通过')
                : aiVerdict === 'reject'
                  ? t('detailStudio.aiReject', 'AI 驳回')
                  : t('detailStudio.aiHuman', 'AI 建议人工核对')}
            </span>
          )}
          {humanDecision && (
            <span
              className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${
                humanDecision === 'approve'
                  ? 'bg-emerald-600 text-white'
                  : 'bg-rose-600 text-white'
              }`}
            >
              {humanDecision === 'approve'
                ? t('detailStudio.humanApproved', '人工已确认')
                : t('detailStudio.humanRejected', '人工已退回')}
            </span>
          )}
        </div>
      </div>

      <p className="text-[11px] text-gray-500">{slot.desc}</p>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-3 items-start">
        <div className="lg:col-span-8 space-y-2">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs">
            <label className="space-y-1">
              <span className="text-[11px] text-gray-600">
                {t('detailStudio.slotAspect', '切片尺寸')}
              </span>
              <select
                aria-label={`${slot.stage_name}尺寸`}
                data-testid={`detail-slot-aspect-${slot.slot_id}`}
                value={clamped.aspect_ratio}
                disabled={sizeDisabled}
                aria-describedby={sizeLockedBy}
                onChange={e =>
                  void onChangeSlotSize(slot.slot_id, clamped.resolution, e.target.value)
                }
                className="w-full px-2 py-1 border border-gray-300 rounded-md bg-white text-xs disabled:opacity-50"
              >
                {aspectOptions.map(opt => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-gray-600">
                {t('detailStudio.slotResolution', '分辨率')}
              </span>
              <select
                aria-label={`${slot.stage_name}分辨率`}
                data-testid={`detail-slot-resolution-${slot.slot_id}`}
                value={clamped.resolution}
                disabled={sizeDisabled || singleRes}
                aria-describedby={sizeLockedBy}
                onChange={e => {
                  const next = sizing.clamp(e.target.value, clamped.aspect_ratio)
                  void onChangeSlotSize(slot.slot_id, next.resolution, next.aspect_ratio)
                }}
                className="w-full px-2 py-1 border border-gray-300 rounded-md bg-white text-xs disabled:bg-gray-100 disabled:opacity-60"
              >
                {sizing.resolutions.map(opt => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-gray-600">
                {t('detailStudio.slotRef', '主参考商品图')}
              </span>
              <select
                aria-label={`${slot.stage_name}参考图`}
                value={slot.ref_image_index}
                disabled={slotBusy || references.length === 0}
                onChange={e => void onChangeRefIndex(slot.slot_id, Number(e.target.value))}
                className="w-full px-2 py-1 border border-gray-300 rounded-md bg-white text-xs disabled:opacity-50"
              >
                {references.length === 0 ? (
                  <option value={0}>
                    {t('detailStudio.noRefOption', '请先上传参考图')}
                  </option>
                ) : (
                  references.map((r, idx) => (
                    <option key={r.ref_id} value={idx}>
                      #{idx + 1} · {r.filename}
                    </option>
                  ))
                )}
              </select>
            </label>
          </div>

          <div className="space-y-1">
            <div className="flex items-center justify-between gap-2">
              <label
                htmlFor={`prompt-${slot.slot_id}`}
                className="text-[11px] font-medium text-gray-700"
              >
                {t('detailStudio.slotPromptLabel', '生图提示词')}
              </label>
              <div className="flex items-center gap-1.5">
                {promptDirty && (
                  <button
                    type="button"
                    disabled={slotBusy}
                    onClick={() => void onSavePrompt(slot.slot_id, draftPrompt)}
                    className="px-2 py-0.5 text-[11px] rounded border border-indigo-300 bg-indigo-50 text-indigo-700 hover:bg-indigo-100"
                  >
                    {t('detailStudio.savePrompt', '保存修改')}
                  </button>
                )}
                <button
                  type="button"
                  disabled={slotBusy || references.length === 0}
                  onClick={() => setShowRefineInput(v => !v)}
                  className="px-2 py-0.5 text-[11px] rounded border border-gray-200 bg-gray-50 text-gray-700 hover:bg-gray-100 disabled:opacity-50"
                >
                  {t('detailStudio.refinePromptBtn', 'AI 润色提示词')}
                </button>
              </div>
            </div>
            <textarea
              id={`prompt-${slot.slot_id}`}
              rows={3}
              value={draftPrompt}
              disabled={slotBusy}
              onChange={e => setDraftPrompt(e.target.value)}
              onBlur={() => {
                if (promptDirty) void onSavePrompt(slot.slot_id, draftPrompt)
              }}
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md text-xs text-gray-800 bg-white focus:border-indigo-400 focus:outline-none"
            />
          </div>

          {showRefineInput && (
            <div className="flex items-center gap-2 bg-indigo-50/60 border border-indigo-100 rounded-lg p-2">
              <input
                type="text"
                value={refineFeedback}
                onChange={e => setRefineFeedback(e.target.value)}
                placeholder={t(
                  'detailStudio.refinePlaceholder',
                  '输入修改意见（如：顶部留白再大一点、突出材质纹理）',
                )}
                className="flex-1 px-2 py-1 border border-gray-300 rounded bg-white text-xs"
              />
              <button
                type="button"
                disabled={slotBusy}
                onClick={async () => {
                  await onRefinePrompt(slot.slot_id, refineFeedback)
                  setShowRefineInput(false)
                  setRefineFeedback('')
                }}
                className="px-2.5 py-1 text-xs font-medium rounded bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                {t('detailStudio.applyRefine', '生成优化')}
              </button>
            </div>
          )}

          {slot.error_message && (
            <p className="text-[11px] text-rose-700 bg-rose-50 border border-rose-200 rounded px-2 py-1">
              {slot.error_message}
            </p>
          )}

          {slot.ai_review && slot.ai_review.reasons.length > 0 && (
            <p className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1">
              {t('detailStudio.aiReasonPrefix', 'AI 审核说明：')}
              {slot.ai_review.reasons.join('；')}
            </p>
          )}

          <div className="flex flex-wrap items-center gap-2 pt-0.5">
            <button
              type="button"
              data-testid={`detail-generate-${slot.slot_id}`}
              disabled={slotBusy || references.length === 0 || modelBlocked}
              onClick={() => void onGenerateOne(slot.slot_id, draftPrompt)}
              className="px-3 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              {slot.status === 'generating'
                ? t('detailStudio.generatingOne', '正在生成…')
                : slot.image_url
                  ? t('detailStudio.regenerateOne', '重新生成本图')
                  : t('detailStudio.generateOne', '生成本图')}
            </button>
            {slot.image_url && (
              <>
                <button
                  type="button"
                  data-testid={`detail-review-btn-${slot.slot_id}`}
                  onClick={() => onOpenReviewModal(slot)}
                  className="px-3 py-1.5 text-xs font-medium rounded-lg border border-indigo-200 bg-indigo-50 text-indigo-700 hover:bg-indigo-100"
                >
                  {t('detailStudio.openReview', '大图检查与确认')}
                </button>
                <button
                  type="button"
                  disabled={slotBusy}
                  onClick={() => void onAiReview(slot.slot_id)}
                  className="px-2.5 py-1.5 text-xs rounded-lg border border-gray-200 bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
                >
                  {t('detailStudio.rerunAiReview', '重新 AI 审核')}
                </button>
                {slot.download_url && (
                  <a
                    href={slot.download_url}
                    download
                    className="px-2.5 py-1.5 text-xs rounded-lg border border-blue-200 bg-blue-50 text-blue-700 hover:bg-blue-100"
                  >
                    {t('detailStudio.downloadSingle', '下载单张')}
                  </a>
                )}
              </>
            )}
          </div>
        </div>

        <div className="lg:col-span-4 space-y-1.5">
          <div className="aspect-[3/4] max-h-64 w-full rounded-lg border border-gray-200 bg-gray-50 flex items-center justify-center overflow-hidden">
            {slot.image_url ? (
              <button
                type="button"
                onClick={() => onOpenReviewModal(slot)}
                className="w-full h-full flex items-center justify-center cursor-zoom-in"
                title={t('detailStudio.clickToInspect', '点击查看大图与审核详情')}
              >
                <img
                  src={slot.image_url}
                  alt={slot.title}
                  className="w-full h-full object-contain"
                />
              </button>
            ) : (
              <div className="text-center px-3 text-[11px] text-gray-400">
                <div>{slot.stage_name}</div>
                <div className="mt-1">
                  {t('detailStudio.emptyPreviewHint', '尚未生成详情切片')}
                </div>
              </div>
            )}
          </div>
          {slot.width && slot.height && (
            <div className="text-[11px] text-gray-500 flex items-center justify-between">
              <span>
                {slot.width}×{slot.height} px
                {slot.raw_width && slot.raw_height && slot.raw_width !== slot.width
                  ? `（原图 ${slot.raw_width}×${slot.raw_height}）`
                  : ''}
              </span>
              {slot.size_bytes ? (
                <span>{Math.round(slot.size_bytes / 1024)} KB</span>
              ) : null}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
