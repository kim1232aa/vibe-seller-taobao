import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  BatchDraftForm,
  type BatchDraftTab,
  type BatchDuration,
  type BatchModel,
  type BatchRatio,
} from './BatchDraftForm'
import { BatchQueueList } from './BatchQueueList'
import {
  getDurationOptionsForModel,
  resolveRemoteVideoModels,
} from './videoModelOptions'
import type { Store } from '../../types'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type {
  BatchImageItem,
  BatchPublicJob,
  StudioCatalog,
  VideoApiModelCapability,
  VideoResolution,
} from '../../videoStudioTypes'

export interface BatchProductionPanelProps {
  catalog: StudioCatalog | null
  store?: Store
  onSelectProjectId: (projectId: string) => void
  onProjectsRefresh: () => Promise<void>
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

function lsGet(key: string, fallback: string): string {
  try {
    return window.localStorage.getItem(key) || fallback
  } catch {
    return fallback
  }
}

function lsSet(key: string, val: string): void {
  try {
    window.localStorage.setItem(key, val)
  } catch {
    // Ignore storage quota / private mode errors.
  }
}

function makeEmptyTab(idx: number): BatchDraftTab {
  return {
    id: `tab_${idx}`,
    label: `配单 #${idx}`,
    linksText: '',
    productName: '',
    sellingPointsText: '',
    images: [],
    femaleCharacters: [],
    maleCharacters: [],
    referenceVideoPath: '',
    assetsLocked: false,
  }
}

export function BatchProductionPanel({
  catalog,
  store,
  onSelectProjectId,
  onProjectsRefresh,
  onNotice,
}: BatchProductionPanelProps) {
  const { t } = useTranslation()
  const maxConcurrency = Math.max(1, catalog?.batch_max_concurrency ?? 3)
  const [expanded, setExpanded] = useState(false)
  const [job, setJob] = useState<BatchPublicJob | null>(null)
  const [tabs, setTabs] = useState<BatchDraftTab[]>(() => [makeEmptyTab(1)])
  const [activeTabId, setActiveTabId] = useState('tab_1')
  const [outputDir, setOutputDir] = useState(() =>
    lsGet('vs-batch-output-dir', ''),
  )
  const [model, setModel] = useState<BatchModel>(
    () =>
      lsGet('vs-batch-model', 'taobao-main-video') || 'taobao-main-video',
  )
  const [ratio, setRatio] = useState<BatchRatio>(
    () => lsGet('vs-batch-ratio', '3:4') || '3:4',
  )
  const [duration, setDuration] = useState<BatchDuration>(
    () => lsGet('vs-batch-duration', '10') || '10',
  )
  const [fetchedVideoModels, setFetchedVideoModels] = useState<VideoApiModelCapability[] | null>(null)
  const [fetchingVideoModels, setFetchingVideoModels] = useState(false)
  const [resolution, setResolution] = useState<VideoResolution>('720p')
  const [concurrency, setConcurrency] = useState<number>(() => {
    const n = Number(lsGet('vs-batch-concurrency', '2'))
    return n >= 1 && n <= maxConcurrency ? n : Math.min(2, maxConcurrency)
  })
  const [scriptModel, setScriptModel] = useState('')
  const [voice, setVoice] = useState(
    catalog?.default_voice || 'zh-CN-XiaoxiaoNeural',
  )
  const [hasSpokenLine, setHasSpokenLine] = useState(true)
  const [exportDraft, setExportDraft] = useState(true)
  const [stopAfterStage6, setStopAfterStage6] = useState(false)
  const [uploadingImages, setUploadingImages] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  const wasRunningRef = useRef(false)
  const lastSigRef = useRef('')

  const activeTab = tabs.find(t => t.id === activeTabId) ?? tabs[0]
  const patchTab = (patch: Partial<BatchDraftTab>) => {
    setTabs(prev =>
      prev.map(t => (t.id === activeTab.id ? { ...t, ...patch } : t)),
    )
  }

  const refreshCurrent = useCallback(async () => {
    try {
      const cur = await videoStudioApi.getBatchCurrent()
      if (!cur) return
      setJob(cur)
      const sig = cur.items
        .map(it => `${it.project_id}:${it.status}:${it.step}`)
        .join('|')
      const hasLinked = cur.items.some(it => Boolean(it.project_id))
      if (hasLinked && (sig !== lastSigRef.current || wasRunningRef.current)) {
        lastSigRef.current = sig
        await onProjectsRefresh().catch(() => undefined)
      }
      wasRunningRef.current = cur.status === 'running'
    } catch {
      // Ignore silent polling errors or unmocked unit tests.
    }
  }, [onProjectsRefresh])

  useEffect(() => {
    void refreshCurrent()
  }, [refreshCurrent])

  useEffect(() => {
    if (job?.status !== 'running') return
    const timer = window.setTimeout(() => {
      void refreshCurrent()
    }, 2500)
    return () => window.clearTimeout(timer)
  }, [job, refreshCurrent])

  const isRunning = job?.status === 'running'
  const failedCount =
    job?.items.filter(it => it.status === 'failed').length ?? 0
  const canResume = Boolean(
    job &&
      !isRunning &&
      (job.status === 'stopped' ||
        job.items.some(it => it.status === 'stopped' || it.status === 'waiting')),
  )

  const handleUploadImages = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return
    const room = 9 - activeTab.images.length
    if (room <= 0) {
      onNotice({ type: 'error', text: '批处理产品图最多支持 9 张' })
      return
    }
    setUploadingImages(true)
    try {
      const res = await videoStudioApi.uploadBatchImages(
        Array.from(fileList).slice(0, room),
      )
      patchTab({
        images: [...activeTab.images, ...(res.images || [])].slice(0, 9),
        assetsLocked: false,
      })
      onNotice({
        type: 'success',
        text: `已添加 ${res.images?.length ?? 0} 张批处理产品图`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setUploadingImages(false)
    }
  }

  const handleAddLocalImage = async (trimmed: string) => {
    if (!trimmed || activeTab.images.length >= 9) return
    setUploadingImages(true)
    try {
      const img = await videoStudioApi.addLocalBatchImage(trimmed)
      patchTab({
        images: [...activeTab.images, img].slice(0, 9),
        assetsLocked: false,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setUploadingImages(false)
    }
  }

  const handleReuseLastAssets = async () => {
    try {
      const snap = await videoStudioApi.getBatchLastAssets()
      if (!snap.available && !snap.images.length) {
        const cachedRaw = lsGet('vs-batch-last-assets', '')
        if (!cachedRaw) {
          onNotice({ type: 'info', text: '暂无可复用的上一任务素材' })
          return
        }
        const parsed = JSON.parse(cachedRaw) as {
          images?: BatchImageItem[]
          femaleCharacters?: BatchImageItem[]
          maleCharacters?: BatchImageItem[]
          productName?: string
          sellingPointsText?: string
          outputDir?: string
          referenceVideoPath?: string
          reverseReference?: boolean
        }
        patchTab({
          images: parsed.images ?? [],
          femaleCharacters: parsed.femaleCharacters ?? [],
          maleCharacters: parsed.maleCharacters ?? [],
          productName: parsed.productName ?? activeTab.productName,
          sellingPointsText:
            parsed.sellingPointsText ?? activeTab.sellingPointsText,
          referenceVideoPath:
            parsed.referenceVideoPath ?? activeTab.referenceVideoPath,
          reverseReference: parsed.reverseReference ?? false,
          assetsLocked: Boolean(parsed.images?.length),
        })
        if (parsed.outputDir) setOutputDir(parsed.outputDir)
        onNotice({ type: 'success', text: '已从本机缓存填充上批素材并锁定' })
        return
      }
      patchTab({
        images: snap.images,
        femaleCharacters: snap.female_characters,
        maleCharacters: snap.male_characters,
        productName: snap.product_name || activeTab.productName,
        sellingPointsText: snap.selling_points.length
          ? snap.selling_points.join(', ')
          : activeTab.sellingPointsText,
        referenceVideoPath:
          snap.reference_video_path || activeTab.referenceVideoPath,
        reverseReference: snap.reverse_reference ?? false,
        assetsLocked: true,
      })
      if (snap.output_dir) setOutputDir(snap.output_dir)
      if (snap.model) setModel(snap.model)
      if (snap.ratio) setRatio(snap.ratio)
      if (snap.duration) setDuration(snap.duration)
      setStopAfterStage6(Boolean(snap.stop_after_stage6))
      const missHint = snap.missing_files.length
        ? `（另有 ${snap.missing_files.length} 个旧文件已缺失）`
        : ''
      onNotice({
        type: 'success',
        text: `已复用上批素材：${snap.images.length} 张商品图 / ${snap.female_characters.length} 女角 / ${snap.male_characters.length} 男角${missHint}`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    }
  }

  const handleStart = async () => {
    const cleanLinks = activeTab.linksText.trim()
    const cleanDir = outputDir.trim()
    if (!cleanLinks) {
      onNotice({
        type: 'error',
        text: '请按一行一个粘贴淘宝 / 天猫 / 1688 / TikTok / 抖音链接',
      })
      return
    }
    if (!cleanDir) {
      onNotice({ type: 'error', text: '请先填写成片保存文件夹（绝对路径）' })
      return
    }
    if (activeTab.images.length === 0) {
      onNotice({ type: 'error', text: '请先上传或导入至少 1 张批处理产品图' })
      return
    }
    lsSet('vs-batch-output-dir', cleanDir)
    lsSet('vs-batch-model', model)
    lsSet('vs-batch-ratio', ratio)
    lsSet('vs-batch-duration', duration)
    lsSet('vs-batch-concurrency', String(concurrency))
    lsSet(
      'vs-batch-last-assets',
      JSON.stringify({
        images: activeTab.images,
        femaleCharacters: activeTab.femaleCharacters,
        maleCharacters: activeTab.maleCharacters,
        productName: activeTab.productName.trim(),
        sellingPointsText: activeTab.sellingPointsText,
        outputDir: cleanDir,
        referenceVideoPath: activeTab.referenceVideoPath.trim(),
        reverseReference: activeTab.reverseReference ?? true,
      }),
    )

    const points = activeTab.sellingPointsText
      .split(/[,，\n]+/)
      .map(s => s.trim())
      .filter(Boolean)

    setSubmitting(true)
    try {
      const started = await videoStudioApi.startBatch({
        raw_links: cleanLinks,
        output_dir: cleanDir,
        model,
        ratio,
        duration,
        concurrency,
        resolution,
        images: activeTab.images,
        ...(activeTab.femaleCharacters.length > 0 && {
          female_characters: activeTab.femaleCharacters,
        }),
        ...(activeTab.maleCharacters.length > 0 && {
          male_characters: activeTab.maleCharacters,
        }),
        store_id: store?.id ?? null,
        product_name: activeTab.productName.trim() || '',
        selling_points: points,
        script_model:
          scriptModel || catalog?.models.default_review_model || undefined,
        voice: voice || catalog?.default_voice || 'zh-CN-XiaoxiaoNeural',
        has_spoken_line: hasSpokenLine,
        export_draft: exportDraft,
        ...(stopAfterStage6 && { stop_after_stage6: true }),
        reference_video_path: activeTab.referenceVideoPath.trim() || '',
        ...(activeTab.referenceVideoPath.trim() && { reverse_reference: activeTab.reverseReference ?? true }),
      })
      setJob(started)
      setExpanded(true)
      wasRunningRef.current = true
      onNotice({
        type: 'success',
        text: stopAfterStage6
          ? `已启动批处理并将在阶段 6 停下导出模板（共 ${started.items.length} 条）`
          : `已启动 10 步批处理流水线（共 ${started.items.length} 条，并发 ${started.concurrency}）`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setSubmitting(false)
    }
  }

  const handleModelChange = (nextModel: BatchModel) => {
    setModel(nextModel)
    if (nextModel === 'muse-video') {
      setDuration('30')
      if (!['1:1', '9:16', '16:9'].includes(ratio)) setRatio('9:16')
      return
    }
    if (nextModel !== 'taobao-main-video') {
      const models = resolveRemoteVideoModels(catalog, fetchedVideoModels)
      const durInfo = getDurationOptionsForModel(
        nextModel,
        models,
        catalog?.video_api?.protocol,
      )
      if (!durInfo.options.includes(duration)) {
        setDuration(durInfo.defaultDuration)
      }
    }
  }

  const handleFetchVideoModels = async () => {
    setFetchingVideoModels(true)
    try {
      const res = await videoStudioApi.getVideoApiModels()
      const list = Array.isArray(res?.models) ? res.models : []
      setFetchedVideoModels(list)
      if (list.length > 0) {
        if (model !== 'taobao-main-video' && model !== 'muse-video') {
          const durInfo = getDurationOptionsForModel(
            model,
            list,
            res.protocol ?? catalog?.video_api?.protocol,
          )
          if (!durInfo.options.includes(duration)) {
            setDuration(durInfo.defaultDuration)
          }
        }
        onNotice({
          type: 'success',
          text: t('videoStudio.batch.fetchedCount', {
            defaultValue: `已同步 ${list.length} 个视频模型`,
            count: list.length,
          }),
        })
      } else {
        onNotice({
          type: 'info',
          text: t('videoStudio.batch.fetchedEmpty', {
            defaultValue: '未返回视频模型，保留兜底列表',
          }),
        })
      }
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setFetchingVideoModels(false)
    }
  }

  const handleStop = async () => {
    setSubmitting(true)
    try {
      const updated = await videoStudioApi.stopBatch()
      setJob(updated)
      onNotice({ type: 'info', text: '已发送停止批处理指令，等待当前步骤安全收尾' })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setSubmitting(false)
    }
  }

  const handleResume = async () => {
    setSubmitting(true)
    try {
      const updated = await videoStudioApi.resumeBatch()
      setJob(updated)
      wasRunningRef.current = true
      onNotice({ type: 'success', text: '已从断点继续恢复批处理队列' })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setSubmitting(false)
    }
  }

  const handleRetryFailed = async (itemIndex?: number) => {
    setSubmitting(true)
    try {
      const updated = await videoStudioApi.retryBatchFailed(itemIndex)
      setJob(updated)
      wasRunningRef.current = true
      onNotice({
        type: 'success',
        text:
          itemIndex !== undefined
            ? `已重新入队重试第 ${itemIndex + 1} 项`
            : '已重置全部失败任务并重新启动批处理',
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setSubmitting(false)
    }
  }

  const statusBadge = (() => {
    if (!job) return { label: '空闲', cls: 'bg-gray-100 text-gray-700' }
    if (job.status === 'running') {
      return job.stop_requested
        ? { label: '停止中…', cls: 'bg-amber-100 text-amber-800' }
        : { label: '运行中', cls: 'bg-indigo-600 text-white' }
    }
    if (job.status === 'stopped') {
      return { label: '已暂停（可断点续跑）', cls: 'bg-orange-100 text-orange-800' }
    }
    if (job.status === 'failed') {
      return { label: `部分失败 (${failedCount})`, cls: 'bg-rose-100 text-rose-800' }
    }
    if (job.status === 'done') {
      return { label: '全部完成', cls: 'bg-emerald-100 text-emerald-800' }
    }
    return { label: job.status, cls: 'bg-gray-100 text-gray-700' }
  })()

  return (
    <section
      data-testid="vs-batch-panel"
      className="bg-white border border-gray-200 rounded-xl p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold text-gray-900">
            批量视频流水线（10 步断点续跑 · 并发上限 {maxConcurrency}）
          </h2>
          <span
            data-testid="vs-batch-status-badge"
            className={`px-2 py-0.5 rounded text-[11px] font-medium ${statusBadge.cls}`}
          >
            {statusBadge.label}
          </span>
          {job && (
            <span className="text-[11px] text-gray-500">
              队列 {job.items.length} 项 · 并发 {job.concurrency}
              {job.stop_after_stage6 ? ' · 止步阶段 6' : ''}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            data-testid="vs-batch-refresh-btn"
            onClick={() => void refreshCurrent()}
            className="px-2.5 py-1 text-[11px] border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-50"
          >
            刷新进度
          </button>
          <button
            type="button"
            data-testid="vs-batch-toggle-btn"
            onClick={() => setExpanded(v => !v)}
            className="px-2.5 py-1 text-[11px] border border-indigo-200 rounded bg-indigo-50 text-indigo-700 hover:bg-indigo-100"
          >
            {expanded ? '▲ 收起批量面板' : '▼ 展开批量面板'}
          </button>
        </div>
      </div>

      {expanded && (
        <div className="space-y-3 pt-2 border-t border-gray-100">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              {tabs.map(t => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setActiveTabId(t.id)}
                  className={`px-2.5 py-1 rounded border text-[11px] ${
                    t.id === activeTab.id
                      ? 'bg-indigo-600 text-white border-indigo-600'
                      : 'bg-gray-50 text-gray-700 border-gray-200 hover:bg-gray-100'
                  }`}
                >
                  {t.label}
                </button>
              ))}
              <button
                type="button"
                data-testid="vs-batch-add-tab-btn"
                disabled={isRunning || tabs.length >= 6}
                onClick={() => {
                  const next = makeEmptyTab(tabs.length + 1)
                  setTabs(prev => [...prev, next])
                  setActiveTabId(next.id)
                }}
                className="px-2 py-1 text-[11px] border border-dashed border-gray-300 rounded text-gray-600 hover:bg-gray-50 disabled:opacity-50"
              >
                ＋ 新建配单页签
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                data-testid="vs-batch-reuse-last-btn"
                disabled={isRunning}
                onClick={() => void handleReuseLastAssets()}
                className="px-2.5 py-1 text-[11px] bg-amber-50 text-amber-800 border border-amber-300 rounded hover:bg-amber-100 disabled:opacity-50"
              >
                复用上个任务素材
              </button>
              <button
                type="button"
                data-testid="vs-batch-clear-btn"
                disabled={isRunning}
                onClick={() => {
                  patchTab({
                    linksText: '',
                    productName: '',
                    sellingPointsText: '',
                    images: [],
                    femaleCharacters: [],
                    maleCharacters: [],
                    referenceVideoPath: '',
                    reverseReference: true,
                    assetsLocked: false,
                  })
                  onNotice({ type: 'info', text: '已清空当前配单列表与素材' })
                }}
                className="px-2 py-1 text-[11px] border border-gray-300 rounded bg-white text-gray-600 hover:bg-gray-50 disabled:opacity-50"
              >
                清空当前列表
              </button>
            </div>
          </div>

          <BatchDraftForm
            catalog={catalog}
            fetchedVideoModels={fetchedVideoModels}
            fetchingVideoModels={fetchingVideoModels}
            activeTab={activeTab}
            outputDir={outputDir}
            model={model}
            ratio={ratio}
            duration={duration}
            resolution={resolution}
            concurrency={concurrency}
            maxConcurrency={maxConcurrency}
            scriptModel={scriptModel}
            voice={voice}
            hasSpokenLine={hasSpokenLine}
            exportDraft={exportDraft}
            isRunning={isRunning}
            uploadingImages={uploadingImages}
            onPatchTab={patchTab}
            onOutputDirChange={setOutputDir}
            onModelChange={handleModelChange}
            onRatioChange={setRatio}
            onDurationChange={setDuration}
            onResolutionChange={setResolution}
            onConcurrencyChange={setConcurrency}
            onScriptModelChange={setScriptModel}
            onVoiceChange={setVoice}
            onHasSpokenLineChange={setHasSpokenLine}
            onExportDraftChange={setExportDraft}
            onFetchVideoModels={handleFetchVideoModels}
            onUploadImages={handleUploadImages}
            onAddLocalImage={handleAddLocalImage}
            onNotice={onNotice}
          />

          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-1.5 text-[11px] text-gray-700 mr-2 cursor-pointer">
              <input
                type="checkbox"
                data-testid="vs-batch-stop-after-stage6-checkbox"
                disabled={isRunning}
                checked={stopAfterStage6}
                onChange={e => setStopAfterStage6(e.target.checked)}
              />
              <span>仅执行至阶段六（生成剪辑师出片模板包，不跑阶段 7）</span>
            </label>

            <button
              type="button"
              data-testid="vs-batch-start-btn"
              disabled={isRunning || submitting || uploadingImages}
              onClick={() => void handleStart()}
              className="px-3.5 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
            >
              开始批量流水线
            </button>
            <button
              type="button"
              data-testid="vs-batch-stop-btn"
              disabled={!isRunning || submitting}
              onClick={() => void handleStop()}
              className="px-3 py-1.5 text-xs font-medium bg-rose-50 text-rose-700 border border-rose-200 rounded-lg hover:bg-rose-100 disabled:opacity-50"
            >
              停止批处理
            </button>
            <button
              type="button"
              data-testid="vs-batch-resume-btn"
              disabled={!canResume || submitting}
              onClick={() => void handleResume()}
              className="px-3 py-1.5 text-xs font-medium bg-amber-50 text-amber-800 border border-amber-300 rounded-lg hover:bg-amber-100 disabled:opacity-50"
            >
              断点续跑
            </button>
            <button
              type="button"
              data-testid="vs-batch-retry-failed-btn"
              disabled={isRunning || submitting || failedCount === 0}
              onClick={() => void handleRetryFailed()}
              className="px-3 py-1.5 text-xs font-medium bg-rose-600 text-white rounded-lg hover:bg-rose-700 disabled:opacity-50"
            >
              重试全部失败 ({failedCount})
            </button>
          </div>

          <BatchQueueList
            items={job?.items ?? []}
            isRunning={isRunning}
            submitting={submitting}
            onSelectProjectId={onSelectProjectId}
            onRetryItem={idx => void handleRetryFailed(idx)}
          />
        </div>
      )}
    </section>
  )
}
