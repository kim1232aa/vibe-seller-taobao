import { useRef, useState, type ClipboardEvent, type DragEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { PromptLibraryPicker } from './PromptLibraryPicker'
import { ReferenceControlPanel } from './ReferenceControlPanel'
import type { ReferenceImageUsage, ReferenceStrengths } from './referenceControl'
import type { ModelSizingSummary } from './sizeCapabilities'
import type { FreeStudioMode, FreeStudioModelsResponse, PromptLibraryItem, ReferenceAsset } from './types'

const COUNT_CHOICES = Array.from({ length: 20 }, (_, i) => i + 1)

export interface FreeStudioComposerProps {
  mode: FreeStudioMode
  prompt: string
  promptTemplate: PromptLibraryItem | null
  model: string
  outputSize: string
  aspectRatio: string
  count: number
  references: ReferenceAsset[]
  referenceStrengths: ReferenceStrengths
  modelsInfo: FreeStudioModelsResponse | null
  modelsLoading: boolean
  sizing: ModelSizingSummary
  submitting: boolean
  uploadingRefs: boolean
  onModeChange: (mode: FreeStudioMode) => void
  onPromptChange: (value: string) => void
  onSelectPromptTemplate: (item: PromptLibraryItem | null, fillPrompt: boolean) => void
  onModelChange: (modelId: string) => void
  onOutputSizeChange: (size: string) => void
  onAspectRatioChange: (aspect: string) => void
  onCountChange: (count: number) => void
  onUploadFiles: (files: File[]) => Promise<void> | void
  onRefreshModels: () => void
  onChangeRefUsage: (refId: string, usage: ReferenceImageUsage) => void
  onRemoveRef: (refId: string) => void
  onClearAllRefs: () => void
  onChangeStrength: (key: keyof ReferenceStrengths, value: number) => void
  onResetStrengths: () => void
  onPreviewImage: (url: string, title?: string) => void
  onSubmit: () => Promise<void> | void
}

function isImageFile(file: File): boolean {
  return String(file.type || '').toLowerCase().startsWith('image/')
}

export function FreeStudioComposer({
  mode,
  prompt,
  promptTemplate,
  model,
  outputSize,
  aspectRatio,
  count,
  references,
  referenceStrengths,
  modelsInfo,
  modelsLoading,
  sizing,
  submitting,
  uploadingRefs,
  onModeChange,
  onPromptChange,
  onSelectPromptTemplate,
  onModelChange,
  onOutputSizeChange,
  onAspectRatioChange,
  onCountChange,
  onUploadFiles,
  onRefreshModels,
  onChangeRefUsage,
  onRemoveRef,
  onClearAllRefs,
  onChangeStrength,
  onResetStrengths,
  onPreviewImage,
  onSubmit,
}: FreeStudioComposerProps) {
  const { t } = useTranslation()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [dragging, setDragging] = useState(false)

  const aspectOptions = sizing.getAspectOptions(outputSize)
  const modelBlocked = sizing.isVideo || sizing.unsupportedModelTier
  const gatewayBlocked = Boolean(modelsInfo && !modelsInfo.gateway_ready)
  const editMissingRefs = mode === 'edit' && references.length === 0
  const canSubmit =
    !submitting &&
    !uploadingRefs &&
    !modelBlocked &&
    !gatewayBlocked &&
    !editMissingRefs &&
    Boolean(prompt.trim())

  const handlePaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(e.clipboardData?.files ?? []).filter(isImageFile)
    if (files.length === 0) return
    e.preventDefault()
    void onUploadFiles(files)
  }

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    setDragging(false)
    const files = Array.from(e.dataTransfer?.files ?? []).filter(isImageFile)
    if (files.length === 0) return
    e.preventDefault()
    void onUploadFiles(files)
  }

  const generationModels = modelsInfo?.generation_models ?? []
  const modelLabels = modelsInfo?.model_labels ?? {}

  return (
    <div
      onDragOver={e => {
        if (Array.from(e.dataTransfer?.types ?? []).includes('Files')) {
          e.preventDefault()
          setDragging(true)
        }
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={handleDrop}
      className={`rounded-xl border bg-white p-3.5 shadow-sm transition space-y-3 ${
        dragging ? 'border-indigo-500 ring-2 ring-indigo-200' : 'border-gray-200'
      }`}
    >
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        multiple
        className="hidden"
        onChange={e => {
          const files = Array.from(e.currentTarget.files ?? [])
          e.currentTarget.value = ''
          if (files.length > 0) void onUploadFiles(files)
        }}
      />

      {/* Mode bar + Model picker */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="inline-flex rounded-lg border border-gray-200 bg-gray-100 p-0.5">
          <button
            type="button"
            onClick={() => onModeChange('generate')}
            disabled={references.length > 0}
            title={
              references.length > 0
                ? t('freeStudio.clearRefsToGenerate', '请先移除参考图再切回文生图')
                : undefined
            }
            className={`rounded-md px-3 py-1 text-xs font-medium transition ${
              mode === 'generate'
                ? 'bg-white text-gray-900 shadow-xs'
                : 'text-gray-600 hover:text-gray-900 disabled:opacity-50'
            }`}
          >
            {t('freeStudio.modeGenerate', '文生图')}
          </button>
          <button
            type="button"
            onClick={() => onModeChange('edit')}
            className={`rounded-md px-3 py-1 text-xs font-medium transition ${
              mode === 'edit'
                ? 'bg-white text-indigo-700 shadow-xs'
                : 'text-gray-600 hover:text-gray-900'
            }`}
          >
            {t('freeStudio.modeEdit', '图生图')}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-1.5 text-xs text-gray-600">
            <span>{t('freeStudio.modelLabel', '模型')}</span>
            <select
              aria-label={t('freeStudio.modelSelect', '生图模型')}
              value={model}
              onChange={e => onModelChange(e.target.value)}
              className="max-w-[260px] rounded-md border border-gray-300 bg-white px-2.5 py-1 text-xs font-medium text-gray-800 focus:border-indigo-500 focus:outline-none"
            >
              {generationModels.length === 0 ? (
                <option value="">{t('freeStudio.noModels', '暂无可用模型')}</option>
              ) : (
                generationModels.map(mid => {
                  const cap = modelsInfo?.model_capabilities[mid]
                  const label = modelLabels[mid] || mid
                  return (
                    <option key={mid} value={mid} disabled={Boolean(cap?.is_video)}>
                      {cap?.is_video ? `${label} [视频不可用]` : label}
                    </option>
                  )
                })
              )}
            </select>
          </label>
          <button
            type="button"
            disabled={modelsLoading}
            onClick={onRefreshModels}
            className="rounded-md border border-gray-300 bg-white px-2.5 py-1 text-xs text-gray-700 hover:bg-gray-50 disabled:opacity-50"
          >
            {modelsLoading
              ? t('freeStudio.refreshingModels', '刷新中…')
              : t('freeStudio.refreshModels', '刷新模型')}
          </button>
        </div>
      </div>

      {/* Reference controls when references attached OR in edit mode */}
      {references.length > 0 ? (
        <div className="space-y-1.5">
          <ReferenceControlPanel
            references={references}
            strengths={referenceStrengths}
            disabled={submitting}
            onChangeUsage={onChangeRefUsage}
            onRemoveReference={onRemoveRef}
            onChangeStrength={onChangeStrength}
            onResetStrengths={onResetStrengths}
            onPreviewReference={onPreviewImage}
          />
          <div className="flex justify-end">
            <button
              type="button"
              onClick={onClearAllRefs}
              className="text-[11px] text-gray-500 hover:text-rose-600"
            >
              {t('freeStudio.clearRefsBtn', '清空全部参考图（切回文生图）')}
            </button>
          </div>
        </div>
      ) : mode === 'edit' ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed border-indigo-300 bg-indigo-50/40 px-3 py-2.5 text-xs text-indigo-900">
          <span>
            {t(
              'freeStudio.editEmptyHint',
              '图生图模式需要至少 1 张参考图：可点击上传、直接粘贴或拖拽图片到这里。',
            )}
          </span>
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            className="rounded-md bg-indigo-600 px-3 py-1 text-xs font-medium text-white hover:bg-indigo-700"
          >
            {t('freeStudio.uploadRefNow', '选择参考图')}
          </button>
        </div>
      ) : null}

      {/* Warnings for video / unsupported model / unconfigured gateway */}
      {modelBlocked && (
        <div role="alert" className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
          {sizing.isVideo
            ? t('freeStudio.videoModelBlocked', '当前选中模型为视频模型，不支持图片生成，请更换生图模型。')
            : t('freeStudio.unsupportedTierBlocked', '当前模型档位不在规格表内，请更换模型。')}
        </div>
      )}

      <PromptLibraryPicker
        prompt={prompt}
        selected={promptTemplate}
        disabled={submitting}
        onSelect={onSelectPromptTemplate}
      />
      {/* Prompt textarea */}
      <textarea
        value={prompt}
        onChange={e => onPromptChange(e.target.value)}
        onPaste={handlePaste}
        onKeyDown={e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault()
            if (canSubmit) void onSubmit()
          }
        }}
        rows={3}
        placeholder={
          mode === 'edit'
            ? t('freeStudio.editPlaceholder', '描述你希望如何基于参考图修改或创作（Enter 提交，Shift+Enter 换行）')
            : t('freeStudio.genPlaceholder', '输入你想要生成的画面描述，也可直接粘贴参考图（Enter 提交，Shift+Enter 换行）')
        }
        className="w-full resize-y rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900 placeholder:text-gray-400 focus:border-indigo-500 focus:outline-none"
      />

      {/* Bottom controls: Upload ref + 1k/2k/4k + aspect + count (1-20) + Submit */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={uploadingRefs || submitting}
            onClick={() => fileInputRef.current?.click()}
            className="rounded-lg border border-gray-300 bg-gray-50 px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-100 disabled:opacity-50"
          >
            {uploadingRefs
              ? t('freeStudio.uploading', '上传中…')
              : references.length > 0
                ? t('freeStudio.addRef', '+ 添加参考图')
                : t('freeStudio.uploadRef', '+ 上传参考图')}
          </button>

          {/* 1k / 2k / 4k (filtered strictly by modelImageSizes) */}
          <div className="flex items-center gap-1" role="group" aria-label={t('freeStudio.sizeGroup', '输出分辨率')}>
            <span className="text-xs text-gray-500 mr-0.5">
              {t('freeStudio.resolutionLabel', '清晰度')}
            </span>
            {sizing.resolutions.map(opt => {
              const active = opt.value === outputSize
              return (
                <button
                  key={opt.value}
                  type="button"
                  disabled={!opt.enabled || submitting}
                  title={opt.reason}
                  onClick={() => onOutputSizeChange(opt.value)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${
                    active
                      ? 'bg-indigo-600 text-white'
                      : opt.enabled
                        ? 'border border-gray-300 bg-white text-gray-700 hover:bg-gray-50'
                        : 'cursor-not-allowed border border-gray-200 bg-gray-100 text-gray-400 line-through'
                  }`}
                >
                  {opt.label}
                </button>
              )
            })}
          </div>

          {/* Aspect ratio (filtered strictly by model + outputSize) */}
          <label className="flex items-center gap-1 text-xs text-gray-600">
            <span>{t('freeStudio.aspectLabel', '比例')}</span>
            <select
              aria-label={t('freeStudio.aspectSelect', '画面比例')}
              value={aspectRatio}
              disabled={modelBlocked || submitting}
              onChange={e => onAspectRatioChange(e.target.value)}
              className="rounded-md border border-gray-300 bg-white px-2 py-1 text-xs font-medium text-gray-800 focus:border-indigo-500 focus:outline-none disabled:bg-gray-100"
            >
              {aspectOptions.map(opt => (
                <option
                  key={opt.value || 'auto'}
                  value={opt.value}
                  disabled={!opt.enabled}
                  title={opt.reason}
                >
                  {opt.label}
                  {opt.dimensions ? ` (${opt.dimensions})` : ''}
                  {!opt.enabled ? ' [不可用]' : ''}
                </option>
              ))}
            </select>
          </label>

          {/* Count 1-20 */}
          <label className="flex items-center gap-1 text-xs text-gray-600">
            <span>{t('freeStudio.countLabel', '张数')}</span>
            <select
              aria-label={t('freeStudio.countSelect', '生成张数')}
              value={count}
              disabled={submitting}
              onChange={e => onCountChange(Math.min(20, Math.max(1, Number(e.target.value) || 1)))}
              className="rounded-md border border-gray-300 bg-white px-2 py-1 text-xs font-medium text-gray-800 focus:border-indigo-500 focus:outline-none"
            >
              {COUNT_CHOICES.map(n => (
                <option key={n} value={n}>
                  {n} 张
                </option>
              ))}
            </select>
          </label>
        </div>

        <button
          type="button"
          disabled={!canSubmit}
          onClick={() => void onSubmit()}
          className="rounded-lg bg-indigo-600 px-5 py-2 text-xs font-semibold text-white shadow-xs hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-gray-300 disabled:text-gray-500"
        >
          {submitting
            ? t('freeStudio.submitting', '提交中…')
            : mode === 'edit'
              ? t('freeStudio.submitEdit', '开始图生图 ({{count}} 张)', { count })
              : t('freeStudio.submitGen', '开始生图 ({{count}} 张)', { count })}
        </button>
      </div>
    </div>
  )
}
