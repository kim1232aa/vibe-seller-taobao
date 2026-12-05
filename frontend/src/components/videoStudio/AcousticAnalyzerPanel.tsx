import { useRef, useState } from 'react'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type {
  AcousticAnalysisResult,
  MediaMetadata,
  VideoProject,
} from '../../videoStudioTypes'

export interface AcousticAnalyzerPanelProps {
  project: VideoProject
  busy: boolean
  onApplyToScript: (summaryText: string) => void
  onProjectUpdated: (project: VideoProject) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

export function AcousticAnalyzerPanel({
  project,
  busy,
  onApplyToScript,
  onProjectUpdated,
  onNotice,
}: AcousticAnalyzerPanelProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [localPath, setLocalPath] = useState('')
  const [srtText, setSrtText] = useState('')
  const [sliceSeconds, setSliceSeconds] = useState(3)
  const [probedMeta, setProbedMeta] = useState<MediaMetadata | null>(null)
  const [result, setResult] = useState<AcousticAnalysisResult | null>(
    project.acoustic_analysis ?? null,
  )
  const [running, setRunning] = useState(false)

  const effectiveResult = result ?? project.acoustic_analysis ?? null
  const hasProjectMedia = Boolean(
    project.tts.mp3_rel_path || project.video.rel_path,
  )

  const handleProbePath = async () => {
    const clean = localPath.trim()
    if (!clean) return
    setRunning(true)
    try {
      const meta = await videoStudioApi.probeMedia(clean)
      setProbedMeta(meta)
      onNotice({
        type: 'info',
        text: `媒体探测成功：${meta.width}×${meta.height} · ${meta.duration}s`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setRunning(false)
    }
  }

  const handleAnalyzePath = async () => {
    const clean = localPath.trim()
    if (!clean) return
    setRunning(true)
    try {
      const res = await videoStudioApi.analyzeAcousticPath({
        path: clean,
        project_id: project.id,
        srt_text: srtText.trim() || undefined,
        slice_seconds: sliceSeconds,
      })
      setResult(res)
      onProjectUpdated({ ...project, acoustic_analysis: res })
      onNotice({
        type: 'success',
        text: `声学分析完成：${res.dialogue_type}（共 ${res.sentences.length} 句）`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setRunning(false)
    }
  }

  const handleUploadFile = async (file: File | undefined) => {
    if (!file) return
    setRunning(true)
    try {
      const res = await videoStudioApi.analyzeAcousticUpload(file, {
        srt_text: srtText.trim() || undefined,
        project_id: project.id,
        slice_seconds: sliceSeconds,
      })
      setResult(res)
      onProjectUpdated({ ...project, acoustic_analysis: res })
      onNotice({
        type: 'success',
        text: `声学分析完成：${res.dialogue_type}（共 ${res.sentences.length} 句）`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setRunning(false)
    }
  }

  const handleAnalyzeProject = async () => {
    setRunning(true)
    try {
      const res = await videoStudioApi.analyzeProjectAcoustic(project.id, {
        source: 'auto',
        slice_seconds: sliceSeconds,
      })
      setResult(res)
      onProjectUpdated({ ...project, acoustic_analysis: res })
      onNotice({
        type: 'success',
        text: `当前项目音轨分析完成：${res.dialogue_type}（${res.sentences.length} 句）`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setRunning(false)
    }
  }

  const handleApplyToScript = () => {
    if (!effectiveResult) return
    const topSentences = effectiveResult.sentences
      .slice(0, 6)
      .map(
        s =>
          `${s.sentence_id}(${s.start_sec}-${s.end_sec},${s.gender},${s.speech_pace},${s.audio_emotion})`,
      )
      .join('；')
    const text = `参考口播声学节奏（${effectiveResult.summary}）：${topSentences}`
    onApplyToScript(text)
    onNotice({
      type: 'info',
      text: '已将声学语速与分段参考填入下方脚本补充要求',
    })
  }

  return (
    <section
      data-testid="vs-acoustic-panel"
      className="bg-white border border-gray-200 rounded-xl p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            1.5 参考视频/音频声学节奏分析（FFmpeg + NumPy）
          </h3>
          <p className="text-[11px] text-gray-500">
            提取音轨基频 (F0)、男女声段、语速节奏（快/中/慢）与情绪强度，可用于口播脚本节奏参考。
          </p>
        </div>
        {effectiveResult && (
          <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-indigo-50 text-indigo-700">
            {effectiveResult.dialogue_type} · {effectiveResult.sentences.length} 句
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <input
          ref={fileInputRef}
          type="file"
          data-testid="vs-acoustic-file-input"
          accept="video/mp4,video/quicktime,video/webm,audio/mpeg,audio/wav,audio/mp4,.mp4,.mov,.webm,.mkv,.mp3,.wav,.m4a"
          onChange={e => {
            const f = e.target.files?.[0]
            e.target.value = ''
            void handleUploadFile(f)
          }}
          className="hidden"
        />
        <button
          type="button"
          data-testid="vs-acoustic-upload-btn"
          disabled={busy || running}
          onClick={() => fileInputRef.current?.click()}
          className="px-3 py-1.5 text-xs font-medium bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
        >
          {running ? '分析中…' : '上传参考音/视频分析'}
        </button>

        <div className="flex items-center gap-1.5 flex-1 min-w-[240px]">
          <input
            type="text"
            data-testid="vs-acoustic-path-input"
            value={localPath}
            onChange={e => setLocalPath(e.target.value)}
            placeholder="或输入安全路径音视频（如 stores/tb/ref.mp4）"
            className="flex-1 px-2.5 py-1.5 text-xs border border-gray-300 rounded-lg"
          />
          <button
            type="button"
            data-testid="vs-probe-media-btn"
            disabled={busy || running || !localPath.trim()}
            onClick={() => void handleProbePath()}
            className="px-2.5 py-1.5 text-xs border border-gray-300 rounded-lg bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50 whitespace-nowrap"
          >
            探测媒体
          </button>
          <button
            type="button"
            data-testid="vs-acoustic-analyze-path-btn"
            disabled={busy || running || !localPath.trim()}
            onClick={() => void handleAnalyzePath()}
            className="px-2.5 py-1.5 text-xs bg-white border border-indigo-300 text-indigo-700 rounded-lg hover:bg-indigo-50 disabled:opacity-50 whitespace-nowrap"
          >
            路径声学分析
          </button>
        </div>

        <button
          type="button"
          data-testid="vs-acoustic-analyze-project-btn"
          disabled={busy || running || !hasProjectMedia}
          onClick={() => void handleAnalyzeProject()}
          className="px-2.5 py-1.5 text-xs border border-gray-300 rounded-lg bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
        >
          分析本项目配音/成片
        </button>
      </div>

      {probedMeta && (
        <div
          data-testid="vs-probed-media-card"
          className="p-2 rounded bg-gray-50 border border-gray-200 text-[11px] text-gray-700 flex flex-wrap gap-3"
        >
          <span>分辨率：{probedMeta.width}×{probedMeta.height} ({probedMeta.aspect})</span>
          <span>时长：{probedMeta.duration}s</span>
          <span>编码：{probedMeta.vcodec || '—'} / {probedMeta.acodec || '无音轨'}</span>
          <span>帧率：{probedMeta.fps ?? '—'} fps</span>
        </div>
      )}

      <details className="text-[11px] text-gray-600">
        <summary className="cursor-pointer select-none hover:text-gray-900">
          高级选项：自定义 SRT 字幕分段或时间切片窗口（默认按 {sliceSeconds}s 自动切分）
        </summary>
        <div className="mt-2 space-y-2 p-2.5 rounded bg-gray-50 border border-gray-200">
          <label className="inline-flex items-center gap-2">
            <span>自动切片时长（秒）：</span>
            <input
              type="number"
              min={0.5}
              max={30}
              step={0.5}
              value={sliceSeconds}
              onChange={e => setSliceSeconds(Number(e.target.value) || 3)}
              className="w-20 px-2 py-1 border border-gray-300 rounded bg-white"
            />
          </label>
          <textarea
            rows={3}
            value={srtText}
            onChange={e => setSrtText(e.target.value)}
            placeholder="可选：粘贴 SRT 字幕以按精确字幕句段分析语速与基频…"
            className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
          />
        </div>
      </details>

      {effectiveResult && (
        <div
          data-testid="vs-acoustic-result"
          className="p-3 rounded-lg bg-indigo-50/40 border border-indigo-200 space-y-2 text-[11px]"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-indigo-950 font-medium">
              {effectiveResult.summary}
            </div>
            <button
              type="button"
              data-testid="vs-acoustic-apply-btn"
              onClick={handleApplyToScript}
              className="px-2.5 py-1 bg-indigo-600 text-white rounded hover:bg-indigo-700"
            >
              填入脚本补充要求
            </button>
          </div>
          {effectiveResult.sentences.length > 0 && (
            <div className="overflow-x-auto max-h-48">
              <table className="w-full text-left border-collapse text-[11px]">
                <thead>
                  <tr className="border-b border-indigo-200 text-indigo-900">
                    <th className="py-1 pr-2">句号</th>
                    <th className="py-1 pr-2">时间段</th>
                    <th className="py-1 pr-2">声线/性别</th>
                    <th className="py-1 pr-2">F0 (Hz)</th>
                    <th className="py-1 pr-2">语速</th>
                    <th className="py-1 pr-2">情绪</th>
                    <th className="py-1">台词</th>
                  </tr>
                </thead>
                <tbody>
                  {effectiveResult.sentences.map(s => (
                    <tr
                      key={s.sentence_id}
                      className="border-b border-indigo-100/70 text-gray-800"
                    >
                      <td className="py-1 pr-2 font-mono">{s.sentence_id}</td>
                      <td className="py-1 pr-2 font-mono whitespace-nowrap">
                        {s.start_sec}–{s.end_sec}
                      </td>
                      <td className="py-1 pr-2 whitespace-nowrap">
                        {s.gender} ({s.voice_id})
                      </td>
                      <td className="py-1 pr-2">{s.f0_hz}</td>
                      <td className="py-1 pr-2">{s.speech_pace}</td>
                      <td className="py-1 pr-2">
                        {s.audio_emotion}({s.emotion_intensity})
                      </td>
                      <td className="py-1 max-w-xs truncate">{s.text || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
