import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  clampSlotImageSize,
  describeSizeProfile,
  listAspectOptions,
  listResolutionOptions,
  PROFILE_SEEDANCE_VIDEO,
} from '../../constants/modelImageSizes'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type {
  AspectRatio,
  StudioCatalog,
  VideoApiModelCapability,
  VideoComposeMode,
  VideoProject,
  VideoResolution,
} from '../../videoStudioTypes'
import { MuseThreeSegmentPanel } from './MuseThreeSegmentPanel'
import { RemoteVideoVersions } from './RemoteVideoVersions'
import {
  formatDurationRangeText,
  getDurationOptionsForModel,
  getRatioOptionsForModel,
  resolveEffectiveProtocol,
  resolveRemoteVideoModels,
} from './videoModelOptions'

export interface SynthesisDraftPanelProps {
  project: VideoProject
  catalog: StudioCatalog | null
  busy: boolean
  onGenerateTts: (payload: { voice: string; rate: string }) => Promise<void>
  onComposeVideo: (payload: {
    mode: VideoComposeMode
    aspect_ratio: AspectRatio
    resolution: VideoResolution
    include_audio: boolean
  }) => Promise<void>
  onProbeVideo: () => Promise<void>
  onCreateDraft: (payload: {
    draft_name: string
    mode?: 'auto' | 'seedance' | 'muse'
    export_zip: boolean
    install_into_editor: boolean
    allow_replace: boolean
  }) => Promise<void>
  onConfirmOutput: (payload: {
    confirm_video: boolean
    confirm_draft: boolean
    note?: string
  }) => Promise<void>
  onProjectUpdated?: (project: VideoProject) => void
  onNotice?: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

export function SynthesisDraftPanel({
  project,
  catalog,
  busy,
  onGenerateTts,
  onComposeVideo,
  onProbeVideo,
  onCreateDraft,
  onConfirmOutput,
  onProjectUpdated,
  onNotice,
}: SynthesisDraftPanelProps) {
  const { t } = useTranslation()
  const [voice, setVoice] = useState(
    project.tts.voice || catalog?.default_voice || 'zh-CN-XiaoxiaoNeural',
  )
  const [rate, setRate] = useState(project.tts.rate || '+0%')
  const [aspectRatio, setAspectRatio] = useState<AspectRatio>(project.aspect_ratio)
  const [resolution, setResolution] = useState<VideoResolution>(project.resolution)
  const [includeAudio, setIncludeAudio] = useState(true)
  const [composeMode, setComposeMode] = useState<VideoComposeMode>('auto')
  const isCarousel = composeMode === 'carousel'
  const [draftName, setDraftName] = useState(project.draft.draft_name || '')
  const [draftMode, setDraftMode] = useState<'auto' | 'seedance' | 'muse'>('auto')
  const [exportZip, setExportZip] = useState(true)
  // Strictly false by default per requirement: auto-install into JianYing dir defaults to off.
  const [installIntoEditor, setInstallIntoEditor] = useState(false)
  const [allowReplace, setAllowReplace] = useState(false)
  const [confirmNote, setConfirmNote] = useState('')
  const musePanelRef = useRef<HTMLDivElement | null>(null)
  const museVideoInputRef = useRef<HTMLInputElement | null>(null)
  const [museLocalVideoPath, setMuseLocalVideoPath] = useState('')
  const [museLocalSrtPath, setMuseLocalSrtPath] = useState('')
  const [museGroupInput, setMuseGroupInput] = useState(
    project.muse?.group?.id || '',
  )
  const [importingMuse, setImportingMuse] = useState(false)
  const [fetchedVideoModels, setFetchedVideoModels] = useState<VideoApiModelCapability[] | null>(null)
  const [fetchingVideoModels, setFetchingVideoModels] = useState(false)
  const userTouchedRemoteRef = useRef(false)
  const initialVideoModels = resolveRemoteVideoModels(catalog, null)
  const initialRemoteModel =
    (catalog?.video_api?.default_model &&
    catalog.video_api.default_model !== 'taobao-main-video'
      ? catalog.video_api.default_model
      : catalog?.video_api?.models?.[0]?.id) || 'seedance-2.5'
  const initialRatioOptions = getRatioOptionsForModel(
    initialRemoteModel,
    initialVideoModels,
    catalog?.video_api?.protocol,
  )
  const initialDurationInfo = getDurationOptionsForModel(
    initialRemoteModel,
    initialVideoModels,
    catalog?.video_api?.protocol,
  )
  const [remoteModel, setRemoteModel] = useState<string>(initialRemoteModel)
  const [remoteRatio, setRemoteRatio] = useState<string>(
    initialRatioOptions.includes('9:16') ? '9:16' : (initialRatioOptions[0] ?? '9:16'),
  )
  const [remoteDuration, setRemoteDuration] = useState<string>(
    initialDurationInfo.defaultDuration,
  )
  const [seedanceTaskId, setSeedanceTaskId] = useState('')
  const [seedanceStatus, setSeedanceStatus] = useState<'' | 'run' | 'done' | 'failed'>('')
  const [seedanceMessage, setSeedanceMessage] = useState('')
  const [submittingSeedance, setSubmittingSeedance] = useState(false)

  const remoteModels = resolveRemoteVideoModels(catalog, fetchedVideoModels)
  const videoProtocol = catalog?.video_api?.protocol
  const remoteRatioOptions = getRatioOptionsForModel(
    remoteModel,
    remoteModels,
    videoProtocol,
  )
  const remoteDurationInfo = getDurationOptionsForModel(
    remoteModel,
    remoteModels,
    videoProtocol,
  )
  const effectiveRemoteProto = resolveEffectiveProtocol(remoteModel, videoProtocol)

  useEffect(() => {
    if (userTouchedRemoteRef.current) return
    const nextModel =
      (catalog?.video_api?.default_model &&
      catalog.video_api.default_model !== 'taobao-main-video'
        ? catalog.video_api.default_model
        : catalog?.video_api?.models?.[0]?.id) || ''
    if (!nextModel) return
    const models = resolveRemoteVideoModels(catalog, fetchedVideoModels)
    const nextRatios = getRatioOptionsForModel(nextModel, models, catalog?.video_api?.protocol)
    const nextDur = getDurationOptionsForModel(nextModel, models, catalog?.video_api?.protocol)
    setRemoteModel(nextModel)
    setRemoteRatio(prev => (nextRatios.includes(prev) ? prev : (nextRatios[0] ?? '9:16')))
    setRemoteDuration(prev => (nextDur.options.includes(prev) ? prev : nextDur.defaultDuration))
  }, [catalog, fetchedVideoModels])

  const handleRemoteModelChange = (nextModel: string) => {
    userTouchedRemoteRef.current = true
    setRemoteModel(nextModel)
    const nextRatios = getRatioOptionsForModel(nextModel, remoteModels, videoProtocol)
    if (!nextRatios.includes(remoteRatio)) {
      setRemoteRatio(nextRatios[0] ?? '9:16')
    }
    const nextDur = getDurationOptionsForModel(nextModel, remoteModels, videoProtocol)
    if (!nextDur.options.includes(remoteDuration)) {
      setRemoteDuration(nextDur.defaultDuration)
    }
  }

  const handleFetchRemoteModels = async () => {
    setFetchingVideoModels(true)
    try {
      const res = await videoStudioApi.getVideoApiModels()
      const list = Array.isArray(res?.models) ? res.models : []
      setFetchedVideoModels(list)
      if (list.length > 0) {
        const picked =
          !userTouchedRemoteRef.current
            ? (catalog?.video_api?.default_model &&
              catalog.video_api.default_model !== 'taobao-main-video'
                ? catalog.video_api.default_model
                : list[0].id)
            : remoteModel
        setRemoteModel(picked)
        const nextRatios = getRatioOptionsForModel(picked, list, res.protocol ?? videoProtocol)
        if (!nextRatios.includes(remoteRatio)) {
          setRemoteRatio(nextRatios[0] ?? '9:16')
        }
        const nextDur = getDurationOptionsForModel(picked, list, res.protocol ?? videoProtocol)
        if (!nextDur.options.includes(remoteDuration)) {
          setRemoteDuration(nextDur.defaultDuration)
        }
        onNotice?.({
          type: 'success',
          text: t('videoStudio.stage7.fetchedCount', {
            defaultValue: `已获取 ${list.length} 个视频模型`,
            count: list.length,
          }),
        })
      } else {
        onNotice?.({
          type: 'info',
          text: t('videoStudio.stage7.fetchedEmpty', {
            defaultValue: '未获取到可用视频模型，已保留兜底选项',
          }),
        })
      }
    } catch (error) {
      onNotice?.({ type: 'error', text: formatVideoStudioError(error) })
    } finally {
      setFetchingVideoModels(false)
    }
  }

  const imagesConfirmed = project.confirmations.images.confirmed
  const scriptConfirmed = project.confirmations.script.confirmed
  const outputConfirmed = project.confirmations.output.confirmed
  const museGroupId = project.muse?.group?.id || ''
  const hasValidMuse = Boolean(
    museGroupId &&
      project.muse?.group?.status === 'completed' &&
      project.muse?.merge?.status === 'done',
  )
  const hasAnyVideo = Boolean(project.video.rel_path || hasValidMuse)

  const draftSummary = (() => {
    if (!project.draft.summary_json) return null
    try {
      return JSON.parse(project.draft.summary_json) as {
        draft_name?: string
        has_video?: boolean
        has_audio?: boolean
        has_subtitles?: boolean
      }
    } catch {
      return null
    }
  })()

  const handleSeedanceSubmit = async () => {
    setSubmittingSeedance(true)
    setSeedanceMessage('')
    try {
      const submitted = await videoStudioApi.submitStage7(project.id, {
        model: remoteModel,
        ratio: remoteRatio,
        duration: remoteDuration,
      })
      setSeedanceTaskId(submitted.task_id)
      setSeedanceStatus('run')
      const tick = async () => {
        try {
          const next = await videoStudioApi.getStage7Status(project.id, submitted.task_id)
          if (next.status === 'done') {
            setSeedanceStatus('done')
            setSeedanceMessage(
              next.rel_path
                ? t('videoStudio.stage7.downloaded', {
                    defaultValue: `成片已下载：${next.rel_path}`,
                    path: next.rel_path,
                  })
                : t('videoStudio.stage7.generated', {
                    defaultValue: '成片已生成',
                  }),
            )
            await onProbeVideo()
            return
          }
          if (next.status === 'failed') {
            setSeedanceStatus('failed')
            setSeedanceMessage(
              next.message ||
                t('videoStudio.stage7.defaultFailed', {
                  defaultValue: '视频生成失败',
                }),
            )
            return
          }
          setSeedanceStatus('run')
          window.setTimeout(() => void tick(), 5000)
        } catch (error) {
          setSeedanceStatus('failed')
          setSeedanceMessage(formatVideoStudioError(error))
        }
      }
      window.setTimeout(() => void tick(), 3000)
    } catch (error) {
      setSeedanceStatus('failed')
      setSeedanceMessage(formatVideoStudioError(error))
    } finally {
      setSubmittingSeedance(false)
    }
  }

  const handleMuseUpload = async (file: File | undefined) => {
    if (!file) return
    setImportingMuse(true)
    try {
      const updated = await videoStudioApi.importMuseGroup(project.id, {
        video: file,
        group_id: museGroupInput.trim() || undefined,
      })
      onProjectUpdated?.(updated)
      onNotice?.({
        type: 'success',
        text: `已导入外部 Muse 分组产物 (${updated.muse?.group?.id ?? ''})`,
      })
    } catch (err) {
      onNotice?.({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setImportingMuse(false)
    }
  }

  const handleMuseLocalImport = async () => {
    const vPath = museLocalVideoPath.trim()
    if (!vPath) return
    setImportingMuse(true)
    try {
      const updated = await videoStudioApi.importMuseGroupLocal(project.id, {
        video_path: vPath,
        srt_path: museLocalSrtPath.trim() || undefined,
        group_id: museGroupInput.trim() || undefined,
      })
      onProjectUpdated?.(updated)
      setMuseLocalVideoPath('')
      setMuseLocalSrtPath('')
      onNotice?.({
        type: 'success',
        text: `已从安全路径导入外部 Muse 分组 (${updated.muse?.group?.id ?? ''})`,
      })
    } catch (err) {
      onNotice?.({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setImportingMuse(false)
    }
  }

  const videoResOptions = listResolutionOptions(PROFILE_SEEDANCE_VIDEO)
  const clampedSize = clampSlotImageSize(
    'doubao_seedance_2',
    aspectRatio,
    resolution === '1080p' ? '720p' : resolution,
    { kind: 'video' },
  )
  const aspectChoices = listAspectOptions(PROFILE_SEEDANCE_VIDEO, clampedSize.resolution)

  const meta = project.video.meta

  return (
    <section className="bg-white border border-gray-200 rounded-xl p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            3. TTS 配音 / FFmpeg 图片轮播式短视频合成 / 剪映草稿导出与最终确认
          </h3>
          <p className="text-[11px] text-gray-500">
            规格参考：{describeSizeProfile('doubao_seedance_2')} · {t('videoStudio.compose.localDescription', { defaultValue: '本机可合成无声运动轮播或静态幻灯片（可混入配音），不是云端 AI 图生视频 (I2V)。' })} 剪映导出默认不自动写入本机剪映目录。
          </p>
        </div>
        <span
          data-testid="vs-output-confirm-badge"
          className={`px-2 py-0.5 rounded text-[11px] font-medium ${
            outputConfirmed
              ? 'bg-emerald-100 text-emerald-800'
              : 'bg-amber-100 text-amber-800'
          }`}
        >
          {outputConfirmed ? '✓ 最终成片与草稿已确认' : '待最终成片/草稿确认'}
        </span>
      </div>

      {/* 3A: TTS Voiceover + SRT */}
      <div className="p-3 rounded-lg bg-gray-50 border border-gray-200 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-semibold text-gray-800">
            步骤 A · Edge-TTS 配音与 SRT 字幕
          </span>
          {!scriptConfirmed && (
            <span className="text-[11px] text-amber-700">需先确认文案分镜</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <label className="inline-flex items-center gap-1.5">
            <span className="text-gray-600">声线：</span>
            <select
              aria-label="TTS 声线"
              data-testid="vs-tts-voice-select"
              value={voice}
              onChange={e => setVoice(e.target.value)}
              className="px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              {(catalog?.voices ?? [{ key: 'zh-cn-xiaoxiao', id: 'zh-CN-XiaoxiaoNeural' }]).map(v => (
                <option key={v.id} value={v.id}>
                  {v.id}
                </option>
              ))}
            </select>
          </label>
          <label className="inline-flex items-center gap-1.5">
            <span className="text-gray-600">语速：</span>
            <select
              aria-label="TTS 语速"
              value={rate}
              onChange={e => setRate(e.target.value)}
              className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              <option value="-20%">-20%</option>
              <option value="-10%">-10%</option>
              <option value="+0%">正常 (+0%)</option>
              <option value="+10%">+10%</option>
              <option value="+20%">+20%</option>
            </select>
          </label>
          <button
            type="button"
            data-testid="vs-generate-tts-btn"
            disabled={busy || !scriptConfirmed}
            onClick={() => void onGenerateTts({ voice, rate })}
            className="px-3.5 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
          >
            生成 TTS 语音与 SRT
          </button>
        </div>

        {project.tts.mp3_download_url && (
          <div className="p-2.5 bg-white rounded-md border border-gray-200 space-y-2 text-[11px]">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-gray-700">
                已生成：{project.tts.voice} · 字幕 {project.tts.srt_cues_count} 条
                {project.tts.duration_sec !== null ? ` · 时长 ${project.tts.duration_sec}s` : ''}
              </span>
              <div className="flex items-center gap-2">
                <a
                  href={project.tts.mp3_download_url}
                  download
                  className="text-indigo-600 hover:underline"
                >
                  下载 MP3
                </a>
                {project.tts.srt_download_url && (
                  <a
                    href={project.tts.srt_download_url}
                    download
                    className="text-indigo-600 hover:underline"
                  >
                    下载 SRT
                  </a>
                )}
              </div>
            </div>
            <audio
              controls
              src={`${project.tts.mp3_download_url}&attachment=0`}
              className="w-full h-8"
            />
          </div>
        )}
      </div>

      {/* 3B: FFmpeg Compose + ffprobe */}
      <div className="p-3 rounded-lg bg-gray-50 border border-gray-200 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-semibold text-gray-800">
            {t('videoStudio.compose.title', { defaultValue: '步骤 B · 本机视频合成与 ffprobe 质检' })}
          </span>
          {(!imagesConfirmed || !scriptConfirmed) && (
            <span className="text-[11px] text-amber-700">需图片和文案均人工确认</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <label className="inline-flex items-center gap-1.5">
            <span className="text-gray-600">
              {t('videoStudio.compose.mode', { defaultValue: '合成模式' })}
            </span>
            <select
              value={composeMode}
              onChange={e => setComposeMode(e.target.value as VideoComposeMode)}
              className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              <option value="auto">
                {t('videoStudio.compose.auto', { defaultValue: '自动' })}
              </option>
              <option value="carousel">
                {t('videoStudio.compose.carousel', { defaultValue: '无声运动轮播' })}
              </option>
              <option value="static">
                {t('videoStudio.compose.static', { defaultValue: '静态幻灯片' })}
              </option>
            </select>
          </label>
          <label className="inline-flex items-center gap-1.5">
            <span className="text-gray-600">画幅：</span>
            <select
              aria-label="合成画幅"
              data-testid="vs-compose-ratio-select"
              value={isCarousel ? '3:4' : aspectRatio}
              disabled={isCarousel}
              onChange={e => setAspectRatio(e.target.value as AspectRatio)}
              className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              <option value="3:4">3:4 竖版主图</option>
              <option value="1:1">1:1 正方形主图</option>
              <option value="9:16">9:16 竖屏</option>
            </select>
          </label>
          <label className="inline-flex items-center gap-1.5">
            <span className="text-gray-600">清晰度：</span>
            <select
              aria-label="合成清晰度"
              value={isCarousel ? '1080p' : resolution}
              disabled={isCarousel}
              onChange={e => setResolution(e.target.value as VideoResolution)}
              className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              <option value="1080p">1080p 高清</option>
              {videoResOptions.map(r => (
                <option key={r.value} value={r.value}>
                  {r.label}
                </option>
              ))}
            </select>
          </label>
          <label className="inline-flex items-center gap-1 text-[11px] text-gray-700 cursor-pointer">
            <input
              type="checkbox"
              checked={!isCarousel && includeAudio}
              disabled={isCarousel}
              onChange={e => setIncludeAudio(e.target.checked)}
            />
            混入 TTS 配音
          </label>
          <span className="text-[11px] text-gray-400">
            {isCarousel
              ? '1080 × 1440 · 30 fps'
              : <>标准规格：{aspectChoices.find(a => a.aspect === clampedSize.aspect_ratio)?.label ?? aspectRatio}</>}
          </span>
          <button
            type="button"
            data-testid="vs-compose-video-btn"
            disabled={busy || !imagesConfirmed || !scriptConfirmed}
            onClick={() =>
              void onComposeVideo({
                mode: composeMode,
                aspect_ratio: isCarousel ? '3:4' : aspectRatio,
                resolution: isCarousel ? '1080p' : resolution,
                include_audio: !isCarousel && includeAudio,
              })
            }
            className="ml-auto px-3.5 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
          >
            合成 MP4 短视频
          </button>
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-gray-700">
          <span className="font-medium">
            {t('videoStudio.stage7.remoteTitle', {
              defaultValue: '视频接口出片（远程生成）',
            })}
          </span>
          <select
            aria-label={t('videoStudio.stage7.modelAria', {
              defaultValue: '远程视频模型',
            })}
            data-testid="vs-stage7-model-select"
            value={remoteModel}
            disabled={busy || submittingSeedance}
            onChange={e => handleRemoteModelChange(e.target.value)}
            className="px-2 py-1 border border-gray-300 rounded-md bg-white"
          >
            {remoteModels.map(item => (
              <option key={item.id} value={item.id}>
                {item.id}
              </option>
            ))}
            {!remoteModels.some(item => item.id === remoteModel) && (
              <option value={remoteModel}>{remoteModel}</option>
            )}
          </select>
          <button
            type="button"
            data-testid="vs-stage7-fetch-models-btn"
            disabled={busy || submittingSeedance || fetchingVideoModels}
            onClick={() => void handleFetchRemoteModels()}
            className="px-2 py-1 border border-gray-300 rounded-md bg-white hover:bg-gray-50 disabled:opacity-50"
          >
            {fetchingVideoModels
              ? t('videoStudio.stage7.fetchingModels', { defaultValue: '获取中…' })
              : t('videoStudio.stage7.fetchModels', { defaultValue: '获取模型' })}
          </button>
          <select
            aria-label={t('videoStudio.stage7.ratioAria', {
              defaultValue: '远程视频画幅',
            })}
            data-testid="vs-stage7-ratio-select"
            value={remoteRatio}
            disabled={busy || submittingSeedance}
            onChange={e => setRemoteRatio(e.target.value)}
            className="px-2 py-1 border border-gray-300 rounded-md bg-white"
          >
            {remoteRatioOptions.map(r => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
            {!remoteRatioOptions.includes(remoteRatio) && (
              <option value={remoteRatio}>
                {remoteRatio} ({t('videoStudio.stage7.unsupportedRatioTag', { defaultValue: '不支持' })})
              </option>
            )}
          </select>
          <select
            aria-label={t('videoStudio.stage7.durationAria', {
              defaultValue: '远程视频时长',
            })}
            data-testid="vs-stage7-duration-select"
            value={remoteDuration}
            disabled={busy || submittingSeedance}
            onChange={e => setRemoteDuration(e.target.value)}
            className="px-2 py-1 border border-gray-300 rounded-md bg-white"
          >
            {remoteDurationInfo.options.map(sec => (
              <option key={sec} value={sec}>
                {t('videoStudio.stage7.secondsUnit', {
                  defaultValue: `${sec} 秒`,
                  sec,
                })}
              </option>
            ))}
            {!remoteDurationInfo.options.includes(remoteDuration) && (
              <option value={remoteDuration}>
                {t('videoStudio.stage7.secondsUnit', {
                  defaultValue: `${remoteDuration} 秒`,
                  sec: remoteDuration,
                })}
              </option>
            )}
          </select>
          <button
            type="button"
            data-testid="vs-stage7-submit-btn"
            disabled={busy || submittingSeedance || (remoteModel !== 'muse-video' && !scriptConfirmed)}
            onClick={() => remoteModel === 'muse-video' ? musePanelRef.current?.scrollIntoView({ block: 'start' }) : void handleSeedanceSubmit()}
            className="px-3 py-1.5 text-xs font-medium bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50"
          >
            {submittingSeedance
              ? t('videoStudio.stage7.submitting', { defaultValue: '提交中…' })
              : remoteModel === 'muse-video' ? t('videoStudio.muse.openWorkflow') : t('videoStudio.stage7.submit', { defaultValue: '提交到视频接口' })}
          </button>
          {effectiveRemoteProto === 'openai_videos' && (
            <span className="text-[10px] text-gray-500">
              {t('videoStudio.stage7.openaiRatioHint', {
                defaultValue: 'OpenAI Videos 仅支持 9:16 (720×1280) 与 16:9 (1280×720)',
              })}
              {remoteDurationInfo.range
                ? ` · ${formatDurationRangeText(remoteDurationInfo.range)}`
                : ''}
            </span>
          )}
          {seedanceStatus === 'run' && (
            <span className="text-amber-700">
              {t('videoStudio.stage7.running', {
                defaultValue: `生成中（${seedanceTaskId}）…`,
                taskId: seedanceTaskId,
              })}
            </span>
          )}
          {seedanceStatus === 'done' && (
            <span className="text-emerald-700">
              {t('videoStudio.stage7.done', {
                defaultValue: `已完成 ${seedanceMessage}`,
                message: seedanceMessage,
              })}
            </span>
          )}
          {seedanceStatus === 'failed' && (
            <span className="text-red-600">
              {t('videoStudio.stage7.failed', {
                defaultValue: `失败：${seedanceMessage}`,
                message: seedanceMessage,
              })}
            </span>
          )}
        </div>

        {project.remote_tasks.stage7 && <RemoteVideoVersions project={project} onSelected={onProjectUpdated} />}
        {project.video.video_url && (
          <div className="p-2.5 bg-white rounded-md border border-gray-200 space-y-2 text-[11px]">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-start">
              <video
                controls
                src={project.video.video_url}
                className="w-full max-h-64 rounded border border-gray-200 bg-black"
              />
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-gray-800">ffprobe 媒体元数据</span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void onProbeVideo()}
                    className="px-2 py-0.5 border border-gray-300 rounded hover:bg-gray-50"
                  >
                    重新探测
                  </button>
                </div>
                {meta && (
                  <dl className="grid grid-cols-2 gap-1.5 text-[11px]">
                    <div className="p-1.5 rounded bg-gray-50">
                      <dt className="text-gray-500">时长</dt>
                      <dd className="font-medium text-gray-900">{meta.duration}s</dd>
                    </div>
                    <div className="p-1.5 rounded bg-gray-50">
                      <dt className="text-gray-500">分辨率 / 画幅</dt>
                      <dd className="font-medium text-gray-900">
                        {meta.width}×{meta.height} ({meta.aspect})
                      </dd>
                    </div>
                    <div className="p-1.5 rounded bg-gray-50">
                      <dt className="text-gray-500">帧率 / 编码</dt>
                      <dd className="font-medium text-gray-900">
                        {meta.fps ?? '—'} fps · {meta.vcodec || '—'}
                      </dd>
                    </div>
                    <div className="p-1.5 rounded bg-gray-50">
                      <dt className="text-gray-500">音频</dt>
                      <dd className="font-medium text-gray-900">
                        {meta.has_audio ? `有 (${meta.acodec})` : '无音轨'}
                      </dd>
                    </div>
                  </dl>
                )}
                {project.video.download_url && (
                  <a
                    href={project.video.download_url}
                    download
                    className="inline-block px-3 py-1 bg-blue-50 text-blue-700 border border-blue-200 rounded hover:bg-blue-100"
                  >
                    下载 MP4 成片
                  </a>
                )}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 3B-Muse: Three-segment Muse generation, polling & synthesis */}
      <div ref={musePanelRef}><MuseThreeSegmentPanel
        projectId={project.id}
        projectUpdatedAt={project.updated_at}
        onMerged={onProjectUpdated ? async () => onProjectUpdated(await videoStudioApi.getProject(project.id)) : undefined}
        onDraft={() => onCreateDraft({ draft_name: draftName || `Muse_${museGroupId || project.id}`, mode: 'muse', export_zip: true, install_into_editor: false, allow_replace: false })}
        draftUrl={project.draft.zip_download_url}
        projectAspectRatio={project.aspect_ratio}
        projectResolution={project.resolution}
        busy={busy}
        onNotice={onNotice}
      /></div>

      {/* 3C: JianYing Draft + Output Confirmation */}
      <div className="p-3 rounded-lg bg-gray-50 border border-gray-200 space-y-2.5">
        <div className="text-xs font-semibold text-gray-800">
          步骤 C · 剪映草稿导出与最终人工确认
        </div>

        <details className="text-[11px] text-gray-700 bg-white rounded-md border border-gray-200 p-2.5">
          <summary className="cursor-pointer font-medium text-gray-800 select-none">
            外部 Muse 分组产物导入（可选，仅用于 Muse 模式草稿与千牛发布）
            {hasValidMuse && (
              <span className="ml-2 px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800">
                已导入：{museGroupId}
              </span>
            )}
          </summary>
          <div className="mt-2 space-y-2">
            <p className="text-gray-500">
              可导入其他工具生成的 MP4 和可选的 SRT 字幕。此处导入的文件也可用于剪映草稿和千牛发布。
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={museVideoInputRef}
                type="file"
                data-testid="vs-muse-upload-video-input"
                accept="video/mp4,.mp4"
                onChange={e => {
                  const f = e.target.files?.[0]
                  e.target.value = ''
                  void handleMuseUpload(f)
                }}
                className="hidden"
              />
              <button
                type="button"
                data-testid="vs-muse-upload-video-btn"
                disabled={busy || importingMuse}
                onClick={() => museVideoInputRef.current?.click()}
                className="px-2.5 py-1 bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 disabled:opacity-50"
              >
                {importingMuse ? '导入中…' : '上传外部 Muse 成片 (.mp4)'}
              </button>
              <input
                type="text"
                value={museGroupInput}
                onChange={e => setMuseGroupInput(e.target.value)}
                placeholder="分组 ID（留空自动生成 vgrp_...）"
                className="w-56 px-2 py-1 border border-gray-300 rounded"
              />
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <input
                type="text"
                data-testid="vs-muse-local-video-input"
                value={museLocalVideoPath}
                onChange={e => setMuseLocalVideoPath(e.target.value)}
                placeholder="或输入安全路径 MP4（如 stores/tb/muse_merged.mp4）"
                className="flex-1 min-w-[200px] px-2 py-1 border border-gray-300 rounded"
              />
              <input
                type="text"
                value={museLocalSrtPath}
                onChange={e => setMuseLocalSrtPath(e.target.value)}
                placeholder="可选 SRT 路径"
                className="w-40 px-2 py-1 border border-gray-300 rounded"
              />
              <button
                type="button"
                disabled={busy || importingMuse || !museLocalVideoPath.trim()}
                onClick={() => void handleMuseLocalImport()}
                className="px-2.5 py-1 border border-gray-300 rounded bg-white hover:bg-gray-50 disabled:opacity-50"
              >
                安全路径导入 Muse
              </button>
            </div>
          </div>
        </details>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <input
            type="text"
            data-testid="vs-draft-name-input"
            value={draftName}
            onChange={e => setDraftName(e.target.value)}
            placeholder={`草稿名称（默认 Taobao_${project.id}）`}
            className="w-56 px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
          />
          <select
            aria-label="草稿导出模式"
            data-testid="vs-draft-mode-select"
            value={draftMode}
            onChange={e =>
              setDraftMode(e.target.value as 'auto' | 'seedance' | 'muse')
            }
            className="px-2 py-1.5 border border-gray-300 rounded-md bg-white"
          >
            <option value="auto">模式：auto (自动)</option>
            <option value="seedance">模式：seedance (主成片+配音)</option>
            <option value="muse">模式：muse (外部导入分组)</option>
          </select>
          <label className="inline-flex items-center gap-1.5 text-[11px] text-gray-700 cursor-pointer">
            <input
              type="checkbox"
              data-testid="vs-export-zip-checkbox"
              checked={exportZip}
              onChange={e => setExportZip(e.target.checked)}
            />
            <span>同时打包 ZIP 导出</span>
          </label>
          <label className="inline-flex items-center gap-1.5 text-[11px] text-gray-700 cursor-pointer">
            <input
              type="checkbox"
              data-testid="vs-install-editor-checkbox"
              checked={installIntoEditor}
              onChange={e => setInstallIntoEditor(e.target.checked)}
            />
            <span>同步写入本机剪映目录（默认关闭，且绝不覆盖已有草稿）</span>
          </label>
          <label className="inline-flex items-center gap-1.5 text-[11px] text-gray-700 cursor-pointer">
            <input
              type="checkbox"
              data-testid="vs-allow-replace-checkbox"
              checked={allowReplace}
              onChange={e => setAllowReplace(e.target.checked)}
            />
            <span>允许替换项目内同名草稿（默认关闭）</span>
          </label>
          <button
            type="button"
            data-testid="vs-create-draft-btn"
            disabled={
              busy ||
              (draftMode === 'muse'
                ? !hasValidMuse
                : !project.video.rel_path || !imagesConfirmed || !scriptConfirmed)
            }
            onClick={() =>
              void onCreateDraft({
                draft_name: draftName,
                ...(draftMode !== 'auto' ? { mode: draftMode } : {}),
                export_zip: exportZip,
                install_into_editor: installIntoEditor,
                allow_replace: allowReplace,
              })
            }
            className="ml-auto px-3.5 py-1.5 text-xs font-medium bg-teal-600 text-white rounded-lg hover:bg-teal-700 disabled:opacity-50"
          >
            {exportZip ? '生成剪映草稿 ZIP' : '生成剪映草稿目录'}
          </button>
        </div>

        {draftMode === 'muse' && !hasValidMuse && (
          <div className="text-[11px] text-amber-800">
            当前选择了 Muse 模式，请先在上方展开并导入外部 Muse 分组 MP4 后再导出草稿。
          </div>
        )}

        {project.draft.zip_download_url && (
          <div className="p-2.5 bg-white rounded-md border border-gray-200 flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <span className="text-gray-700">
              草稿包：{project.draft.draft_name}.zip（{Math.round(project.draft.zip_size_bytes / 1024)} KB）
              {draftSummary &&
                ` · 轨道：视频${draftSummary.has_video ? '✓' : '✗'} / 配音${draftSummary.has_audio ? '✓' : '—'} / 字幕${draftSummary.has_subtitles ? '✓' : '—'}`}
              {project.draft.skipped_targets.length > 0 &&
                ` · 已跳过同名目录：${project.draft.skipped_targets.join(', ')}`}
            </span>
            <a
              href={project.draft.zip_download_url}
              download
              data-testid="vs-download-draft-zip"
              className="px-3 py-1 bg-teal-50 text-teal-700 border border-teal-200 rounded hover:bg-teal-100 font-medium"
            >
              下载剪映草稿 ZIP
            </a>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-gray-200">
          <input
            type="text"
            value={confirmNote}
            onChange={e => setConfirmNote(e.target.value)}
            placeholder="最终成片与草稿确认备注（可选）"
            className="flex-1 min-w-[200px] px-2.5 py-1.5 text-xs border border-gray-300 rounded-md bg-white"
          />
          <button
            type="button"
            data-testid="vs-confirm-output-btn"
            disabled={busy || !hasAnyVideo}
            onClick={() =>
              void onConfirmOutput({
                confirm_video: true,
                confirm_draft: Boolean(project.draft.zip_rel_path),
                note: confirmNote || undefined,
              })
            }
            className={`px-4 py-1.5 text-xs font-medium rounded-lg disabled:opacity-50 ${
              outputConfirmed
                ? 'bg-emerald-600 text-white hover:bg-emerald-700'
                : 'bg-indigo-600 text-white hover:bg-indigo-700'
            }`}
          >
            {outputConfirmed ? '✓ 已最终确认交付' : '确认最终合成与草稿导出'}
          </button>
        </div>
      </div>
    </section>
  )
}
