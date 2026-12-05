import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { StoryboardShot, VideoProject } from '../../videoStudioTypes'
import {
  buildDualTrackMarkdown,
  downloadText,
  scriptToolsApi,
  STAGE2_CHECK_KEYS,
  STAGE2_CHECK_LABELS,
  type ScriptNineChecksReport,
} from './scriptToolsApi'

export interface ScriptChecksAndExportBarProps {
  project: VideoProject
  summary: string
  voiceoverScript: string
  shots: StoryboardShot[]
  model?: string
  repairMaxRounds: number
  busy: boolean
  onScriptRepaired?: (updated: VideoProject) => void
}

function shotsEqual(a: StoryboardShot[], b: StoryboardShot[]): boolean {
  if (a.length !== b.length) return false
  return a.every((s, idx) => {
    const o = b[idx]
    return (
      (s.shot_id ?? '') === (o.shot_id ?? '') &&
      s.shot_index === o.shot_index &&
      s.duration_sec === o.duration_sec &&
      s.camera_move === o.camera_move &&
      s.visual_prompt === o.visual_prompt &&
      s.spoken_line === o.spoken_line &&
      s.subtitle_text === o.subtitle_text &&
      (s.image_asset_id ?? null) === (o.image_asset_id ?? null)
    )
  })
}

export function ScriptChecksAndExportBar({
  project,
  summary,
  voiceoverScript,
  shots,
  model,
  repairMaxRounds,
  busy,
  onScriptRepaired,
}: ScriptChecksAndExportBarProps) {
  const { t } = useTranslation()
  const [enableModelReview, setEnableModelReview] = useState(false)
  const [checking, setChecking] = useState(false)
  const [repairing, setRepairing] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [report, setReport] = useState<ScriptNineChecksReport | null>(null)
  const [statusMessage, setStatusMessage] = useState<string>('')
  const [errorMessage, setErrorMessage] = useState<string>('')
  const [previewMarkdown, setPreviewMarkdown] = useState<string | null>(null)

  const hasContent = Boolean(
    summary.trim() || voiceoverScript.trim() || shots.length > 0,
  )
  const hasUnsavedChanges =
    summary !== project.script.summary ||
    voiceoverScript !== project.script.voiceover_script ||
    !shotsEqual(shots, project.script.shots)

  const resolveMarkdown = async (): Promise<{ markdown: string; filename: string }> => {
    if (!hasUnsavedChanges) {
      const payload = await scriptToolsApi.exportMarkdown(project.id)
      return { markdown: payload.markdown, filename: payload.filename }
    }
    return {
      markdown: buildDualTrackMarkdown(project, {
        summary,
        voiceover_script: voiceoverScript,
        shots,
      }),
      filename: `${project.id}-storyboard-script.md`,
    }
  }

  const handleCopyMarkdown = async () => {
    if (!hasContent) return
    setExporting(true)
    setErrorMessage('')
    setStatusMessage('')
    try {
      const { markdown } = await resolveMarkdown()
      if (!navigator.clipboard?.writeText) {
        throw new Error('当前环境不支持剪贴板写入，请使用下载 .md')
      }
      await navigator.clipboard.writeText(markdown)
      setStatusMessage(
        t('videoStudio.export.copied', '已复制 19 列视轨 + 15 列听轨双表 Markdown'),
      )
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : String(err))
    } finally {
      setExporting(false)
    }
  }

  const handleDownloadMarkdown = async () => {
    if (!hasContent) return
    setExporting(true)
    setErrorMessage('')
    setStatusMessage('')
    try {
      const { markdown, filename } = await resolveMarkdown()
      downloadText(filename, markdown, 'text/markdown;charset=utf-8')
      setStatusMessage(t('videoStudio.export.downloaded', { defaultValue: '已下载 {{filename}}', filename }))
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : String(err))
    } finally {
      setExporting(false)
    }
  }

  const handleTogglePreview = async () => {
    if (previewMarkdown !== null) {
      setPreviewMarkdown(null)
      return
    }
    if (!hasContent) return
    setExporting(true)
    setErrorMessage('')
    try {
      const { markdown } = await resolveMarkdown()
      setPreviewMarkdown(markdown)
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : String(err))
    } finally {
      setExporting(false)
    }
  }

  const handleRunChecks = async (autoRepair = false) => {
    if (autoRepair) setRepairing(true)
    else setChecking(true)
    setErrorMessage('')
    setStatusMessage('')
    try {
      const res = await scriptToolsApi.runChecks(project.id, {
        enable_model_review: enableModelReview,
        model: model || undefined,
        auto_repair: autoRepair,
        repair_max_rounds: repairMaxRounds,
        summary,
        voiceover_script: voiceoverScript,
        shots,
      })
      setReport(res.report)
      if (res.repaired && res.project?.script) {
        onScriptRepaired?.(res.project)
        setStatusMessage(
          t(
            'videoStudio.checks.repairedSuccess',
            { defaultValue: '已完成 {{rounds}} 轮局部修复，请重新确认文案', rounds: res.repair_rounds_used },
          ),
        )
      } else {
        setStatusMessage(res.report.summary)
      }
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : String(err))
    } finally {
      setChecking(false)
      setRepairing(false)
    }
  }

  const itemsByKey = new Map(report?.items.map(it => [it.key, it]) ?? [])

  return (
    <div className="p-3 rounded-lg bg-slate-50/80 border border-slate-200 space-y-2.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-gray-800">
            {t('videoStudio.checks.title', '改写九项自检 & 双表 Markdown 导出')}
          </span>
          {report && (
            <span
              data-testid="vs-nine-checks-summary"
              className={`px-2 py-0.5 rounded text-[11px] font-medium ${
                report.ok
                  ? 'bg-emerald-100 text-emerald-800'
                  : 'bg-amber-100 text-amber-800'
              }`}
            >
              {report.passed_count}/{report.total_count} 通过
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            data-testid="vs-run-nine-checks-btn"
            disabled={busy || checking || repairing}
            onClick={() => void handleRunChecks(false)}
            className="px-2.5 py-1 text-[11px] font-medium bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 disabled:opacity-50"
          >
            {checking
              ? t('videoStudio.checks.running', '自检中…')
              : t('videoStudio.checks.runBtn', '运行九项自检')}
          </button>
          {report && !report.ok && (
            <button
              type="button"
              data-testid="vs-repair-nine-checks-btn"
              disabled={busy || checking || repairing}
              onClick={() => void handleRunChecks(true)}
              className="px-2.5 py-1 text-[11px] font-medium bg-amber-600 text-white rounded hover:bg-amber-700 disabled:opacity-50"
            >
              {repairing
                ? t('videoStudio.checks.repairing', '局部修复中…')
                : t('videoStudio.checks.repairBtn', '修复未通过项')}
            </button>
          )}
          <button
            type="button"
            data-testid="vs-copy-markdown-btn"
            disabled={busy || exporting || !hasContent}
            onClick={() => void handleCopyMarkdown()}
            className="px-2.5 py-1 text-[11px] font-medium bg-white text-gray-700 border border-gray-300 rounded hover:bg-gray-100 disabled:opacity-50"
          >
            {t('videoStudio.export.copyBtn', '复制 Markdown')}
          </button>
          <button
            type="button"
            data-testid="vs-download-markdown-btn"
            disabled={busy || exporting || !hasContent}
            onClick={() => void handleDownloadMarkdown()}
            className="px-2.5 py-1 text-[11px] font-medium bg-white text-gray-700 border border-gray-300 rounded hover:bg-gray-100 disabled:opacity-50"
          >
            {t('videoStudio.export.downloadBtn', '下载 .md')}
          </button>
          <button
            type="button"
            data-testid="vs-preview-markdown-btn"
            disabled={busy || exporting || !hasContent}
            onClick={() => void handleTogglePreview()}
            className="px-2 py-1 text-[11px] text-gray-600 hover:text-gray-900 disabled:opacity-50"
          >
            {previewMarkdown !== null
              ? t('videoStudio.export.hidePreview', '收起双表预览')
              : t('videoStudio.export.showPreview', '预览双表')}
          </button>
        </div>
      </div>

      <label className="inline-flex items-center gap-1.5 text-[11px] text-gray-600 cursor-pointer">
        <input
          type="checkbox"
          data-testid="vs-model-review-toggle"
          checked={enableModelReview}
          onChange={e => setEnableModelReview(e.target.checked)}
        />
        <span>
          {t(
            'videoStudio.checks.modelReviewLabel',
            '启用模型主观复核（真人口播风格 / 符合当前画面，默认关）',
          )}
        </span>
      </label>

      {statusMessage && (
        <div
          data-testid="vs-checks-status"
          className="text-[11px] text-emerald-700 bg-emerald-50 border border-emerald-200 rounded px-2.5 py-1"
        >
          {statusMessage}
        </div>
      )}

      {errorMessage && (
        <div
          role="alert"
          data-testid="vs-checks-error"
          className="text-[11px] text-rose-700 bg-rose-50 border border-rose-200 rounded px-2.5 py-1"
        >
          {errorMessage}
        </div>
      )}

      {report?.model_review_error && (
        <div className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded px-2.5 py-1">
          {report.model_review_error}
        </div>
      )}

      <div
        data-testid="vs-nine-checks-grid"
        className="grid grid-cols-1 sm:grid-cols-3 gap-1.5"
      >
        {STAGE2_CHECK_KEYS.map(key => {
          const item = itemsByKey.get(key)
          const label = STAGE2_CHECK_LABELS[key]
          const stateClass = !item
            ? 'bg-white border-gray-200 text-gray-600'
            : item.passed
              ? 'bg-emerald-50/70 border-emerald-200 text-emerald-900'
              : 'bg-rose-50/70 border-rose-200 text-rose-900'
          const icon = !item ? '○' : item.passed ? '✓' : '✗'
          return (
            <div
              key={key}
              data-testid={`vs-check-item-${key}`}
              className={`px-2 py-1.5 rounded border text-[11px] space-y-0.5 ${stateClass}`}
            >
              <div className="flex items-center justify-between gap-1 font-medium">
                <span>
                  {icon} {label}
                </span>
                {item && (
                  <span className="text-[10px] opacity-75">
                    {item.source === 'model' ? '模型复核' : '启发式'}
                  </span>
                )}
              </div>
              {item && <p className="text-[10px] leading-snug opacity-90">{item.reason}</p>}
            </div>
          )
        })}
      </div>

      {previewMarkdown !== null && (
        <pre
          data-testid="vs-markdown-preview"
          className="p-2.5 rounded bg-white border border-gray-200 text-[11px] font-mono overflow-x-auto max-h-60 whitespace-pre"
        >
          {previewMarkdown}
        </pre>
      )}
    </div>
  )
}
