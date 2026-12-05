import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  buildReferenceInstruction,
  DEFAULT_REFERENCE_STRENGTHS,
  getReferenceStrengthTone,
  REFERENCE_STRENGTH_OPTIONS,
  REFERENCE_USAGE_OPTIONS,
  type ReferenceImageUsage,
  type ReferenceStrengths,
} from './referenceControl'
import type { ReferenceAsset } from './types'

export interface ReferenceControlPanelProps {
  references: ReferenceAsset[]
  strengths: ReferenceStrengths
  disabled?: boolean
  onChangeUsage: (refId: string, usage: ReferenceImageUsage) => void
  onRemoveReference: (refId: string) => void
  onChangeStrength: (key: keyof ReferenceStrengths, value: number) => void
  onResetStrengths?: () => void
  onPreviewReference?: (url: string, title?: string) => void
}

export function ReferenceControlPanel({
  references,
  strengths,
  disabled = false,
  onChangeUsage,
  onRemoveReference,
  onChangeStrength,
  onResetStrengths,
  onPreviewReference,
}: ReferenceControlPanelProps) {
  const { t } = useTranslation()
  const [showSliders, setShowSliders] = useState(true)
  const [showPromptPreview, setShowPromptPreview] = useState(false)

  if (references.length === 0) return null

  const activeUsages = new Set(references.map(r => r.usage))
  const instructionPreview = showPromptPreview
    ? buildReferenceInstruction(references, strengths)
    : ''

  return (
    <div
      data-testid="reference-control-panel"
      className="rounded-lg border border-indigo-200/80 bg-indigo-50/40 p-3 space-y-2.5"
    >
      {/* Attached reference strip */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-semibold text-gray-800">
          {t('freeStudio.refAttachedTitle', '已附带 {{count}} 张参考图（图生图模式）', {
            count: references.length,
          })}
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setShowSliders(v => !v)}
            className="text-[11px] font-medium text-indigo-700 hover:underline"
          >
            {showSliders
              ? t('freeStudio.hideSliders', '收起相似度滑杆')
              : t('freeStudio.showSliders', '展开相似度滑杆')}
          </button>
          <button
            type="button"
            onClick={() => setShowPromptPreview(v => !v)}
            className="text-[11px] text-gray-600 hover:text-gray-900 hover:underline"
          >
            {showPromptPreview
              ? t('freeStudio.hidePromptPreview', '隐藏参考指令')
              : t('freeStudio.showPromptPreview', '预览参考指令')}
          </button>
        </div>
      </div>

      <div className="flex flex-wrap gap-2.5">
        {references.map((ref, idx) => (
          <div
            key={ref.ref_id}
            data-testid={`ref-item-${ref.ref_id}`}
            className="relative w-24 rounded-lg border border-gray-200 bg-white p-1.5 shadow-xs"
          >
            <button
              type="button"
              onClick={() => onPreviewReference?.(ref.url, ref.name)}
              aria-label={t('freeStudio.previewRef', '预览参考图 {{name}}', { name: ref.name })}
              className="block h-16 w-full overflow-hidden rounded border border-gray-100 bg-gray-50"
            >
              <img
                src={ref.url}
                alt={ref.name || `参考图 ${idx + 1}`}
                className="h-full w-full object-cover"
              />
            </button>
            <button
              type="button"
              disabled={disabled}
              onClick={() => onRemoveReference(ref.ref_id)}
              aria-label={t('freeStudio.removeRef', '移除参考图 {{name}}', { name: ref.name })}
              className="absolute -right-1.5 -top-1.5 inline-flex size-5 items-center justify-center rounded-full border border-gray-300 bg-white text-[11px] text-gray-600 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-50"
            >
              ×
            </button>
            <select
              aria-label={t('freeStudio.refUsageLabel', '设置参考图 {{index}} 用途', {
                index: idx + 1,
              })}
              value={ref.usage}
              disabled={disabled}
              onChange={e => onChangeUsage(ref.ref_id, e.target.value as ReferenceImageUsage)}
              className="mt-1.5 w-full rounded border border-gray-300 bg-white px-1 py-0.5 text-[11px] font-medium text-gray-700 focus:border-indigo-500 focus:outline-none"
            >
              {REFERENCE_USAGE_OPTIONS.map(opt => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        ))}
      </div>

      {/* 6-axis similarity sliders */}
      {showSliders && (
        <div className="rounded-md border border-gray-200/80 bg-white p-2.5 space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium text-gray-600">
              {t(
                'freeStudio.strengthHint',
                '参考图控制强度（0 偏自由发挥 · 100 强贴近原图）',
              )}
            </span>
            {onResetStrengths && (
              <button
                type="button"
                disabled={disabled}
                onClick={() => {
                  if (onResetStrengths) {
                    onResetStrengths()
                  } else {
                    for (const opt of REFERENCE_STRENGTH_OPTIONS) {
                      onChangeStrength(opt.key, DEFAULT_REFERENCE_STRENGTHS[opt.key])
                    }
                  }
                }}
                className="text-[11px] text-gray-500 hover:text-indigo-600 disabled:opacity-50"
              >
                {t('freeStudio.resetStrengths', '恢复默认')}
              </button>
            )}
          </div>
          <div className="grid grid-cols-1 gap-x-4 gap-y-2 sm:grid-cols-2 lg:grid-cols-3">
            {REFERENCE_STRENGTH_OPTIONS.map(opt => {
              const value = strengths[opt.key]
              const inUse = activeUsages.has(opt.usage)
              return (
                <label
                  key={opt.key}
                  className={`block rounded-md border px-2 py-1.5 transition ${
                    inUse
                      ? 'border-indigo-300 bg-indigo-50/50'
                      : 'border-gray-100 bg-gray-50/50'
                  }`}
                >
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-medium text-gray-800">
                      {opt.label}
                      {inUse && (
                        <span className="ml-1 rounded bg-indigo-100 px-1 py-0.2 text-[10px] text-indigo-700">
                          {t('freeStudio.activeUsageBadge', '已选用')}
                        </span>
                      )}
                    </span>
                    <span className="font-mono font-semibold text-gray-900">{value}</span>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={100}
                    step={1}
                    disabled={disabled}
                    aria-label={opt.label}
                    value={value}
                    onChange={e => onChangeStrength(opt.key, Number(e.target.value))}
                    className="mt-1 h-1.5 w-full cursor-pointer accent-indigo-600"
                  />
                  <div className="mt-0.5 text-[10px] text-gray-500">
                    {getReferenceStrengthTone(value)}
                  </div>
                </label>
              )
            })}
          </div>
        </div>
      )}

      {showPromptPreview && instructionPreview && (
        <pre
          data-testid="reference-instruction-preview"
          className="max-h-40 overflow-y-auto whitespace-pre-wrap rounded border border-gray-200 bg-gray-900 p-2.5 text-[11px] leading-relaxed text-gray-100"
        >
          {instructionPreview}
        </pre>
      )}
    </div>
  )
}
