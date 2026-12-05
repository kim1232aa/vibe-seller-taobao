import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { buyerShowApi, formatBuyerShowError } from '../buyerShowApi'
import { modelAspectFeedback } from '../components/mainImageWorkbench/modelAspectFeedback'
import type {
  BuyerShowAiModels,
  BuyerShowColorLibrary,
  BuyerShowDrawCount,
  BuyerShowEngineMode,
  BuyerShowFolderEntry,
  BuyerShowHumanDecision,
  BuyerShowMode,
  BuyerShowProductProfile,
  BuyerShowStatus,
  BuyerShowTask,
} from '../buyerShowTypes'
import { BuyerSceneFolder } from '../components/buyershow/BuyerSceneFolder'
import { confirmBurst, sceneAssetsEn, sceneAssetsZh } from '../components/buyershow/sceneAssetsCopy'
import { saveSceneZip } from '../components/buyershow/saveSceneZip'
import { BuyerShowBatchControls } from '../components/buyershow/BuyerShowBatchControls'
import { BuyerShowCircuitBanner } from '../components/buyershow/BuyerShowCircuitBanner'
import { BuyerShowLightboxModal } from '../components/buyershow/BuyerShowLightboxModal'
import { BuyerShowProductProfileForm } from '../components/buyershow/BuyerShowProductProfileForm'
import { BuyerShowTaskCard } from '../components/buyershow/BuyerShowTaskCard'
import { ColorLibraryPanel } from '../components/buyershow/ColorLibraryPanel'
import { isCircuitBrokenTask } from '../components/buyershow/batchTypes'
import { useBuyerShowBatch } from '../components/buyershow/useBuyerShowBatch'
import { modelOptionLabel, reviewModelOptions } from '../components/mainImageWorkbench/workbenchOptions'
import type { Store } from '../types'

const EMPTY_PROFILE: BuyerShowProductProfile = {
  enabled: false,
  category: '',
  name: '',
  usage: '',
  image_id: null,
  image_url: null,
}

export interface BuyerShowWorkbenchProps {
  store?: Store
  className?: string
}

export function BuyerShowWorkbench({ store, className = '' }: BuyerShowWorkbenchProps) {
  const [status, setStatus] = useState<BuyerShowStatus | null>(null)
  const [aiModels, setAiModels] = useState<BuyerShowAiModels | null>(null)
  const [colorLibrary, setColorLibrary] = useState<BuyerShowColorLibrary | null>(null)
  const [tasks, setTasks] = useState<BuyerShowTask[]>([])
  const [profile, setProfile] = useState<BuyerShowProductProfile>(EMPTY_PROFILE)

  const [mode, setMode] = useState<BuyerShowMode>('triptych')
  const [engineMode, setEngineMode] = useState<BuyerShowEngineMode>('gateway')
  const [aspectRatio, setAspectRatio] = useState<'9:16' | '16:9'>('9:16')
  const [drawCount, setDrawCount] = useState<BuyerShowDrawCount>('1')
  const [customPrompt, setCustomPrompt] = useState('')
  const [burst, setBurst] = useState(false)
  const [folderEntries, setFolderEntries] = useState<BuyerShowFolderEntry[] | null>(null)
  const [folderOutput, setFolderOutput] = useState('')
  const [keepStructure, setKeepStructure] = useState(true)
  const burstAvailable = mode === 'single' && aspectRatio === '9:16' && engineMode === 'gateway'
  const enableFission = burstAvailable && burst
  const [aiModel, setAiModel] = useState('')
  const [reviewModel, setReviewModel] = useState('')

  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [modelsLoading, setModelsLoading] = useState(false)
  const [notice, setNotice] = useState<{ type: 'info' | 'success' | 'error'; text: string } | null>(null)
  const [lightbox, setLightbox] = useState<{ url: string; title?: string } | null>(null)

  const uploadRef = useRef<HTMLInputElement | null>(null)

  const refreshAll = useCallback(async () => {
    try {
      const [st, taskList] = await Promise.all([
        buyerShowApi.getStatus(),
        buyerShowApi.listTasks(),
      ])
      setStatus(st)
      setProfile(st.product_profile)
      setTasks(taskList)
      if (!st.color_library_error) {
        const cols = await buyerShowApi.getColors()
        setColorLibrary(cols)
      }
    } catch (err) {
      setNotice({ type: 'error', text: formatBuyerShowError(err) })
    }
  }, [])

  const loadModels = useCallback(async (refresh = false) => {
    if (refresh) setModelsLoading(true)
    try {
      const m = await buyerShowApi.getAiModels(refresh)
      setAiModels(m)
      setReviewModel(prev => prev || m.default_review_model || '')
    } catch {
      // Non-fatal: server defaults still apply
    } finally {
      if (refresh) setModelsLoading(false)
    }
  }, [])

  useEffect(() => {
    void refreshAll()
    void loadModels(false)
  }, [refreshAll, loadModels])

  const runAction = async (fn: () => Promise<void>) => {
    setBusy(true)
    setNotice(null)
    try {
      await fn()
    } catch (err) {
      setNotice({ type: 'error', text: formatBuyerShowError(err) })
    } finally {
      setBusy(false)
    }
  }

  const patchTask = (updated: BuyerShowTask) => {
    setTasks(prev => prev.map(t => (t.task_id === updated.task_id ? updated : t)))
  }

  const generationOptions = {
    mode, engine_mode: engineMode, aspect_ratio: aspectRatio, draw_count: drawCount,
    custom_prompt: customPrompt, ai_model: aiModel || undefined,
    review_model: reviewModel || undefined, enable_fission: enableFission || undefined,
  }

  const handleUploadSources = (files: File[]) =>
    runAction(async () => {
      if (files.length === 0) return
      const created = await buyerShowApi.uploadTasks(files, generationOptions)
      setFolderEntries(null)
      setTasks(prev => [...created, ...prev])
      setNotice({ type: 'success', text: `已导入 ${created.length} 张参考图` })
      await refreshAll()
    })

  const handleReverse = (taskId: string) =>
    runAction(async () => {
      try {
        await buyerShowApi.startTasks()
        const updated = await buyerShowApi.reverseTask(taskId, {
          engineMode,
          reviewModel: reviewModel || undefined,
        })
        patchTask(updated)
        setNotice({
          type: 'success',
          text: `反推完成：主色调 ${updated.detected_color || '未识别'} · 匹配色系 ${updated.matched_color_name || '未匹配'}`,
        })
      } finally {
        await refreshAll()
      }
    })

  const { t, i18n } = useTranslation()
  const copy = (i18n.resolvedLanguage || i18n.language || 'zh').startsWith('zh') ? sceneAssetsZh : sceneAssetsEn
  const folderExportEntries = (folderEntries ?? tasks.flatMap(task => task.source_relative_path
    ? [{ task_id: task.task_id, relative_path: task.source_relative_path }] : []))
    .filter(entry => tasks.some(task => task.task_id === entry.task_id && task.export_allowed))

  const handleFolderImport = (files: File[]) => runAction(async () => {
    if (files.length === 0) {
      setNotice({ type: 'info', text: copy.folderEmpty })
      return
    }
    const result = await buyerShowApi.importFolder(files, generationOptions)
    const reused = result.filter(entry => entry.reused).length
    setFolderEntries(result.map(({ task, relative_path }) => ({ task_id: task.task_id, relative_path })))
    setSelectedIds(new Set(result.flatMap(entry => entry.reused ? [] : [entry.task.task_id])))
    await refreshAll()
    setNotice({ type: 'success', text: t('buyerShow.sceneAssets.folderResult', {
      defaultValue: copy.folderResult, created: result.length - reused, reused,
    }) })
  })

  const downloadFolder = () => runAction(() => saveSceneZip(() => buyerShowApi.exportFolder({
    directory: folderOutput.trim() || undefined, keep_structure: keepStructure,
    entries: folderExportEntries,
  })))
  const modelFor = (task?: BuyerShowTask) => aiModel || task?.generation_model ||
    (engineMode === 'chatgpt_same_conv' ? 'gpt-image-2' : aiModels?.default_generation_model)
  const canvas = mode === 'triptych' ? '27:16' : aspectRatio
  const sizeHint = modelAspectFeedback(t, modelFor(), canvas)
  const generationAllowed = (task?: BuyerShowTask) => {
    const check = modelAspectFeedback(t, modelFor(task), canvas)
    if (check.blocked) setNotice({ type: 'error', text: check.text })
    return !check.blocked
  }

  const handleGenerate = (
    taskId: string,
    opts?: { colorId?: string; forceReverse?: boolean },
  ) => {
    if (!generationAllowed(tasks.find(task => task.task_id === taskId))) return
    if (enableFission && !confirmBurst(t, copy, 1)) return
    return runAction(async () => {
      try {
        await buyerShowApi.startTasks().catch(() => {})
        const updated = await buyerShowApi.generateTask(taskId, {
          ...generationOptions,
          color_id: opts?.colorId,
          force_reverse: opts?.forceReverse ?? false,
          product_profile: profile.enabled ? profile : undefined,
        })
        patchTask(updated)
        setNotice({
          type: 'success',
          text: `「${updated.source_filename}」已生成并切片完成，请人工核对后导出`,
        })
      } finally {
        await refreshAll()
      }
    })
  }

  const batch = useBuyerShowBatch({
    t,
    tasks,
    selectedIds,
    mode,
    engineMode,
    aspectRatio,
    drawCount,
    customPrompt,
    aiModel,
    reviewModel,
    profile,
    generationAllowed,
    enableFission,
    confirmGeneration: count => confirmBurst(t, copy, count),
    folderIds: folderEntries ? new Set(folderEntries.map(entry => entry.task_id)) : null,
    runAction,
    refreshAll,
    setNotice,
  })

  const handleTrimBorders = (taskId: string) =>
    runAction(async () => {
      const res = await buyerShowApi.trimBorders(taskId)
      patchTask(res.task)
      setNotice({ type: 'success', text: `白边裁剪完成（优化 ${res.trimmed_count} 张图片）` })
    })

  const handleHumanReview = (
    taskId: string,
    decision: BuyerShowHumanDecision,
    note: string,
  ) =>
    runAction(async () => {
      const updated = await buyerShowApi.humanReview(taskId, { decision, note })
      patchTask(updated)
      await refreshAll()
      setNotice({
        type: 'success',
        text: decision === 'approve' ? '已人工确认通过，允许导出 ZIP/切片' : '已退回标记，导出已锁定',
      })
    })

  const handleDeleteTask = (taskId: string) =>
    runAction(async () => {
      await buyerShowApi.deleteTask(taskId)
      setSelectedIds(prev => {
        const next = new Set(prev)
        next.delete(taskId)
        return next
      })
      await refreshAll()
    })

  const handleBatchDelete = () =>
    runAction(async () => {
      const ids = Array.from(selectedIds)
      if (ids.length === 0) return
      await buyerShowApi.batchDeleteTasks(ids)
      setSelectedIds(new Set())
      await refreshAll()
      setNotice({ type: 'info', text: `已删除 ${ids.length} 组任务` })
    })

  const handleIdentifyProduct = () =>
    runAction(async () => {
      const firstSelected = tasks.find(t => selectedIds.has(t.task_id))
      const identified = await buyerShowApi.identifyProduct({
        source_image_id: firstSelected?.source_image_id,
        review_model: reviewModel || undefined,
      })
      setProfile(identified)
      setNotice({ type: 'success', text: `AI 已识别商品特征：${identified.name || identified.category}` })
    })

  const handleSaveProfile = (next: BuyerShowProductProfile) =>
    runAction(async () => {
      const saved = await buyerShowApi.saveProfile(next)
      setProfile(saved)
      setNotice({ type: 'success', text: '商品特征约束已保存' })
    })

  const reviewOpts = reviewModelOptions(
    aiModels?.review_models,
    aiModels?.provider_names,
    aiModels?.model_labels,
  )
  const gateway = aiModels?.gateway ?? status?.gateway
  const gatewayBlocked =
    engineMode === 'chatgpt_same_conv'
      ? !(gateway?.same_conv_available ?? false)
      : gateway
        ? !gateway.vision_ready || !gateway.generation_ready
        : false

  const gatewayStatusText =
    engineMode === 'chatgpt_same_conv'
      ? gateway?.same_conv_available
        ? 'ChatGPT 同会话 (picture_v2) 就绪'
        : gateway?.same_conv_reason || 'ChatGPT 同会话模式不可用（未静默降级）'
      : gatewayBlocked
        ? gateway?.generation_reason || gateway?.vision_reason || '未配置 AI 网关凭据'
        : 'AI 网关已就绪'

  const pendingCount = tasks.filter(task => task.status === 'pending').length
  const succeededCount = tasks.filter(task => task.status === 'succeeded').length
  const approvedCount = tasks.filter(task => task.export_allowed).length
  const failedCount = tasks.filter(
    task => task.status === 'failed' && !isCircuitBrokenTask(task),
  ).length
  const skippedCount = tasks.filter(task => isCircuitBrokenTask(task)).length

  return (
    <div
      data-testid="buyershow-workbench"
      className={`flex flex-col h-full min-h-0 bg-gray-50 text-gray-900 ${className}`}
    >
      {/* Top Toolbar */}
      <header className="bg-white border-b border-gray-200 px-4 py-3 space-y-2.5 shrink-0">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-base font-bold text-gray-900">
              AI 买家秀重构工作台{store ? ` · ${store.name}` : ''}
            </h1>
            <p className="text-xs text-gray-500 mt-0.5">
              视觉反推 · 多色系 Round-Robin 匹配 · 27:16 同场景三联图切分 3×9:16 · 人工确认导出
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="px-2.5 py-1 rounded-full bg-gray-100 text-gray-700">
              待生成 <strong>{pendingCount}</strong>
            </span>
            <span className="px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-800">
              已完成 <strong>{succeededCount}</strong>（可导出 {approvedCount}）
            </span>
            <span className="px-2.5 py-1 rounded-full bg-rose-50 text-rose-700">
              失败 <strong>{failedCount}</strong>
            </span>
            {skippedCount > 0 && (
              <span
                data-testid="buyershow-skipped-pill"
                className="px-2.5 py-1 rounded-full bg-orange-50 text-orange-800 border border-orange-200"
              >
                {t('buyerShow.batch.skippedPill', '熔断未执行')} <strong>{skippedCount}</strong>
              </span>
            )}
            <button
              type="button"
              disabled={busy || tasks.length === 0}
              onClick={() => void batch.handleBatchGenerate(false)}
              className="px-3 py-1.5 font-medium bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg disabled:opacity-50"
            >
              批量生成
            </button>
            {failedCount > 0 && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void batch.handleBatchGenerate(true)}
                className="px-3 py-1.5 font-medium bg-amber-600 hover:bg-amber-700 text-white rounded-lg disabled:opacity-50"
              >
                重试失败项
              </button>
            )}
            <button
              type="button"
              disabled={batch.stopping}
              onClick={() => void batch.handleStopAll()}
              className="px-3 py-1.5 font-medium border border-rose-300 text-rose-700 bg-rose-50 hover:bg-rose-100 rounded-lg disabled:opacity-50"
            >
              {batch.stopping ? t('buyerShow.batch.stopping', '停止中…') : '停止任务'}
            </button>
          </div>
        </div>

        {/* Gateway Readiness & Model Selectors */}
        <div className="flex flex-wrap items-center justify-between gap-2 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            <label className="inline-flex items-center gap-1.5">
              <span className="text-gray-600">生成通道：</span>
              <select
                aria-label="生成通道"
                value={engineMode}
                onChange={e => setEngineMode(e.target.value as BuyerShowEngineMode)}
                className="px-2 py-1 bg-white border border-gray-300 rounded text-gray-800"
              >
                <option value="gateway">统一 AI 网关（推荐）</option>
                <option value="chatgpt_same_conv">
                  ChatGPT 同会话 (picture_v2
                  {gateway?.same_conv_available ? ' · 可用' : ' · 未就绪'})
                </option>
              </select>
            </label>

            <label className="inline-flex items-center gap-1.5">
              <span className="text-gray-600">视觉反推模型：</span>
              <select
                aria-label="视觉反推模型"
                value={reviewModel}
                onChange={e => setReviewModel(e.target.value)}
                disabled={engineMode === 'chatgpt_same_conv'}
                className="px-2 py-1 bg-white border border-gray-300 rounded text-gray-800 disabled:opacity-50"
              >
                {reviewOpts.length === 0 ? (
                  <option value="">默认视觉模型</option>
                ) : (
                  reviewOpts.map(opt => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))
                )}
              </select>
            </label>

            <label className="inline-flex items-center gap-1.5">
              <span className="text-gray-600">生图模型：</span>
              <select
                aria-label="生图模型"
                value={aiModel}
                onChange={e => setAiModel(e.target.value)}
                className="px-2 py-1 bg-white border border-gray-300 rounded text-gray-800"
              >
                <option value="">
                  {engineMode === 'chatgpt_same_conv'
                    ? '默认（gpt-image-2 / picture_v2）'
                    : aiModels?.default_generation_model
                      ? `默认（${modelOptionLabel(aiModels.default_generation_model, aiModels.provider_names, aiModels.model_labels)}）`
                      : '默认生图模型'}
                </option>
                {(aiModels?.generation_models ?? []).map(id => (
                  <option key={id} value={id}>
                    {modelOptionLabel(id, aiModels?.provider_names, aiModels?.model_labels)}
                  </option>
                ))}
              </select>
            </label>

            <button
              type="button"
              disabled={modelsLoading}
              onClick={() => void loadModels(true)}
              className="px-2 py-1 bg-white border border-gray-300 rounded hover:bg-gray-100 disabled:opacity-50"
            >
              {modelsLoading ? '刷新中…' : '刷新模型'}
            </button>
          </div>

          <span
            data-testid="buyershow-gateway-status"
            className={`px-2 py-0.5 rounded font-medium ${
              gatewayBlocked
                ? 'bg-amber-100 text-amber-800'
                : 'bg-emerald-100 text-emerald-800'
            }`}
          >
            {gatewayStatusText}
          </span>
        </div>

        <BuyerShowBatchControls
          concurrency={batch.concurrency}
          onConcurrencyChange={batch.setConcurrency}
          batchLimit={batch.batchLimit}
          onBatchLimitChange={batch.setBatchLimit}
          customBatchLimit={batch.customBatchLimit}
          onCustomBatchLimitChange={batch.setCustomBatchLimit}
          circuitThreshold={batch.circuitThreshold}
          onCircuitThresholdChange={batch.setCircuitThreshold}
          busy={busy}
        />
      </header>

      {status?.color_library_error && (
        <div
          role="alert"
          className="px-4 py-2 text-xs bg-rose-50 border-b border-rose-200 text-rose-800 shrink-0"
        >
          颜色图库配置保护提示：{status.color_library_error}
        </div>
      )}

      {notice && (
        <div
          role="status"
          className={`px-4 py-2 text-xs flex items-center justify-between border-b shrink-0 ${
            notice.type === 'error'
              ? 'bg-rose-50 border-rose-200 text-rose-800'
              : notice.type === 'success'
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                : 'bg-indigo-50 border-indigo-200 text-indigo-800'
          }`}
        >
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-bold">
            ×
          </button>
        </div>
      )}

      <BuyerShowCircuitBanner
        circuitState={batch.circuitState}
        skippedCount={skippedCount}
        dismissed={batch.circuitBannerDismissed}
        onDismiss={batch.dismissCircuitBanner}
      />

      {/* Main Layout */}
      <div className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
        {/* Left Sidebar */}
        <aside className="w-full lg:w-[340px] xl:w-[360px] border-b lg:border-b-0 lg:border-r border-gray-200 bg-gray-50 p-3 space-y-3 overflow-y-auto shrink-0">
          {/* Step 1: Reference Image Upload */}
          <section className="bg-white border border-gray-200 rounded-xl p-3 space-y-2.5">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold text-gray-900">1. 上传商品/买家秀参考图</h2>
              <button
                type="button"
                disabled={busy}
                onClick={() => uploadRef.current?.click()}
                className="px-2.5 py-1 text-xs font-medium bg-indigo-600 hover:bg-indigo-700 text-white rounded-md disabled:opacity-50"
              >
                选择图片
              </button>
            </div>
            <input
              ref={uploadRef}
              type="file"
              accept="image/*"
              multiple
              aria-label="上传买家秀参考图"
              className="hidden"
              onChange={e => {
                const list = Array.from(e.target.files ?? [])
                if (list.length > 0) void handleUploadSources(list)
                e.target.value = ''
              }}
            />
            <div
              onDragOver={e => e.preventDefault()}
              onDrop={e => {
                e.preventDefault()
                const list = Array.from(e.dataTransfer.files)
                if (list.length > 0) void handleUploadSources(list)
              }}
              className="border border-dashed border-gray-300 rounded-lg p-3 text-center text-[11px] text-gray-500 bg-gray-50/70"
            >
              拖拽图片到此处，或点击「选择图片」创建待生成任务
            </div>

            <div className="grid grid-cols-2 gap-2 text-xs">
              <label className="space-y-1">
                <span className="text-[11px] text-gray-600">生成模式</span>
                <select
                  aria-label="生成模式"
                  value={mode}
                  onChange={e => setMode(e.target.value as BuyerShowMode)}
                  className="w-full px-2 py-1 bg-white border border-gray-300 rounded text-xs"
                >
                  <option value="triptych">27:16 三联→3×9:16</option>
                  <option value="single">单图买家秀</option>
                </select>
              </label>

              {mode === 'single' && (
                <label className="space-y-1">
                  <span className="text-[11px] text-gray-600">单图比例</span>
                  <select
                    aria-label="单图比例"
                    value={aspectRatio}
                    onChange={e => setAspectRatio(e.target.value as '9:16' | '16:9')}
                    className="w-full px-2 py-1 bg-white border border-gray-300 rounded text-xs"
                  >
                    <option value="9:16">9:16 竖版</option>
                    <option value="16:9">16:9 横版</option>
                  </select>
                </label>
              )}
            </div>

            {burstAvailable && (
              <label className="flex items-center gap-2 text-xs">
                <input type="checkbox" data-testid="buyershow-burst" checked={burst} onChange={event => setBurst(event.target.checked)} />
                {copy.burst}
              </label>
            )}
            {enableFission && <p className="text-xs text-gray-600">{copy.burstHint}</p>}
            <p className="text-xs text-gray-600">{copy.merchant}</p>
            <p className={`text-xs ${sizeHint.blocked ? 'text-amber-800' : 'text-gray-600'}`}>
              {sizeHint.text} {mode === 'triptych' && t('buyerShow.size.triptych', '三联图需要一次生成 27:16 母图；也可切换到单图模式。')}
            </p>
            <label className="block space-y-1">
              <span className="text-[11px] text-gray-600">自定义附加提示词</span>
              <textarea
                rows={2}
                value={customPrompt}
                onChange={e => setCustomPrompt(e.target.value)}
                placeholder="可选：如多件平铺展开、手持质感特写…"
                className="w-full px-2.5 py-1.5 text-xs bg-white border border-gray-300 rounded-md resize-none"
              />
            </label>
            <div className="flex flex-wrap gap-1" role="group" aria-label={copy.tags}>
              {[copy.set, copy.flat, copy.overview, copy.handheld].map(tag => (
                <button key={tag} type="button" className="rounded border border-gray-300 px-2 py-0.5 text-xs" onClick={() => setCustomPrompt(value => {
                  const tags = value.split('\n').map(line => line.trim())
                  return tags.includes(tag) ? value : [value.trimEnd(), tag].filter(Boolean).join('\n')
                })}>
                  + {tag}
                </button>
              ))}
            </div>
          </section>
          <BuyerSceneFolder
            copy={copy} busy={busy} canExport={folderExportEntries.length > 0}
            directory={folderOutput} keepStructure={keepStructure}
            onDirectory={setFolderOutput} onKeepStructure={setKeepStructure}
            onImport={files => void handleFolderImport(files)} onExport={() => void downloadFolder()}
          />

          {/* Step 2: Color Library */}
          <ColorLibraryPanel
            colorLibrary={colorLibrary}
            drawCount={drawCount}
            onDrawCountChange={setDrawCount}
            busy={busy}
            onRefresh={() => void refreshAll()}
            onAddQueue={async name => {
              await runAction(async () => {
                const updated = await buyerShowApi.addColorQueue({ name })
                setColorLibrary(updated)
                setNotice({ type: 'success', text: `已添加色系：${name}` })
              })
            }}
            onDeleteQueue={async (colorId, name) => {
              await runAction(async () => {
                const updated = await buyerShowApi.deleteColorQueue(colorId)
                setColorLibrary(updated)
                setNotice({ type: 'info', text: `已删除色系：${name}` })
              })
            }}
            onUploadImages={async (colorId, files) => {
              await runAction(async () => {
                const updated = await buyerShowApi.uploadColorImages(colorId, files)
                setColorLibrary(updated)
                setNotice({ type: 'success', text: `已上传 ${files.length} 张参考图` })
              })
            }}
            onDeleteImage={async (colorId, index) => {
              await runAction(async () => {
                const updated = await buyerShowApi.deleteColorImage(colorId, index)
                setColorLibrary(updated)
              })
            }}
            onScanFolder={async (colorId, folder) => {
              await runAction(async () => {
                const updated = await buyerShowApi.scanColorFolder(colorId, folder)
                setColorLibrary(updated)
                setNotice({ type: 'success', text: '已扫描本地目录进入色系队列' })
              })
            }}
            onPreview={(url, title) => setLightbox({ url, title })}
          />

          <BuyerShowProductProfileForm
            profile={profile}
            busy={busy}
            onChange={patch => setProfile(previous => ({ ...previous, ...patch }))}
            onIdentify={() => void handleIdentifyProduct()}
            onSave={() => void handleSaveProfile(profile)}
          />
        </aside>

        {/* Right Stage: Task List */}
        <main className="flex-1 min-w-0 flex flex-col overflow-hidden">
          <div className="px-4 py-2 bg-white border-b border-gray-200 flex items-center justify-between gap-2 text-xs shrink-0">
            <div className="flex items-center gap-3">
              <label className="inline-flex items-center gap-1.5 text-gray-700">
                <input
                  type="checkbox"
                  checked={tasks.length > 0 && tasks.every(t => selectedIds.has(t.task_id))}
                  onChange={() => {
                    if (tasks.length === 0) return
                    const all = tasks.every(t => selectedIds.has(t.task_id))
                    setSelectedIds(all ? new Set() : new Set(tasks.map(t => t.task_id)))
                  }}
                  className="rounded border-gray-300 text-indigo-600"
                />
                <span>全选 ({tasks.length})</span>
              </label>

              {selectedIds.size > 0 && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleBatchDelete()}
                  className="px-2.5 py-1 text-rose-600 bg-rose-50 hover:bg-rose-100 rounded-md font-medium disabled:opacity-50"
                >
                  删除选中 ({selectedIds.size})
                </button>
              )}
            </div>
            <span className="text-[11px] text-gray-500">
              仅支持人工审核确认后导出本地 ZIP，不直写千牛
            </span>
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-3">
            {tasks.length === 0 ? (
              <div className="h-72 border-2 border-dashed border-gray-300 rounded-xl flex flex-col items-center justify-center text-center p-6 bg-white">
                <p className="text-sm font-semibold text-gray-700">暂无买家秀任务</p>
                <p className="text-xs text-gray-500 mt-1 mb-3 max-w-md">
                  请在左侧上传商品或原买家秀参考图，并确认多色系参考图库已有图片，即可执行视觉反推、27:16 三联图生成与 3×9:16 自动切片。
                </p>
                <button
                  type="button"
                  onClick={() => uploadRef.current?.click()}
                  className="px-4 py-2 text-xs font-medium bg-indigo-600 hover:bg-indigo-700 text-white rounded-lg"
                >
                  立即上传参考图
                </button>
              </div>
            ) : (
              tasks.map(task => (
                <BuyerShowTaskCard
                  key={task.task_id}
                  task={task}
                  colorQueues={colorLibrary?.queues ?? []}
                  selected={selectedIds.has(task.task_id)}
                  busy={busy}
                  onToggleSelect={tid =>
                    setSelectedIds(prev => {
                      const next = new Set(prev)
                      if (next.has(tid)) next.delete(tid)
                      else next.add(tid)
                      return next
                    })
                  }
                  onReverse={tid => void handleReverse(tid)}
                  onGenerate={(tid, opts) => void handleGenerate(tid, opts)}
                  onTrimBorders={tid => void handleTrimBorders(tid)}
                  onHumanReview={(tid, decision, note) =>
                    void handleHumanReview(tid, decision, note)
                  }
                  onDelete={tid => void handleDeleteTask(tid)}
                  onPreview={(url, title) => setLightbox({ url, title })}
                />
              ))
            )}
          </div>
        </main>
      </div>

      <BuyerShowLightboxModal
        url={lightbox?.url ?? null}
        title={lightbox?.title}
        onClose={() => setLightbox(null)}
      />
    </div>
  )
}
