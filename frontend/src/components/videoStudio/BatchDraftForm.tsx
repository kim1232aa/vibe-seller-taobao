import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { modelOptionLabel } from '../mainImageWorkbench/workbenchOptions'
import { BatchCharacterAssetsBox } from './BatchCharacterAssetsBox'
import {
  formatDurationRangeText,
  getDurationOptionsForModel,
  getRatioOptionsForModel,
  resolveRemoteVideoModels,
} from './videoModelOptions'
import type {
  BatchImageItem,
  StudioCatalog,
  VideoApiModelCapability,
  VideoResolution,
} from '../../videoStudioTypes'

export type BatchModel = string
export type BatchRatio = '9:16' | '3:4' | '1:1' | '16:9' | string
export type BatchDuration = string

export interface BatchDraftTab {
  id: string
  label: string
  linksText: string
  productName: string
  sellingPointsText: string
  images: BatchImageItem[]
  femaleCharacters: BatchImageItem[]
  maleCharacters: BatchImageItem[]
  referenceVideoPath: string
  reverseReference?: boolean
  assetsLocked: boolean
}

export interface BatchDraftFormProps {
  catalog: StudioCatalog | null
  fetchedVideoModels: VideoApiModelCapability[] | null
  fetchingVideoModels: boolean
  activeTab: BatchDraftTab
  outputDir: string
  model: BatchModel
  ratio: BatchRatio
  duration: BatchDuration
  resolution: VideoResolution
  concurrency: number
  maxConcurrency: number
  scriptModel: string
  voice: string
  hasSpokenLine: boolean
  exportDraft: boolean
  isRunning: boolean
  uploadingImages: boolean
  onPatchTab: (patch: Partial<BatchDraftTab>) => void
  onOutputDirChange: (v: string) => void
  onModelChange: (v: BatchModel) => void
  onRatioChange: (v: BatchRatio) => void
  onDurationChange: (v: BatchDuration) => void
  onResolutionChange: (v: VideoResolution) => void
  onConcurrencyChange: (v: number) => void
  onScriptModelChange: (v: string) => void
  onVoiceChange: (v: string) => void
  onHasSpokenLineChange: (v: boolean) => void
  onExportDraftChange: (v: boolean) => void
  onFetchVideoModels: () => Promise<void>
  onUploadImages: (files: FileList | null) => Promise<void>
  onAddLocalImage: (path: string) => Promise<void>
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

const RATIO_LABELS: Record<string, string> = {
  '3:4': '3:4 主图竖版',
  '1:1': '1:1 主图方图',
  '9:16': '9:16 竖屏',
  '16:9': '16:9 横屏',
}

export function BatchDraftForm({
  catalog,
  fetchedVideoModels,
  fetchingVideoModels,
  activeTab,
  outputDir,
  model,
  ratio,
  duration,
  resolution,
  concurrency,
  maxConcurrency,
  scriptModel,
  voice,
  hasSpokenLine,
  exportDraft,
  isRunning,
  uploadingImages,
  onPatchTab,
  onOutputDirChange,
  onModelChange,
  onRatioChange,
  onDurationChange,
  onResolutionChange,
  onConcurrencyChange,
  onScriptModelChange,
  onVoiceChange,
  onHasSpokenLineChange,
  onExportDraftChange,
  onFetchVideoModels,
  onUploadImages,
  onAddLocalImage,
  onNotice,
}: BatchDraftFormProps) {
  const { t } = useTranslation()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [localImagePath, setLocalImagePath] = useState('')
  const reviewModels = catalog?.models.review_models ?? []
  const concOptions = Array.from({ length: maxConcurrency }, (_, i) => i + 1)
  const remoteModels = resolveRemoteVideoModels(catalog, fetchedVideoModels)
  const hasFetchedModels = Boolean(
    (fetchedVideoModels && fetchedVideoModels.length > 0) ||
      (catalog?.video_api?.models && catalog.video_api.models.length > 0),
  )
  const videoProtocol = catalog?.video_api?.protocol
  const isLocalChannel = model === 'taobao-main-video'
  const isMuse = model === 'muse-video'
  const supportedRatios = isMuse ? ['9:16', '16:9', '1:1'] : isLocalChannel
    ? ['3:4', '1:1', '9:16', '16:9']
    : getRatioOptionsForModel(model, remoteModels, videoProtocol)
  const ratioUnsupported = !isLocalChannel && !supportedRatios.includes(ratio)
  const durationInfo = isMuse ? { options: ['30'], defaultDuration: '30', range: null } : isLocalChannel
    ? { options: ['5', '10', '15', '30'], defaultDuration: '10', range: null }
    : getDurationOptionsForModel(model, remoteModels, videoProtocol)
  const durationUnsupported =
    !isLocalChannel && !durationInfo.options.includes(duration)

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 text-xs">
        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">
            任务链接（一行一条，支持淘宝 / 天猫 / 1688 / TikTok / 抖音）
          </span>
          <textarea
            rows={4}
            data-testid="vs-batch-links-input"
            disabled={isRunning}
            value={activeTab.linksText}
            onChange={e => onPatchTab({ linksText: e.target.value })}
            placeholder={
              'https://item.taobao.com/item.htm?id=100000000001\nhttps://www.tiktok.com/@user/video/1000000000000000001'
            }
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white disabled:bg-gray-50"
          />
        </label>

        <div className="space-y-2">
          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-gray-700">
              成片保存文件夹（绝对路径；全流程输出 {'<project_id>.mp4'}，止步阶段 6 输出{' '}
              {'<project_id>_stage6_pack.zip'}）
            </span>
            <input
              type="text"
              data-testid="vs-batch-output-dir-input"
              disabled={isRunning}
              value={outputDir}
              onChange={e => onOutputDirChange(e.target.value)}
              placeholder="例如 D:\Videos\TaobaoOut 或 /tmp/taobao_out"
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white disabled:bg-gray-50"
            />
          </label>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <label className="space-y-1">
              <div className="flex items-center justify-between gap-1">
                <span className="text-[11px] text-gray-600">模板 / 出片通道</span>
                <button
                  type="button"
                  data-testid="vs-batch-fetch-models-btn"
                  disabled={isRunning || fetchingVideoModels}
                  onClick={() => void onFetchVideoModels()}
                  className="px-1.5 py-0.5 text-[10px] border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
                >
                  {fetchingVideoModels
                    ? t('videoStudio.batch.fetchingModels', {
                        defaultValue: '获取中…',
                      })
                    : t('videoStudio.batch.fetchModels', {
                        defaultValue: '获取模型',
                      })}
                </button>
              </div>
              <select
                aria-label="批处理出片模型"
                data-testid="vs-batch-model-select"
                disabled={isRunning}
                value={model}
                onChange={e => onModelChange(e.target.value)}
                className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
              >
                <option value="taobao-main-video">
                  {t('videoStudio.batch.localModelOption', {
                    defaultValue: 'taobao-main-video (本机图片轮播)',
                  })}
                </option>
                <option value="muse-video">Muse · 3 × 10 s</option>
                {remoteModels.filter(item => item.id !== 'muse-video').map(item => (
                  <option key={item.id} value={item.id}>
                    {hasFetchedModels
                      ? `${item.id}${t('videoStudio.batch.remoteModelSuffix', { defaultValue: ' (视频接口)' })}`
                      : t('videoStudio.batch.seedanceFallbackOption', {
                          defaultValue: `${item.id} (视频接口兜底预设)`,
                          model: item.id,
                        })}
                  </option>
                ))}
                {!isLocalChannel && !isMuse &&
                  !remoteModels.some(item => item.id === model) && (
                    <option value={model}>{model}</option>
                  )}
              </select>
            </label>

            <label className="space-y-1">
              <span className="text-[11px] text-gray-600">画幅比例</span>
              <select
                aria-label="批处理画幅"
                data-testid="vs-batch-ratio-select"
                disabled={isRunning}
                value={ratio}
                onChange={e => onRatioChange(e.target.value)}
                className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
              >
                {supportedRatios.map(r => (
                  <option key={r} value={r}>
                    {RATIO_LABELS[r] ?? r}
                  </option>
                ))}
                {ratioUnsupported && (
                  <option value={ratio}>
                    {t('videoStudio.batch.unsupportedOption', {
                      defaultValue: `${ratio} (当前模型不支持)`,
                      val: ratio,
                    })}
                  </option>
                )}
              </select>
            </label>

            <label className="space-y-1">
              <span className="text-[11px] text-gray-600">目标时长</span>
              <select
                aria-label="批处理时长"
                data-testid="vs-batch-duration-select"
                disabled={isRunning}
                value={duration}
                onChange={e => onDurationChange(e.target.value)}
                className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
              >
                {durationInfo.options.map(sec => (
                  <option key={sec} value={sec}>
                    {t('videoStudio.batch.secondsUnit', {
                      defaultValue: `${sec} 秒`,
                      sec,
                    })}
                  </option>
                ))}
                {durationUnsupported && (
                  <option value={duration}>
                    {t('videoStudio.batch.unsupportedOption', {
                      defaultValue: `${duration}s (当前模型不支持)`,
                      val: `${duration}s`,
                    })}
                  </option>
                )}
              </select>
            </label>

            <label className="space-y-1">
              <span className="text-[11px] text-gray-600">
                并发数 (上限 {maxConcurrency})
              </span>
              <select
                aria-label="批处理并发数"
                data-testid="vs-batch-concurrency-select"
                disabled={isRunning}
                value={concurrency}
                onChange={e => onConcurrencyChange(Number(e.target.value))}
                className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
              >
                {concOptions.map(n => (
                  <option key={n} value={n}>
                    {n} 并发
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="text-[10px] text-gray-500">
            {t('videoStudio.batch.helpText', {
              defaultValue:
                'Muse 按九张故事帧生成三段视频并合成。taobao-main-video 在本机用 FFmpeg 合成轮播。其他模型使用配置的视频接口。',
            })}
          </p>
          {ratioUnsupported && (
            <p
              data-testid="vs-batch-ratio-warning"
              className="text-[11px] text-amber-800"
            >
              {t('videoStudio.batch.unsupportedRatioWarning', {
                defaultValue: `当前画幅 ${ratio} 不被模型 ${model} 支持（支持：${supportedRatios.join(' / ')}），提交会被拒绝，请改选画幅。`,
                ratio,
                model,
                supported: supportedRatios.join(' / '),
              })}
            </p>
          )}
          {durationUnsupported && (
            <p
              data-testid="vs-batch-duration-warning"
              className="text-[11px] text-amber-800"
            >
              {t('videoStudio.batch.unsupportedDurationWarning', {
                defaultValue: `当前时长 ${duration} 秒超出模型 ${model} 支持范围（${formatDurationRangeText(durationInfo.range) || durationInfo.options.join('/')}），提交将被拒绝，请重新选择。`,
                duration,
                model,
                range:
                  formatDurationRangeText(durationInfo.range) ||
                  durationInfo.options.join('/'),
              })}
            </p>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2 text-xs">
        <input
          type="text"
          disabled={isRunning}
          value={activeTab.productName}
          onChange={e => onPatchTab({ productName: e.target.value })}
          placeholder="统一商品名（可选）"
          className="px-2 py-1 border border-gray-300 rounded bg-white"
        />
        <input
          type="text"
          disabled={isRunning}
          value={activeTab.sellingPointsText}
          onChange={e => onPatchTab({ sellingPointsText: e.target.value })}
          placeholder="核心卖点（逗号分隔，可选）"
          className="px-2 py-1 border border-gray-300 rounded bg-white"
        />
        <select
          aria-label="批处理脚本模型"
          disabled={isRunning}
          value={scriptModel}
          onChange={e => onScriptModelChange(e.target.value)}
          className="px-2 py-1 border border-gray-300 rounded bg-white"
        >
          <option value="">默认分镜模型</option>
          {reviewModels.map(id => (
            <option key={id} value={id}>
              {modelOptionLabel(
                id,
                catalog?.models.provider_names,
                catalog?.models.model_labels,
              )}
            </option>
          ))}
        </select>
        <select
          aria-label="批处理配音声线"
          disabled={isRunning}
          value={voice}
          onChange={e => onVoiceChange(e.target.value)}
          className="px-2 py-1 border border-gray-300 rounded bg-white"
        >
          {(
            catalog?.voices ?? [
              { key: 'zh-cn-xiaoxiao', id: 'zh-CN-XiaoxiaoNeural' },
            ]
          ).map(v => (
            <option key={v.id} value={v.id}>
              {v.id}
            </option>
          ))}
        </select>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="批处理清晰度"
            disabled={isRunning}
            value={resolution}
            onChange={e => onResolutionChange(e.target.value as VideoResolution)}
            className="px-2 py-1 border border-gray-300 rounded bg-white"
          >
            <option value="480p">480p</option>
            <option value="720p">720p</option>
            <option value="1080p">1080p</option>
          </select>
          <label className="inline-flex items-center gap-1 text-[11px] text-gray-700">
            <input
              type="checkbox"
              disabled={isRunning}
              checked={hasSpokenLine}
              onChange={e => onHasSpokenLineChange(e.target.checked)}
            />
            口播
          </label>
          <label className="inline-flex items-center gap-1 text-[11px] text-gray-700">
            <input
              type="checkbox"
              disabled={isRunning}
              checked={exportDraft}
              onChange={e => onExportDraftChange(e.target.checked)}
            />
            草稿
          </label>
        </div>
      </div>

      <div className="p-2.5 rounded-lg bg-gray-50 border border-gray-200 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-gray-700">
              批处理共用产品图（必选 1~9 张，已选 {activeTab.images.length}/9 张）
            </span>
            {activeTab.assetsLocked && (
              <span
                data-testid="vs-batch-assets-locked-badge"
                className="px-2 py-0.5 rounded bg-amber-100 text-amber-900 text-[10px] font-medium"
              >
                已复用锁定上批素材 ({activeTab.images.length} 商品图 ·{' '}
                {activeTab.femaleCharacters.length} 女角 ·{' '}
                {activeTab.maleCharacters.length} 男角)
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              data-testid="vs-batch-images-input"
              accept="image/png,image/jpeg,image/webp"
              disabled={isRunning || uploadingImages}
              onChange={e => {
                void onUploadImages(e.target.files)
                e.target.value = ''
              }}
              className="hidden"
            />
            <button
              type="button"
              data-testid="vs-batch-upload-images-btn"
              disabled={
                isRunning || uploadingImages || activeTab.images.length >= 9
              }
              onClick={() => fileInputRef.current?.click()}
              className="px-2.5 py-1 text-[11px] bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 disabled:opacity-50"
            >
              ＋ 上传产品图
            </button>
            <input
              type="text"
              disabled={isRunning || uploadingImages}
              value={localImagePath}
              onChange={e => setLocalImagePath(e.target.value)}
              placeholder="或输入安全路径图片"
              className="w-40 px-2 py-1 text-[11px] border border-gray-300 rounded bg-white"
            />
            <button
              type="button"
              disabled={isRunning || uploadingImages || !localImagePath.trim()}
              onClick={() => {
                const p = localImagePath.trim()
                if (!p) return
                void onAddLocalImage(p).then(() => setLocalImagePath(''))
              }}
              className="px-2 py-1 text-[11px] border border-gray-300 rounded bg-white hover:bg-gray-50 disabled:opacity-50"
            >
              路径导入
            </button>
          </div>
        </div>

        {activeTab.images.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {activeTab.images.map((img, idx) => (
              <div
                key={`${img.file}-${idx}`}
                className="flex items-center gap-1.5 px-2 py-1 rounded bg-white border border-gray-200 text-[11px]"
              >
                <span className="max-w-[140px] truncate">
                  {img.original_name || img.file}
                </span>
                {!isRunning && (
                  <button
                    type="button"
                    onClick={() =>
                      onPatchTab({
                        images: activeTab.images.filter((_, i) => i !== idx),
                        assetsLocked: false,
                      })
                    }
                    className="text-rose-600 hover:underline"
                  >
                    ✕
                  </button>
                )}
              </div>
            ))}
          </div>
        )}

        <BatchCharacterAssetsBox
          femaleCharacters={activeTab.femaleCharacters}
          maleCharacters={activeTab.maleCharacters}
          disabled={isRunning || uploadingImages}
          onFemaleChange={next =>
            onPatchTab({ femaleCharacters: next, assetsLocked: false })
          }
          onMaleChange={next =>
            onPatchTab({ maleCharacters: next, assetsLocked: false })
          }
          onNotice={onNotice}
        />

        <input
          type="text"
          disabled={isRunning}
          value={activeTab.referenceVideoPath}
          onChange={e => onPatchTab({ referenceVideoPath: e.target.value })}
          aria-label="参考视频路径"
          placeholder="参考视频路径（如 stores/tb/ref.mp4，可选）"
          className="w-full px-2.5 py-1 text-[11px] border border-gray-300 rounded bg-white"
        />
        {activeTab.referenceVideoPath.trim() && (
          <label className="flex items-center gap-2 text-xs text-gray-700">
            参考视频用途
            <select
              disabled={isRunning}
              value={activeTab.reverseReference === false ? 'acoustic' : 'rewrite'}
              onChange={e => onPatchTab({ reverseReference: e.target.value === 'rewrite' })}
              className="border border-gray-300 rounded px-2 py-1"
            >
              <option value="rewrite">拆解原片并改写为本商品分镜（会调用生图模型）</option>
              <option value="acoustic">只分析声音节奏（不生成新画面）</option>
            </select>
          </label>
        )}
        {activeTab.referenceVideoPath.trim() && activeTab.reverseReference !== false && (
          <p data-testid="vs-batch-grid-cost-warning" className="text-[11px] text-amber-800">
            此用途会按已确认商品图调用已配置的生图模型生成 3×3 参考画面，可能产生模型费用；不会把原视频截图当作商品参考。
          </p>
        )}
      </div>
    </div>
  )
}
