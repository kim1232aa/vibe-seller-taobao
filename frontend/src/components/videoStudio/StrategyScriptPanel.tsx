import { useState } from 'react'
import { modelOptionLabel } from '../mainImageWorkbench/workbenchOptions'
import { ScriptChecksAndExportBar } from './ScriptChecksAndExportBar'
import { MuseStoryFrames } from './MuseStoryFrames'
import type {
  MarketingStrategyItem,
  PromptMode,
  StoryboardShot,
  StudioCatalog,
  VideoProject,
} from '../../videoStudioTypes'

export interface StrategyScriptPanelProps {
  project: VideoProject
  catalog: StudioCatalog | null
  busy: boolean
  extraInstructions?: string
  onExtraInstructionsChange?: (val: string) => void
  onProjectUpdated?: (project: VideoProject) => void
  onRecommendStrategies: () => Promise<MarketingStrategyItem[]>
  onGenerateScript: (opts: {
    model?: string
    strategy_id: string
    preset_slot_id: string
    style: string
    prompt_mode: PromptMode
    creative_prompt_key: string
    has_spoken_line?: boolean
    extra_instructions?: string
    repair_max_rounds?: number
  }) => Promise<void>
  onSaveScript: (payload: {
    summary: string
    voiceover_script: string
    shots: StoryboardShot[]
  }) => Promise<void>
  onConfirmScript: (note?: string) => Promise<void>
}

export function StrategyScriptPanel({
  project,
  catalog,
  busy,
  extraInstructions: controlledExtra,
  onExtraInstructionsChange,
  onProjectUpdated,
  onRecommendStrategies,
  onGenerateScript,
  onSaveScript,
  onConfirmScript,
}: StrategyScriptPanelProps) {
  const [strategyId, setStrategyId] = useState(project.strategy_id || 'auto')
  const [presetSlotId, setPresetSlotId] = useState(project.preset_slot_id || 'main_01')
  const [style, setStyle] = useState(project.style || '现代极简商业风')
  const [promptMode, setPromptMode] = useState<PromptMode>(
    project.prompt_mode || 'taobao_storyboard',
  )
  const [hasSpokenLine, setHasSpokenLine] = useState<boolean>(
    project.has_spoken_line ?? project.script.has_spoken_line ?? true,
  )
  const [modelOverride, setModelOverride] = useState<string | null>(null)
  const [repairMaxRounds, setRepairMaxRounds] = useState<number>(
    project.script.repair_max_rounds ?? 2,
  )
  const [localExtra, setLocalExtra] = useState('')
  const extraInstructions = controlledExtra ?? localExtra
  const setExtraInstructions = onExtraInstructionsChange ?? setLocalExtra
  const [recommended, setRecommended] = useState<MarketingStrategyItem[]>([])

  const [summary, setSummary] = useState(project.script.summary)
  const [voiceoverScript, setVoiceoverScript] = useState(project.script.voiceover_script)
  const [shots, setShots] = useState<StoryboardShot[]>(project.script.shots)
  const [confirmNote, setConfirmNote] = useState('')

  const model =
    modelOverride ??
    project.script.model_used ??
    catalog?.models.default_review_model ??
    ''

  const reviewModels = catalog?.models.review_models ?? []
  const scriptConfirmed = project.confirmations.script.confirmed

  const updateShot = (idx: number, patch: Partial<StoryboardShot>) => {
    setShots(prev => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }

  const addShot = () => {
    const defaultAsset = project.assets[shots.length % Math.max(1, project.assets.length)]?.asset_id ?? null
    setShots(prev => [
      ...prev,
      {
        shot_index: prev.length + 1,
        duration_sec: 3,
        camera_move: '推近特写',
        visual_prompt: '',
        spoken_line: '',
        subtitle_text: '',
        image_asset_id: defaultAsset,
      },
    ])
  }

  const removeShot = (idx: number) => {
    setShots(prev =>
      prev
        .filter((_, i) => i !== idx)
        .map((s, i) => ({ ...s, shot_index: i + 1 })),
    )
  }

  return (
    <section className="bg-white border border-gray-200 rounded-xl p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            2. 营销策略 / 视觉预设 / 分镜口播生成与编辑
          </h3>
          <p className="text-[11px] text-gray-500">
            调用已配置的多模态网关生成分镜与口播（无模型/无凭据将明确报错阻断，绝不伪造）。编辑后请重新人工确认文案。
          </p>
        </div>
        <span
          data-testid="vs-script-confirm-badge"
          className={`px-2 py-0.5 rounded text-[11px] font-medium ${
            scriptConfirmed
              ? 'bg-emerald-100 text-emerald-800'
              : 'bg-amber-100 text-amber-800'
          }`}
        >
          {scriptConfirmed ? '✓ 文案分镜已确认' : '待人工确认文案'}
        </span>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2 text-xs">
        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">营销策略组合</span>
          <div className="flex gap-1">
            <select
              aria-label="营销策略组合"
              data-testid="vs-strategy-select"
              value={strategyId}
              onChange={e => setStrategyId(e.target.value)}
              className="flex-1 min-w-0 px-2 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              <option value="auto">✨ 智能推荐匹配</option>
              {(catalog?.strategies ?? []).map(c => (
                <option key={c.id} value={c.id}>
                  #{c.num} {c.hook} · {c.formula}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => void onRecommendStrategies().then(setRecommended)}
              className="px-2 py-1 text-[11px] bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 whitespace-nowrap"
            >
              推荐
            </button>
          </div>
        </label>

        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">电商视觉预设</span>
          <select
            aria-label="电商视觉预设"
            data-testid="vs-preset-select"
            value={presetSlotId}
            onChange={e => setPresetSlotId(e.target.value)}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            {(catalog?.presets ?? []).map(p => (
              <option key={p.slot_id} value={p.slot_id}>
                {p.title}
              </option>
            ))}
          </select>
        </label>

        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">拍摄风格</span>
          <select
            aria-label="拍摄风格"
            value={style}
            onChange={e => setStyle(e.target.value)}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            {(catalog?.styles ?? []).map(s => (
              <option key={s.name} value={s.name}>
                {s.name}
              </option>
            ))}
          </select>
        </label>

        <label className="space-y-1">
          <span className="text-[11px] font-medium text-gray-700">分镜网关模型</span>
          <select
            aria-label="分镜网关模型"
            data-testid="vs-script-model-select"
            value={model}
            onChange={e => setModelOverride(e.target.value)}
            className="w-full px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            {reviewModels.length === 0 ? (
              <option value="">无可用模型（需先配置网关）</option>
            ) : (
              reviewModels.map(id => (
                <option key={id} value={id}>
                  {modelOptionLabel(id, catalog?.models.provider_names, catalog?.models.model_labels)}
                </option>
              ))
            )}
          </select>
        </label>
      </div>

      {recommended.length > 0 && (
        <div className="flex flex-wrap gap-1.5 p-2 rounded-lg bg-indigo-50/70 border border-indigo-100 text-[11px]">
          <span className="font-medium text-indigo-900">匹配推荐：</span>
          {recommended.map(r => (
            <button
              key={r.id}
              type="button"
              onClick={() => setStrategyId(r.id)}
              className={`px-2 py-0.5 rounded border ${
                strategyId === r.id
                  ? 'border-indigo-600 bg-indigo-600 text-white'
                  : 'border-indigo-200 bg-white text-indigo-800 hover:bg-indigo-50'
              }`}
            >
              #{r.num} {r.hook}（{r.formula}）
            </button>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label="脚本与提示词模式"
          data-testid="vs-prompt-mode-select"
          value={promptMode}
          onChange={e => setPromptMode(e.target.value as PromptMode)}
          className="px-2.5 py-1.5 text-xs border border-gray-300 rounded-md bg-white"
        >
          {(
            catalog?.prompt_modes ?? [
              {
                id: 'taobao_storyboard',
                label: '淘宝分镜与口播适配（营销组合 + 视觉预设）',
                contract: 'storyboard_voiceover',
              },
              {
                id: 'stage4_unified',
                label: '参考帧视觉反推与生图迁移（源 stage4_unified 全文合同）',
                contract: 'reverse_analysis_rewritten_prompt',
              },
              {
                id: 'muse_9image_reverse',
                label: 'Muse 多图反推与三段式脚本（源 muse_9image_reverse 全文合同）',
                contract: 'muse_three_segment_plan',
              },
              {
                id: 'muse_shot_locked_dialogue',
                label: 'Muse 锁定分镜对白执行（源 muse_shot_locked_dialogue 全文合同）',
                contract: 'muse_shot_locked_execution',
              },
            ]
          ).map(m => (
            <option key={m.id} value={m.id}>
              {m.label}
            </option>
          ))}
        </select>
        {promptMode.startsWith('muse_') && <MuseStoryFrames key={project.id} projectId={project.id} ratio={project.aspect_ratio === '1:1' ? '1:1' : '9:16'} busy={busy} />}
        <label className="inline-flex items-center gap-1.5 px-2 py-1 text-xs border border-gray-300 rounded-md bg-white cursor-pointer">
          <input
            type="checkbox"
            data-testid="vs-has-spoken-line-toggle"
            checked={hasSpokenLine}
            onChange={e => setHasSpokenLine(e.target.checked)}
          />
          <span>{hasSpokenLine ? '口播配音模式' : '纯动作无口播模式'}</span>
        </label>
        <select
          aria-label="自动修复上限"
          data-testid="vs-repair-rounds-select"
          value={repairMaxRounds}
          onChange={e => setRepairMaxRounds(Math.min(4, Math.max(0, Number(e.target.value))))}
          className="px-2 py-1.5 text-xs border border-gray-300 rounded-md bg-white"
        >
          <option value={0}>不自动修复 (0 轮)</option>
          <option value={1}>最多修复 1 轮</option>
          <option value={2}>最多修复 2 轮 (默认)</option>
          <option value={3}>最多修复 3 轮</option>
          <option value={4}>最多修复 4 轮 (上限)</option>
        </select>
        <input
          type="text"
          value={extraInstructions}
          onChange={e => setExtraInstructions(e.target.value)}
          placeholder="补充脚本要求（可选，如：前 3 秒突出材质对比）"
          className="flex-1 min-w-[200px] px-2.5 py-1.5 text-xs border border-gray-300 rounded-md"
        />
        <button
          type="button"
          data-testid="vs-generate-script-btn"
          disabled={busy || project.assets.length === 0}
          onClick={() =>
            void onGenerateScript({
              model: model || undefined,
              strategy_id: strategyId,
              preset_slot_id: presetSlotId,
              style,
              prompt_mode: promptMode,
              creative_prompt_key:
                promptMode === 'taobao_storyboard'
                  ? 'taobao_storyboard_adapter'
                  : promptMode,
              has_spoken_line: hasSpokenLine,
              extra_instructions: extraInstructions,
              repair_max_rounds: repairMaxRounds,
            })
          }
          className="px-3.5 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
        >
          {busy
            ? '生成中…'
            : promptMode === 'stage4_unified'
              ? 'AI 执行 stage4_unified 反推迁移'
              : promptMode === 'muse_9image_reverse'
                ? 'AI 生成 Muse 三段式脚本'
                : promptMode === 'muse_shot_locked_dialogue'
                  ? 'AI 执行 Muse 锁定对白方案'
                  : hasSpokenLine
                    ? 'AI 生成分镜与口播草稿'
                    : 'AI 生成纯动作视觉分镜'}
        </button>
      </div>

      {project.script.stage4_result && (
        <div
          data-testid="vs-stage4-result-card"
          className="p-2.5 rounded-lg bg-indigo-50/60 border border-indigo-200 text-[11px] text-indigo-950 space-y-1"
        >
          <div className="font-semibold">
            stage4_unified 合同输出（reverse_analysis + rewritten_prompt）
          </div>
          <div>
            <strong>英文生图提示词：</strong>
            {String(project.script.stage4_result.rewritten_prompt?.final_prompt_en ?? '')}
          </div>
          <div>
            <strong>中文提示词说明：</strong>
            {String(project.script.stage4_result.rewritten_prompt?.final_prompt_zh ?? '')}
          </div>
        </div>
      )}

      {project.script.muse_result && (
        <div
          data-testid="vs-muse-script-card"
          className="p-2.5 rounded-lg bg-violet-50/60 border border-violet-200 text-[11px] text-violet-950 space-y-1.5"
        >
          <div className="font-semibold">
            {project.script.creative_prompt_key} 三段式执行输出（storyline + voiceLock + segments）
          </div>
          <div>
            <strong>故事线：</strong>
            {project.script.muse_result.storyline}
          </div>
          <div>
            <strong>声线锁定：</strong>
            {project.script.muse_result.voice_lock}
          </div>
          <div className="space-y-1">
            {project.script.muse_result.segments.map((seg, sIdx) => (
              <div
                key={sIdx}
                className="p-1.5 rounded bg-white/80 border border-violet-200"
              >
                <strong>段 {String(seg.segment_index ?? sIdx + 1)} 锚定：</strong>
                {String(seg.visualAnchors ?? '')}
              </div>
            ))}
          </div>
        </div>
      )}

      {(project.script.repair_attempts?.length || project.script.repair_error_summary) ? (
        <div
          data-testid="vs-repair-report"
          className={`p-2.5 rounded-lg border text-[11px] space-y-1.5 ${
            project.script.repair_error_summary
              ? 'bg-rose-50 border-rose-200 text-rose-900'
              : 'bg-slate-50 border-slate-200 text-slate-800'
          }`}
        >
          <div className="flex items-center justify-between font-semibold">
            <span>
              结构化校验与局部修复轨迹（已修复 {project.script.repair_rounds_used ?? 0}/
              {project.script.repair_max_rounds ?? 2} 轮 · 共{' '}
              {project.script.repair_attempts?.length ?? 0} 次尝试）
            </span>
          </div>
          {project.script.repair_error_summary && (
            <div className="text-rose-700">{project.script.repair_error_summary}</div>
          )}
          <div className="space-y-1">
            {(project.script.repair_attempts ?? []).map(att => (
              <div
                key={att.attempt}
                className="px-2 py-1 rounded bg-white/80 border border-black/10 flex flex-wrap items-center justify-between gap-2"
              >
                <span>
                  #{att.attempt}（{att.kind === 'repair' ? `修复轮 ${att.round_index}` : '初次生成'}）·{' '}
                  {att.ok ? '✓ 通过' : '✗ 未通过'} · {Math.round(att.duration_ms)}ms
                </span>
                {att.model_error ? (
                  <span className="text-rose-700">{att.model_error}</span>
                ) : att.issues.length > 0 ? (
                  <span className="text-amber-800 truncate max-w-md">
                    {att.issues.map(i => `${i.code}@${i.path}`).join(', ')}
                  </span>
                ) : null}
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {project.script.strategy && (
        <div className="p-2.5 rounded-lg bg-gray-50 border border-gray-200 text-[11px] text-gray-700 space-y-1">
          <div>
            <strong>已选策略：</strong>#{project.script.strategy.num}{' '}
            {project.script.strategy.hook} + {project.script.strategy.pain} +{' '}
            {project.script.strategy.solution}（{project.script.strategy.formula}）
          </div>
          {project.script.preset && (
            <div className="truncate">
              <strong>预设提示词：</strong>
              {project.script.preset.title} · {project.script.preset.rendered_prompt}
            </div>
          )}
        </div>
      )}

      <div className="space-y-2">
        <label className="block space-y-1">
          <span className="text-[11px] font-medium text-gray-700">全片创意概述</span>
          <input
            type="text"
            data-testid="vs-script-summary-input"
            value={summary}
            onChange={e => setSummary(e.target.value)}
            placeholder="简述核心创意卖点结构"
            className="w-full px-2.5 py-1.5 text-xs border border-gray-300 rounded-md"
          />
        </label>

        <label className="block space-y-1">
          <span className="text-[11px] font-medium text-gray-700">
            完整口播脚本（将用于 TTS 配音与 SRT 字幕对齐）
          </span>
          <textarea
            rows={3}
            data-testid="vs-voiceover-textarea"
            value={voiceoverScript}
            onChange={e => setVoiceoverScript(e.target.value)}
            placeholder="输入或编辑中文口播文案…"
            className="w-full px-2.5 py-1.5 text-xs border border-gray-300 rounded-md"
          />
        </label>

        <div className="flex items-center justify-between">
          <span className="text-[11px] font-medium text-gray-700">
            分镜表（{shots.length} 镜）
          </span>
          <button
            type="button"
            onClick={addShot}
            className="px-2 py-1 text-[11px] bg-gray-100 hover:bg-gray-200 text-gray-700 rounded"
          >
            ＋ 添加镜头
          </button>
        </div>

        {shots.length > 0 && (
          <div className="space-y-2">
            {shots.map((shot, idx) => (
              <div
                key={idx}
                className="p-2.5 rounded-lg border border-gray-200 bg-gray-50/70 space-y-2 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-indigo-700">
                    {shot.shot_id || `S${idx + 1}`} (#{idx + 1})
                  </span>
                  {shot.start_sec !== undefined && shot.end_sec !== undefined && (
                    <span className="text-[11px] text-gray-500">
                      {shot.start_sec}s–{shot.end_sec}s
                    </span>
                  )}
                  <label className="inline-flex items-center gap-1 text-[11px]">
                    <span>时长(s)</span>
                    <input
                      type="number"
                      min={0.5}
                      max={30}
                      step={0.5}
                      value={shot.duration_sec}
                      onChange={e =>
                        updateShot(idx, { duration_sec: Number(e.target.value) || 3 })
                      }
                      className="w-16 px-1.5 py-1 border border-gray-300 rounded bg-white"
                    />
                  </label>
                  <input
                    type="text"
                    value={shot.camera_move}
                    onChange={e => updateShot(idx, { camera_move: e.target.value })}
                    placeholder="景别/运镜"
                    className="w-32 px-2 py-1 text-[11px] border border-gray-300 rounded bg-white"
                  />
                  <select
                    aria-label={`镜头 ${idx + 1} 关联图片`}
                    value={shot.image_asset_id ?? ''}
                    onChange={e =>
                      updateShot(idx, { image_asset_id: e.target.value || null })
                    }
                    className="px-2 py-1 text-[11px] border border-gray-300 rounded bg-white"
                  >
                    <option value="">自动使用首张确认图</option>
                    {project.assets.map((a, aIdx) => (
                      <option key={a.asset_id} value={a.asset_id}>
                        图#{aIdx + 1} {a.source_name || a.filename}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={() => removeShot(idx)}
                    className="ml-auto text-[11px] text-rose-600 hover:underline"
                  >
                    删除镜头
                  </button>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <input
                    type="text"
                    value={shot.spoken_line}
                    onChange={e => updateShot(idx, { spoken_line: e.target.value })}
                    placeholder="本镜口播台词"
                    className="px-2 py-1 text-xs border border-gray-300 rounded bg-white"
                  />
                  <input
                    type="text"
                    value={shot.visual_prompt}
                    onChange={e => updateShot(idx, { visual_prompt: e.target.value })}
                    placeholder="画面提示词描述"
                    className="px-2 py-1 text-xs border border-gray-300 rounded bg-white"
                  />
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <ScriptChecksAndExportBar
        project={project}
        summary={summary}
        voiceoverScript={voiceoverScript}
        shots={shots}
        model={model}
        repairMaxRounds={repairMaxRounds}
        busy={busy}
        onScriptRepaired={updated => {
          setSummary(updated.script.summary)
          setVoiceoverScript(updated.script.voiceover_script)
          setShots(updated.script.shots)
          onProjectUpdated?.(updated)
        }}
      />

      <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-gray-100">
        <input
          type="text"
          value={confirmNote}
          onChange={e => setConfirmNote(e.target.value)}
          placeholder="文案确认备注（可选）"
          className="flex-1 min-w-[180px] px-2.5 py-1.5 text-xs border border-gray-300 rounded-md"
        />
        <div className="flex items-center gap-2">
          <button
            type="button"
            data-testid="vs-save-script-btn"
            disabled={busy}
            onClick={() =>
              void onSaveScript({
                summary,
                voiceover_script: voiceoverScript,
                shots,
              })
            }
            className="px-3 py-1.5 text-xs font-medium text-indigo-700 bg-indigo-50 border border-indigo-200 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
          >
            保存脚本修改
          </button>
          <button
            type="button"
            data-testid="vs-confirm-script-btn"
            disabled={busy || (!voiceoverScript.trim() && shots.length === 0)}
            onClick={() => void onConfirmScript(confirmNote || undefined)}
            className={`px-4 py-1.5 text-xs font-medium rounded-lg disabled:opacity-50 ${
              scriptConfirmed
                ? 'bg-emerald-600 text-white hover:bg-emerald-700'
                : 'bg-indigo-600 text-white hover:bg-indigo-700'
            }`}
          >
            {scriptConfirmed ? '重新确认文案与分镜' : '确认文案与分镜'}
          </button>
        </div>
      </div>
    </section>
  )
}
