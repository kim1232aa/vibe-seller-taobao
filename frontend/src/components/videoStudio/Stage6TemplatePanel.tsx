import { useState } from 'react'
import { modelOptionLabel } from '../mainImageWorkbench/workbenchOptions'
import { downloadText } from './scriptToolsApi'
import { resolveRemoteVideoModels } from './videoModelOptions'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type { StudioCatalog, VideoProject } from '../../videoStudioTypes'

export interface Stage6TemplatePanelProps {
  project: VideoProject
  catalog: StudioCatalog | null
  busy: boolean
  onProjectUpdated: (project: VideoProject) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

const FALLBACK_CONSTRAINTS = [
  'UGC 真实感来自看镜头说话与自然手部交互，避免僵硬站桩摆拍',
  '避免标准模特脸、刻意假笑、棚拍硬光与塑料磨皮质感',
  '禁止在视频画面中烧录任何字幕、花字、Logo 或水印（字幕独立走 SRT 轨道）',
  '有口播镜头保持说话人口型完全同步、节奏与时长窗口对齐；纯动作镜头保持无开口与自然环境声',
]

export function Stage6TemplatePanel({
  project,
  catalog,
  busy,
  onProjectUpdated,
  onNotice,
}: Stage6TemplatePanelProps) {
  const tpl = project.stage6_template
  const [targetModel, setTargetModel] = useState(
    tpl?.target_model || 'seedance-2.5',
  )
  const [constraintsText, setConstraintsText] = useState(
    (
      tpl?.constraints ??
      catalog?.stage6_default_constraints ??
      FALLBACK_CONSTRAINTS
    ).join('\n'),
  )
  const [tenSectionPrompt, setTenSectionPrompt] = useState(
    tpl?.ten_section_prompt || '',
  )
  const [aiModel, setAiModel] = useState(
    catalog?.models.default_review_model ?? '',
  )
  const [previewTab, setPreviewTab] = useState<'none' | 'shots' | 'checklist' | 'refs'>(
    'none',
  )
  const [working, setWorking] = useState(false)

  const disabled = busy || working
  const hasScript = Boolean(
    project.script.shots.length > 0 ||
      project.script.voiceover_script.trim() ||
      project.script.summary.trim(),
  )
  const reviewModels = catalog?.models.review_models ?? []
  const stage6VideoModels = resolveRemoteVideoModels(catalog, null)

  const parseConstraints = () =>
    constraintsText
      .split(/\r?\n+/)
      .map(s => s.trim())
      .filter(Boolean)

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
      data-testid="vs-stage6-template-panel"
      className="bg-white border border-gray-200 rounded-xl p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            2C. Stage 6 剪辑师与外部 I2V 出片模板导出（10 段式提示词 + 20 列执行校对单 + 参考图包）
          </h3>
          <p
            data-testid="vs-render-mode-distinction"
            className="text-[11px] text-indigo-900 bg-indigo-50 border border-indigo-200 rounded px-2 py-0.5 mt-1 inline-block"
          >
            成片方式区分：本模板输出「给剪辑师 / 外部 I2V 工具的 10 段式提示词与参考图顺序包」；下方 Stage 7 单项目合成实际产出为「FFmpeg 图片轮播式短视频」（非云端 AI 图生视频）；批量流水线选 seedance 模型时才会把本模板的提示词和参考图提交到视频接口。
          </p>
        </div>
        {tpl?.pack_zip_download_url && (
          <span
            data-testid="vs-stage6-ready-badge"
            className="px-2 py-0.5 rounded text-[11px] font-medium bg-emerald-100 text-emerald-800"
          >
            ✓ 已生成 ({tpl.shot_prompts.length} 镜 · {tpl.reference_order.length} 参考图)
          </span>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 text-xs">
        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">
            可编辑生产限制词（一行一条）
          </span>
          <textarea
            rows={4}
            data-testid="vs-stage6-constraints-textarea"
            value={constraintsText}
            onChange={e => setConstraintsText(e.target.value)}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          />
        </label>

        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">
            10 段式工业级短剧 / 出片提示词（生成后可微调）
          </span>
          <textarea
            rows={4}
            data-testid="vs-stage6-ten-section-textarea"
            value={tenSectionPrompt}
            onChange={e => setTenSectionPrompt(e.target.value)}
            placeholder="点击「生成 Stage 6 出片模板」将自动汇编 10 段式结构提示词与 20 列中文执行校对单…"
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white font-mono text-[11px]"
          />
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <select
          aria-label="Stage 6 目标出片模板通道"
          data-testid="vs-stage6-target-model-select"
          value={targetModel}
          onChange={e => setTargetModel(e.target.value)}
          className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
        >
          {stage6VideoModels.map(m => (
            <option key={m.id} value={m.id}>
              模板通道：{m.id}
            </option>
          ))}
          <option value="taobao-main-video">模板通道：淘宝剪辑执行单</option>
          {targetModel !== 'taobao-main-video' &&
            !stage6VideoModels.some(m => m.id === targetModel) && (
              <option value={targetModel}>模板通道：{targetModel}</option>
            )}
        </select>

        <button
          type="button"
          data-testid="vs-stage6-generate-btn"
          disabled={disabled || !hasScript}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.generateStage6Template(
                project.id,
                {
                  target_model: targetModel,
                  constraints: parseConstraints(),
                  use_ai: false,
                },
              )
              onProjectUpdated(updated)
            }, '已离线组装 Stage 6 10 段式出片模板、20 列校对单与参考图顺序包')
          }
          className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
        >
          生成 Stage 6 出片模板
        </button>

        <select
          aria-label="Stage 6 AI 润色模型"
          value={aiModel}
          onChange={e => setAiModel(e.target.value)}
          className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
        >
          <option value="">默认多模态模型 (可选)</option>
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

        <button
          type="button"
          data-testid="vs-stage6-generate-ai-btn"
          disabled={disabled || !hasScript}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.generateStage6Template(
                project.id,
                {
                  target_model: targetModel,
                  constraints: parseConstraints(),
                  use_ai: true,
                  model: aiModel || undefined,
                },
              )
              onProjectUpdated(updated)
            }, '已调用 AI 润色 Stage 6 英文分镜提示词与参考图顺序包')
          }
          className="px-2.5 py-1.5 text-xs bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
        >
          AI 润色逐镜提示词
        </button>

        <button
          type="button"
          data-testid="vs-stage6-save-btn"
          disabled={disabled || !hasScript}
          onClick={() =>
            void runAction(async () => {
              const updated = await videoStudioApi.saveStage6Template(
                project.id,
                {
                  target_model: targetModel,
                  constraints: parseConstraints(),
                  ten_section_prompt: tenSectionPrompt || undefined,
                },
              )
              onProjectUpdated(updated)
            }, '已保存 Stage 6 限制词与出片模板并更新打包')
          }
          className="px-2.5 py-1.5 text-xs bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 disabled:opacity-50"
        >
          保存限制词/提示词
        </button>

        {tpl?.ten_section_prompt && (
          <>
            <button
              type="button"
              data-testid="vs-stage6-copy-btn"
              disabled={disabled}
              onClick={() =>
                void runAction(async () => {
                  const res = await videoStudioApi.exportStage6Markdown(
                    project.id,
                  )
                  if (!navigator.clipboard?.writeText) {
                    throw new Error('当前环境不支持剪贴板，请直接下载 .md')
                  }
                  await navigator.clipboard.writeText(res.markdown)
                }, '已复制 Stage 6 出片模板 Markdown（含 10 段式提示词与 20 列表）')
              }
              className="px-2.5 py-1.5 text-xs bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50"
            >
              复制模板 Markdown
            </button>
            <button
              type="button"
              data-testid="vs-stage6-download-md-btn"
              disabled={disabled}
              onClick={() =>
                void runAction(async () => {
                  const res = await videoStudioApi.exportStage6Markdown(
                    project.id,
                  )
                  downloadText(
                    res.filename,
                    res.markdown,
                    'text/markdown;charset=utf-8',
                  )
                }, '已下载 Stage 6 出片模板 .md')
              }
              className="px-2.5 py-1.5 text-xs bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50"
            >
              下载模板 .md
            </button>
          </>
        )}

        {tpl?.pack_zip_download_url && (
          <a
            href={tpl.pack_zip_download_url}
            download
            data-testid="vs-stage6-download-zip-btn"
            className="ml-auto px-3 py-1.5 text-xs font-medium bg-teal-600 text-white rounded-lg hover:bg-teal-700"
          >
            下载剪辑参考包 ZIP ({Math.round((tpl.pack_zip_size_bytes || 0) / 1024)} KB)
          </a>
        )}
      </div>

      {tpl?.shot_prompts && tpl.shot_prompts.length > 0 && (
        <div className="space-y-2 pt-1 border-t border-gray-100 text-[11px]">
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              data-testid="vs-stage6-tab-shots"
              onClick={() =>
                setPreviewTab(prev => (prev === 'shots' ? 'none' : 'shots'))
              }
              className={`px-2 py-1 rounded border ${
                previewTab === 'shots'
                  ? 'bg-indigo-600 text-white border-indigo-600'
                  : 'bg-gray-50 text-gray-700 border-gray-200'
              }`}
            >
              逐镜英文提示词 ({tpl.shot_prompts.length})
            </button>
            <button
              type="button"
              data-testid="vs-stage6-tab-checklist"
              onClick={() =>
                setPreviewTab(prev =>
                  prev === 'checklist' ? 'none' : 'checklist',
                )
              }
              className={`px-2 py-1 rounded border ${
                previewTab === 'checklist'
                  ? 'bg-indigo-600 text-white border-indigo-600'
                  : 'bg-gray-50 text-gray-700 border-gray-200'
              }`}
            >
              20 列中文执行校对单 ({tpl.checklist_columns.length} 列)
            </button>
            <button
              type="button"
              data-testid="vs-stage6-tab-refs"
              onClick={() =>
                setPreviewTab(prev => (prev === 'refs' ? 'none' : 'refs'))
              }
              className={`px-2 py-1 rounded border ${
                previewTab === 'refs'
                  ? 'bg-indigo-600 text-white border-indigo-600'
                  : 'bg-gray-50 text-gray-700 border-gray-200'
              }`}
            >
              参考图分组顺序 ({tpl.reference_order.length})
            </button>
          </div>

          {previewTab === 'shots' && (
            <div className="space-y-1.5 max-h-60 overflow-y-auto">
              {tpl.shot_prompts.map(sp => (
                <div
                  key={sp.shot_id}
                  className="p-2 rounded bg-gray-50 border border-gray-200 space-y-0.5"
                >
                  <div className="font-semibold text-gray-800">
                    {sp.shot_id} ({sp.start_sec}s–{sp.end_sec}s) · {sp.lip_sync} · 参考图：{sp.ref_order}
                  </div>
                  <div className="font-mono text-gray-700">{sp.prompt_en}</div>
                </div>
              ))}
            </div>
          )}

          {previewTab === 'checklist' && (
            <div className="overflow-x-auto max-h-64 border border-gray-200 rounded">
              <table className="min-w-full text-[11px] border-collapse">
                <thead>
                  <tr className="bg-gray-50">
                    {tpl.checklist_columns.map(col => (
                      <th
                        key={col}
                        className="p-1.5 border-b border-gray-200 whitespace-nowrap text-left font-medium text-gray-700"
                      >
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {tpl.checklist_rows.map((row, idx) => (
                    <tr key={idx} className="odd:bg-white even:bg-gray-50/50">
                      {tpl.checklist_columns.map(col => (
                        <td
                          key={col}
                          className="p-1.5 border-b border-gray-100 align-top min-w-[90px] max-w-[220px]"
                        >
                          {row[col] ?? '无'}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {previewTab === 'refs' && (
            <ul className="space-y-1 max-h-56 overflow-y-auto">
              {tpl.reference_order.map(ref => (
                <li
                  key={`${ref.order}-${ref.archive_path}`}
                  className="px-2 py-1 rounded bg-gray-50 border border-gray-200 flex items-center justify-between gap-2"
                >
                  <span>
                    <strong>#{String(ref.order).padStart(2, '0')}</strong> [{ref.group_label}] {ref.label}
                  </span>
                  <code className="text-[10px] text-gray-500">
                    {ref.archive_path}
                  </code>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  )
}
