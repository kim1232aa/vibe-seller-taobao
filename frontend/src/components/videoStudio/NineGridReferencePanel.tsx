import { useState } from 'react'
import { modelOptionLabel } from '../mainImageWorkbench/workbenchOptions'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type {
  AspectRatio,
  StudioCatalog,
  VideoProject,
} from '../../videoStudioTypes'

export interface NineGridReferencePanelProps {
  project: VideoProject
  catalog: StudioCatalog | null
  busy: boolean
  onProjectUpdated: (project: VideoProject) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

const DEFAULT_REQUIREMENTS =
  '同一主体与同一目标商品保持外观、材质、配色与比例高度一致；严格 3×3 九宫格布局，每格画面干净无文字、无水印、无编号角标；自然真实电商摄影与手机实拍光影质感。'

export function NineGridReferencePanel({
  project,
  catalog,
  busy,
  onProjectUpdated,
  onNotice,
}: NineGridReferencePanelProps) {
  const grid = project.grid
  const [requirements, setRequirements] = useState(
    grid?.requirements || DEFAULT_REQUIREMENTS,
  )
  const [prompt, setPrompt] = useState(grid?.prompt || '')
  const [aspectRatio, setAspectRatio] = useState<AspectRatio>(
    grid?.aspect_ratio || project.aspect_ratio || '3:4',
  )
  const [includeChars, setIncludeChars] = useState<boolean>(
    grid?.include_characters ?? true,
  )
  const [model, setModel] = useState(
    grid?.model_used && grid.model_used !== 'local_pillow_3x3'
      ? grid.model_used
      : catalog?.models.default_generation_model ?? '',
  )
  const [working, setWorking] = useState(false)

  const disabled = busy || working
  const genModels = catalog?.models.generation_models ?? []

  const runAction = async (fn: () => Promise<void>, okText: string) => {
    setWorking(true)
    try {
      await fn()
      onNotice({ type: 'success', text: okText })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setWorking(false)
    }
  }

  return (
    <section
      data-testid="vs-nine-grid-panel"
      className="bg-white border border-gray-200 rounded-xl p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            2B. 九宫格综合参考帧（3×3 一致性锚定图 · stage4/grid）
          </h3>
          <p className="text-[11px] text-gray-500">
            把 1~9 个镜头融合为一张 3×3 综合参考帧（grid-frame.png），支持人工编辑生图要求/限制词与九宫格提示词，并支持离线拼图或 AI 网关生图。
          </p>
        </div>
        {grid?.image_url && (
          <span
            data-testid="vs-grid-status-badge"
            className="px-2 py-0.5 rounded text-[11px] font-medium bg-emerald-100 text-emerald-800"
          >
            {grid.generation_mode === 'local_collage'
              ? '✓ 已生成本地 3×3 拼图'
              : '✓ 已生成 AI 九宫格帧'}
          </span>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 text-xs">
        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">
            生图要求 / 限制词（可编辑）
          </span>
          <textarea
            rows={4}
            data-testid="vs-grid-requirements-input"
            value={requirements}
            onChange={e => setRequirements(e.target.value)}
            placeholder="输入九宫格一致性要求与禁忌限制词…"
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          />
        </label>

        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">
            九宫格生图提示词（1~9 镜，可人工微调）
          </span>
          <textarea
            rows={4}
            data-testid="vs-grid-prompt-textarea"
            value={prompt}
            onChange={e => setPrompt(e.target.value)}
            placeholder="点击「生成九宫格提示词」自动组装 1~9 镜 3×3 提示词，也可在此手工微调…"
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          />
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <select
          aria-label="九宫格画幅"
          data-testid="vs-grid-ratio-select"
          value={aspectRatio}
          onChange={e => setAspectRatio(e.target.value as AspectRatio)}
          className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
        >
          <option value="3:4">3:4 竖版</option>
          <option value="1:1">1:1 方图</option>
          <option value="9:16">9:16 竖屏</option>
        </select>

        <select
          aria-label="九宫格生图模型"
          data-testid="vs-grid-model-select"
          value={model}
          onChange={e => setModel(e.target.value)}
          className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
        >
          <option value="">默认生图模型</option>
          {genModels.map(id => (
            <option key={id} value={id}>
              {modelOptionLabel(
                id,
                catalog?.models.provider_names,
                catalog?.models.model_labels,
              )}
            </option>
          ))}
        </select>

        <label className="inline-flex items-center gap-1 text-[11px] text-gray-700 cursor-pointer">
          <input
            type="checkbox"
            checked={includeChars}
            onChange={e => setIncludeChars(e.target.checked)}
          />
          附带角色资料板参考
        </label>

        <button
          type="button"
          data-testid="vs-grid-build-prompt-btn"
          disabled={disabled}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.buildGridPrompt(project.id, {
                requirements,
                aspect_ratio: aspectRatio,
                include_characters: includeChars,
              })
              onProjectUpdated(updated)
            }, '已根据当前分镜生成 3×3 九宫格提示词')
          }
          className="px-2.5 py-1.5 text-xs bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
        >
          生成九宫格提示词
        </button>

        <button
          type="button"
          data-testid="vs-grid-save-prompt-btn"
          disabled={disabled}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.saveGridPrompt(project.id, {
                requirements,
                prompt,
                aspect_ratio: aspectRatio,
                include_characters: includeChars,
              })
              onProjectUpdated(updated)
            }, '已保存九宫格提示词微调')
          }
          className="px-2.5 py-1.5 text-xs bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 disabled:opacity-50"
        >
          保存提示词微调
        </button>

        <button
          type="button"
          data-testid="vs-grid-gen-local-btn"
          disabled={disabled || project.assets.length === 0}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.generateGridImage(project.id, {
                mode: 'local_collage',
                aspect_ratio: aspectRatio,
                requirements,
                prompt: prompt || undefined,
                include_characters: includeChars,
              })
              onProjectUpdated(updated)
            }, '已离线拼合 3×3 九宫格参考帧 (grid-frame.png)')
          }
          className="px-2.5 py-1.5 text-xs bg-teal-50 text-teal-700 border border-teal-200 rounded-lg hover:bg-teal-100 disabled:opacity-50"
        >
          离线 3×3 拼图生成
        </button>

        <button
          type="button"
          data-testid="vs-grid-gen-ai-btn"
          disabled={disabled || project.assets.length === 0}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.generateGridImage(project.id, {
                mode: 'ai',
                model: model || undefined,
                aspect_ratio: aspectRatio,
                requirements,
                prompt: prompt || undefined,
                include_characters: includeChars,
              })
              onProjectUpdated(updated)
            }, '已通过 AI 生图生成九宫格参考帧 (grid-frame.png)')
          }
          className="ml-auto px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
        >
          AI 生成九宫格图
        </button>
      </div>

      {grid?.image_url && (
        <div className="p-2.5 bg-gray-50 border border-gray-200 rounded-lg flex flex-wrap items-start gap-3 text-[11px]">
          <img
            src={grid.image_url}
            alt="3x3 九宫格参考帧"
            data-testid="vs-grid-preview-img"
            className="w-40 max-h-56 object-contain rounded border border-gray-300 bg-white"
          />
          <div className="space-y-1 text-gray-700">
            <div>
              <strong>产物路径：</strong>
              {grid.image_rel_path}
            </div>
            <div>
              <strong>生成方式：</strong>
              {grid.generation_mode === 'local_collage'
                ? '本机离线 3×3 拼图（未调用付费 AI）'
                : `AI 生图网关 (${grid.model_used || '默认模型'})`}
            </div>
            <div>
              <strong>分辨率与镜数：</strong>
              {grid.width}×{grid.height} · 覆盖 {grid.shot_count} 镜 ·{' '}
              {Math.round((grid.size_bytes || 0) / 1024)} KB
            </div>
            {grid.download_url && (
              <a
                href={grid.download_url}
                download
                data-testid="vs-grid-download-link"
                className="inline-block px-2.5 py-1 bg-white border border-gray-300 rounded text-indigo-700 hover:bg-gray-100"
              >
                下载 grid-frame.png
              </a>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
