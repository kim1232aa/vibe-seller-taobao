import { useRef, useState, type DragEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { modelOptionLabel, reviewModelOptions } from '../mainImageWorkbench/workbenchOptions'
import type { DetailAspectOption, DetailResolutionOption } from './slotSizeCapabilities'
import type {
  DetailProject,
  DetailStudioAiModels,
  StoreItemSummary,
} from './types'

export interface DetailConfigPanelProps {
  storeId?: string
  storeItems: StoreItemSummary[]
  activeProject: DetailProject | null
  models: DetailStudioAiModels | null
  modelsLoading: boolean
  isBusy: boolean
  productName: string
  setProductName: (v: string) => void
  sellingPointsText: string
  setSellingPointsText: (v: string) => void
  presetStyle: string
  setPresetStyle: (v: string) => void
  userHints: string
  setUserHints: (v: string) => void
  targetWidthPx: number
  setTargetWidthPx: (v: number) => void
  defaultAspectRatio: string
  onChangeDefaultAspectRatio: (v: string) => void
  defaultResolution: string
  onChangeDefaultResolution: (v: string) => void
  resolutionOptions: DetailResolutionOption[]
  defaultAspectOptions: DetailAspectOption[]
  aiModel: string
  onChangeAiModel: (v: string) => void
  reviewModel: string
  setReviewModel: (v: string) => void
  autoReview: boolean
  setAutoReview: (v: boolean) => void
  concurrency: number
  setConcurrency: (v: number) => void
  aspectBlockedMessage: string | null
  onRefreshModels: () => void
  onUploadFiles: (files: FileList | File[] | null) => void
  onRemoveReference: (refId: string) => void
  onImportStoreItem: (item: StoreItemSummary) => void
  onPlan: (useAiExtract: boolean) => void
  onSaveConfig: () => void
}

const DEFAULT_WIDTH_OPTIONS = [
  { width: 750, label: '750px（无线端常用·未在接口报告验证）' },
  { width: 790, label: '790px（PC端常用·未在接口报告验证）' },
  { width: 620, label: '620px（千牛神笔兜底基准宽）' },
  { width: 1440, label: '1440px（超清原图保留）' },
]

export function DetailConfigPanel({
  storeId,
  storeItems,
  activeProject,
  models,
  modelsLoading,
  isBusy,
  productName,
  setProductName,
  sellingPointsText,
  setSellingPointsText,
  presetStyle,
  setPresetStyle,
  userHints,
  setUserHints,
  targetWidthPx,
  setTargetWidthPx,
  defaultAspectRatio,
  onChangeDefaultAspectRatio,
  defaultResolution,
  onChangeDefaultResolution,
  resolutionOptions,
  defaultAspectOptions,
  aiModel,
  onChangeAiModel,
  reviewModel,
  setReviewModel,
  autoReview,
  setAutoReview,
  concurrency,
  setConcurrency,
  aspectBlockedMessage,
  onRefreshModels,
  onUploadFiles,
  onRemoveReference,
  onImportStoreItem,
  onPlan,
  onSaveConfig,
}: DetailConfigPanelProps) {
  const { t } = useTranslation()
  const [dragOver, setDragOver] = useState(false)
  const [showStorePicker, setShowStorePicker] = useState(false)
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setDragOver(false)
    if (e.dataTransfer.files?.length) {
      onUploadFiles(e.dataTransfer.files)
    }
  }

  const widthOptions = models?.spec.width_presets ?? DEFAULT_WIDTH_OPTIONS
  const stylePresets = models?.spec.style_presets ?? {
    现代极简商业风: '纯净通透、白光微影、大师级单反质感',
    暖阳轻奢侘寂风: '温暖斜阳、原木大理石台面、温馨居家',
    生活场景实拍风: '真实居家、厨房操作台、绿植点缀',
    高阶科技功能风: '侧逆光、微距微雕、突出吸水隔热科技',
  }
  const genModels = models?.generation_models ?? []
  const revModels = reviewModelOptions(
    models?.review_models,
    models?.provider_names,
    models?.model_labels,
  )

  return (
    <div className="rounded-xl border border-gray-200 bg-white p-4 shadow-xs space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-gray-900">
          {t('detailStudio.step1Title', '步骤一：上传商品参考图与详情规格配置')}
        </h2>
        <div className="flex items-center gap-2">
          {storeId && storeItems.length > 0 && (
            <button
              type="button"
              disabled={isBusy}
              onClick={() => setShowStorePicker(v => !v)}
              className="px-2.5 py-1 rounded-lg border border-indigo-200 bg-indigo-50 text-indigo-700 hover:bg-indigo-100"
            >
              {t('detailStudio.importStoreItem', '从店铺商品库导入')} ({storeItems.length})
            </button>
          )}
          <button
            type="button"
            disabled={modelsLoading}
            onClick={onRefreshModels}
            className="px-2.5 py-1 rounded-lg border border-gray-200 bg-gray-50 text-gray-700 hover:bg-gray-100 disabled:opacity-50"
          >
            {modelsLoading ? '刷新中…' : t('detailStudio.refreshModels', '刷新网关模型')}
          </button>
        </div>
      </div>

      {showStorePicker && storeItems.length > 0 && (
        <div className="rounded-lg border border-indigo-100 bg-indigo-50/40 p-2.5 space-y-1.5 max-h-48 overflow-y-auto">
          <div className="font-medium text-indigo-900">
            {t('detailStudio.storePickerHint', '点击任意已同步商品，一键带入标题、卖点与参考图：')}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
            {storeItems.map(item => (
              <button
                key={`${item.source}-${item.item_id}`}
                type="button"
                disabled={isBusy}
                onClick={() => {
                  onImportStoreItem(item)
                  setShowStorePicker(false)
                }}
                className="flex items-center gap-2 p-1.5 rounded border border-indigo-100 bg-white hover:border-indigo-300 text-left"
              >
                {item.cover_url && (
                  <img
                    src={item.cover_url}
                    alt={item.title}
                    className="w-8 h-8 rounded object-cover shrink-0"
                  />
                )}
                <div className="min-w-0 flex-1">
                  <div className="font-medium text-gray-900 truncate">{item.title}</div>
                  <div className="text-[10px] text-gray-500">
                    ID {item.item_id} · {item.reference_urls.length} 张参考图
                  </div>
                </div>
              </button>
            ))}
          </div>
        </div>
      )}

      <div
        onDragOver={e => {
          e.preventDefault()
          setDragOver(true)
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={handleDrop}
        className={`rounded-lg border-2 border-dashed p-3 transition-colors ${
          dragOver ? 'border-indigo-400 bg-indigo-50/60' : 'border-gray-200 bg-gray-50/60'
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="font-medium text-gray-800">
              {t('detailStudio.refUploadLabel', '商品实拍图 / 白底图（支持拖拽或多选上传）')}
            </div>
            <p className="text-[11px] text-gray-500 mt-0.5">
              {t('detailStudio.refUploadHint', '支持 PNG / JPG / WEBP，单个不超过 20MB；各切片可自由指定主参考图。')}
            </p>
          </div>
          <div>
            <input
              ref={fileInputRef}
              data-testid="detail-ref-file-input"
              type="file"
              accept="image/*"
              multiple
              className="hidden"
              onChange={e => {
                onUploadFiles(e.target.files)
                e.target.value = ''
              }}
            />
            <button
              type="button"
              disabled={isBusy}
              onClick={() => fileInputRef.current?.click()}
              className="px-3 py-1.5 rounded-lg bg-white border border-gray-300 text-gray-700 font-medium hover:bg-gray-50 disabled:opacity-50"
            >
              {t('detailStudio.chooseRefBtn', '选择商品图')}
            </button>
          </div>
        </div>

        {activeProject && activeProject.references.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {activeProject.references.map((ref, idx) => (
              <div
                key={ref.ref_id}
                className="relative w-20 rounded-lg border border-gray-200 bg-white p-1 space-y-1"
              >
                <div className="aspect-square rounded overflow-hidden bg-gray-50">
                  <img
                    src={ref.preview_url}
                    alt={ref.filename}
                    className="w-full h-full object-contain"
                  />
                </div>
                <div className="flex items-center justify-between text-[10px] text-gray-500">
                  <span>#{idx + 1}</span>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => onRemoveReference(ref.ref_id)}
                    className="text-rose-600 hover:text-rose-800"
                  >
                    删除
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.productNameLabel', '商品名称 / 核心品类')}
          </span>
          <input
            type="text"
            data-testid="detail-product-name-input"
            value={productName}
            disabled={isBusy}
            onChange={e => setProductName(e.target.value)}
            placeholder="例如：陶瓷保温茶杯"
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          />
        </label>
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.sellingPointsLabel', '核心卖点（顿号或逗号分隔）')}
          </span>
          <input
            type="text"
            value={sellingPointsText}
            disabled={isBusy}
            onChange={e => setSellingPointsText(e.target.value)}
            placeholder="例如：双层隔热、哑光釉面、一冲即净"
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          />
        </label>
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.presetStyleLabel', '整体视觉风格')}
          </span>
          <select
            value={presetStyle}
            disabled={isBusy}
            onChange={e => setPresetStyle(e.target.value)}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            <option value="">{t('detailStudio.defaultStyle', '默认（不额外指定）')}</option>
            {Object.entries(stylePresets).map(([name, desc]) => (
              <option key={name} value={name}>
                {name}（{desc}）
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3">
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.targetWidthLabel', '详情输出定宽')}
          </span>
          <select
            aria-label={t('detailStudio.targetWidthLabel', '详情输出定宽')}
            value={targetWidthPx}
            disabled={isBusy}
            onChange={e => setTargetWidthPx(Number(e.target.value))}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            {widthOptions.map(opt => (
              <option key={opt.width} value={opt.width}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.defaultResolutionLabel', '默认分辨率')}
          </span>
          <select
            aria-label={t('detailStudio.defaultResolutionLabel', '默认分辨率')}
            value={defaultResolution}
            disabled={isBusy || resolutionOptions.length <= 1}
            onChange={e => onChangeDefaultResolution(e.target.value)}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white disabled:bg-gray-100"
          >
            {resolutionOptions.map(opt => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.defaultAspectLabel', '默认画幅比例')}
          </span>
          <select
            aria-label={t('detailStudio.defaultAspectLabel', '默认画幅比例')}
            value={defaultAspectRatio}
            disabled={isBusy || defaultAspectOptions.length === 0}
            onChange={e => onChangeDefaultAspectRatio(e.target.value)}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white disabled:bg-gray-100"
          >
            {defaultAspectOptions.map(opt => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.aiModelLabel', '生图模型（共用网关）')}
          </span>
          <select
            aria-label={t('detailStudio.aiModelLabel', '生图模型（共用网关）')}
            value={aiModel}
            disabled={isBusy}
            onChange={e => onChangeAiModel(e.target.value)}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            <option value="">
              {models?.default_generation_model
                ? `默认：${modelOptionLabel(models.default_generation_model, models.provider_names, models.model_labels)}`
                : '默认网关生图模型'}
            </option>
            {aiModel && !genModels.includes(aiModel) && (
              <option value={aiModel}>{modelOptionLabel(aiModel, models?.provider_names, models?.model_labels)}</option>
            )}
            {genModels.map(id => (
              <option key={id} value={id}>
                {modelOptionLabel(id, models?.provider_names, models?.model_labels)}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.reviewModelLabel', 'AI 审核 / 识图模型')}
          </span>
          <select
            aria-label={t('detailStudio.reviewModelLabel', 'AI 审核 / 识图模型')}
            value={reviewModel}
            disabled={isBusy}
            onChange={e => setReviewModel(e.target.value)}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            <option value="">默认审核模型</option>
            {revModels.map(opt => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.concurrencyLabel', '批量并发数')}
          </span>
          <select
            aria-label={t('detailStudio.concurrencyLabel', '批量并发数')}
            value={concurrency}
            disabled={isBusy}
            onChange={e => setConcurrency(Number(e.target.value))}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            {[1, 2, 3, 4].map(n => (
              <option key={n} value={n}>
                {n} 路并发
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-12 gap-3 items-center">
        <label className="md:col-span-9 space-y-1">
          <span className="text-gray-700 font-medium">
            {t('detailStudio.userHintsLabel', '特别定制要求（可选，统一注入 7 张详情图）')}
          </span>
          <input
            type="text"
            value={userHints}
            disabled={isBusy}
            onChange={e => setUserHints(e.target.value)}
            placeholder="例如：保持底部留白、不要出现促销价或二维码"
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          />
        </label>
        <label className="md:col-span-3 flex items-center gap-2 pt-4 cursor-pointer">
          <input
            type="checkbox"
            checked={autoReview}
            disabled={isBusy}
            onChange={e => setAutoReview(e.target.checked)}
            className="rounded border-gray-300 text-indigo-600"
          />
          <span className="text-gray-700">
            {t('detailStudio.autoReviewToggle', '出图后自动 AI 审核')}
          </span>
        </label>
      </div>

      {aspectBlockedMessage && (
        <p className="text-[11px] text-rose-700 bg-rose-50 border border-rose-200 rounded px-2.5 py-1.5">
          {aspectBlockedMessage}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button
          type="button"
          data-testid="detail-ai-plan-btn"
          disabled={isBusy || !activeProject?.references.length}
          onClick={() => onPlan(true)}
          className="px-3.5 py-1.5 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-700 disabled:opacity-50"
        >
          {t('detailStudio.aiPlanBtn', 'AI 识图并规划 7 图提示词')}
        </button>
        <button
          type="button"
          data-testid="detail-template-plan-btn"
          disabled={isBusy}
          onClick={() => onPlan(false)}
          className="px-3 py-1.5 rounded-lg border border-indigo-200 bg-indigo-50 text-indigo-700 font-medium hover:bg-indigo-100 disabled:opacity-50"
        >
          {t('detailStudio.templatePlanBtn', '仅按当前信息套用 7 图模板')}
        </button>
        <button
          type="button"
          disabled={isBusy}
          onClick={onSaveConfig}
          className="px-3 py-1.5 rounded-lg border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
        >
          {t('detailStudio.saveConfigBtn', '保存规格配置')}
        </button>
      </div>
    </div>
  )
}
