import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Store } from '../../types'
import { DetailConfigPanel } from './DetailConfigPanel'
import { DetailCompositionPanel } from './DetailCompositionPanel'
import { DetailPreviewModal } from './DetailPreviewModal'
import { DetailReviewModal } from './DetailReviewModal'
import { DetailSlotCard } from './DetailSlotCard'
import { detailStudioApi, formatDetailStudioError } from './detailStudioApi'
import { getDetailModelSizing } from './slotSizeCapabilities'
import type {
  DetailHumanDecision,
  DetailModelCapability,
  DetailProject,
  DetailSlot,
  DetailStudioAiModels,
  StoreItemSummary,
} from './types'

export interface DetailStudioWorkbenchProps {
  store?: Store
  className?: string
}

export function DetailStudioWorkbench({ store, className = '' }: DetailStudioWorkbenchProps) {
  const { t } = useTranslation()
  const storeId = store?.id

  const [models, setModels] = useState<DetailStudioAiModels | null>(null)
  const [modelsLoading, setModelsLoading] = useState(false)
  const [extraCapabilities, setExtraCapabilities] = useState<Record<string, DetailModelCapability>>({})
  const [projects, setProjects] = useState<DetailProject[]>([])
  const [activeProject, setActiveProject] = useState<DetailProject | null>(null)
  const [storeItems, setStoreItems] = useState<StoreItemSummary[]>([])

  const [productName, setProductName] = useState('')
  const [sellingPointsText, setSellingPointsText] = useState('')
  const [presetStyle, setPresetStyle] = useState('现代极简商业风')
  const [userHints, setUserHints] = useState('')
  const [targetWidthPx, setTargetWidthPx] = useState(750)
  const [defaultAspectRatio, setDefaultAspectRatio] = useState('3:4')
  const [defaultResolution, setDefaultResolution] = useState('2K')
  const [aiModel, setAiModel] = useState('')
  const [reviewModel, setReviewModel] = useState('')
  const [autoReview, setAutoReview] = useState(true)
  const [concurrency, setConcurrency] = useState(2)

  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ type: 'info' | 'success' | 'error'; text: string } | null>(null)
  const [reviewingSlot, setReviewingSlot] = useState<DetailSlot | null>(null)
  const [showLongPreview, setShowLongPreview] = useState(false)
  const [showBatchSizeModal, setShowBatchSizeModal] = useState(false)
  const [batchResolution, setBatchResolution] = useState('2K')
  const [batchAspect, setBatchAspect] = useState('3:4')

  const storeRef = useRef(storeId)
  const modelPendingMessageId = useId()

  const applyProjectSnapshot = useCallback((proj: DetailProject) => {
    setActiveProject(proj)
    setProjects(prev => {
      const exists = prev.some(p => p.id === proj.id)
      return exists ? prev.map(p => (p.id === proj.id ? proj : p)) : [proj, ...prev]
    })
    setReviewingSlot(prev =>
      prev ? (proj.slots.find(s => s.slot_id === prev.slot_id) ?? null) : null,
    )
  }, [])

  const syncFormFromProject = useCallback((proj: DetailProject) => {
    applyProjectSnapshot(proj)
    setProductName(proj.product_name || proj.title || '')
    setSellingPointsText(proj.selling_points.join('、'))
    setPresetStyle(proj.preset_style || '现代极简商业风')
    setUserHints(proj.user_hints || '')
    setTargetWidthPx(proj.target_width_px || 750)
    setDefaultAspectRatio(proj.default_aspect_ratio || '3:4')
    setDefaultResolution(proj.default_resolution || '')
    setAiModel(proj.ai_model || '')
    setReviewModel(prev => proj.review_model || prev)
    setAutoReview(proj.auto_review)
  }, [applyProjectSnapshot])

  const loadModels = useCallback(async (refresh = false) => {
    if (refresh) setModelsLoading(true)
    try {
      const data = await detailStudioApi.getAiModels(refresh)
      setModels(data)
      setReviewModel(prev => prev || data.default_review_model || '')
    } catch {
      // Non-fatal: server defaults still apply
    } finally {
      if (refresh) setModelsLoading(false)
    }
  }, [])

  const bootstrap = useCallback(async () => {
    try {
      const list = await detailStudioApi.listProjects(storeId)
      if (storeRef.current !== storeId) return
      if (list.length > 0) {
        setProjects(list)
        syncFormFromProject(list[0])
      } else {
        const created = await detailStudioApi.createProject({
          store_id: storeId,
          preset_style: '现代极简商业风',
        })
        if (storeRef.current !== storeId) return
        setProjects([created])
        syncFormFromProject(created)
      }
      if (storeId) {
        const items = await detailStudioApi.listStoreItems(storeId).catch(() => [])
        if (storeRef.current === storeId) setStoreItems(items)
      } else {
        setStoreItems([])
      }
    } catch (err) {
      setNotice({ type: 'error', text: formatDetailStudioError(err) })
    }
  }, [storeId, syncFormFromProject])

  useEffect(() => {
    storeRef.current = storeId
    setActiveProject(null)
    setProjects([])
    setNotice(null)
    void loadModels(false)
    void bootstrap()
  }, [storeId, loadModels, bootstrap])

  useEffect(() => {
    const projId = activeProject?.id
    const running = activeProject?.batch_state.running
    if (!projId || !running) return
    let disposed = false
    const timer = setInterval(() => {
      void detailStudioApi
        .getProject(projId)
        .then(fresh => {
          if (disposed) return
          applyProjectSnapshot(fresh)
          if (!fresh.batch_state.running) {
            setNotice({
              type: fresh.batch_state.failed > 0 ? 'info' : 'success',
              text: `批量生成结束：成功 ${fresh.batch_state.succeeded} 张，失败 ${fresh.batch_state.failed} 张`,
            })
          }
        })
        .catch(() => {})
    }, 1500)
    return () => {
      disposed = true
      clearInterval(timer)
    }
  }, [activeProject?.id, activeProject?.batch_state.running, applyProjectSnapshot])

  const withBusy = async (fn: () => Promise<void>) => {
    setBusy(true)
    setNotice(null)
    try {
      await fn()
    } catch (err) {
      setNotice({ type: 'error', text: formatDetailStudioError(err) })
    } finally {
      setBusy(false)
    }
  }

  const ensureProject = async (): Promise<DetailProject> => {
    if (activeProject) return activeProject
    const created = await detailStudioApi.createProject({
      store_id: storeId,
      product_name: productName,
      preset_style: presetStyle,
      target_width_px: targetWidthPx,
      default_aspect_ratio: clampedDefault.aspect_ratio,
      default_resolution: clampedDefault.resolution,
    })
    syncFormFromProject(created)
    return created
  }

  const parsePoints = (raw: string) =>
    raw
      .split(/[、,，\n]+/)
      .map(s => s.trim())
      .filter(Boolean)

  const effectiveGenModel = aiModel || models?.default_generation_model || ''
  const capability = models?.model_capabilities?.[effectiveGenModel] ?? extraCapabilities[effectiveGenModel]
  useEffect(() => {
    if (!models || capability) return
    let disposed = false
    void detailStudioApi.getModelCapabilities(effectiveGenModel)
      .then(data => {
        if (disposed) return
        setExtraCapabilities(prev => ({ ...prev, [effectiveGenModel]: data }))
      })
      .catch(err => {
        if (disposed) return
        setNotice({ type: 'error', text: formatDetailStudioError(err) })
      })
    return () => { disposed = true }
  }, [capability, effectiveGenModel, models])

  const sizing = getDetailModelSizing(capability)
  const clampedDefault = sizing.clamp(defaultResolution, defaultAspectRatio)
  const defaultAspectOptions = sizing.getAspectOptions(clampedDefault.resolution)
  const modelSizeBlocked = defaultAspectOptions.length === 0
  const modelSizeMessage = capability?.is_video
    ? t('imageSizes.video', '「{{model}}」是视频模型，不能生成图片，请更换生图模型。', { model: effectiveGenModel })
    : modelSizeBlocked
      ? t('detailStudio.modelSizesUnavailable', '没有可用的详情图尺寸。请刷新网关模型或选择其他生图模型。')
      : null
  const modelPending = Boolean(activeProject && aiModel !== (activeProject.ai_model || ''))
  const batchAspectOptions = sizing.getAspectOptions(batchResolution)
  const batchRunning = Boolean(activeProject?.batch_state.running)
  const isBusy = busy || batchRunning
  const slots = activeProject?.slots ?? []
  const generatedCount = slots.filter(s => Boolean(s.image_url)).length
  const approvedCount = slots.filter(s => s.human_review?.decision === 'approve').length

  const saveMeta = async (proj: DetailProject) => {
    if (modelSizeMessage) throw new Error(modelSizeMessage)
    const saved = await detailStudioApi.updateProject(proj.id, {
      product_name: productName,
      title: productName || proj.title,
      selling_points: parsePoints(sellingPointsText),
      preset_style: presetStyle,
      user_hints: userHints,
      target_width_px: targetWidthPx,
      default_aspect_ratio: clampedDefault.aspect_ratio,
      default_resolution: clampedDefault.resolution,
      ai_model: aiModel,
      review_model: reviewModel,
      auto_review: autoReview,
    })
    syncFormFromProject(saved)
    return saved
  }

  const handleOpenBatchSizeModal = () => {
    const first = slots[0]
    const clamped = sizing.clamp(
      first?.resolution || clampedDefault.resolution,
      first?.aspect_ratio || clampedDefault.aspect_ratio,
    )
    setBatchResolution(clamped.resolution)
    setBatchAspect(clamped.aspect_ratio)
    setShowBatchSizeModal(true)
  }

  return (
    <div data-testid="detail-studio-workbench" className={`space-y-4 text-xs ${className}`}>
      <div className="rounded-xl border border-indigo-100 bg-white p-4 shadow-xs space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-base font-semibold text-gray-900">
              {t('detailStudio.title', '淘宝详情页 7 图成套工作台')}
            </h1>
            <p className="text-[11px] text-gray-500 mt-0.5">
              {t(
                'detailStudio.subtitle',
                '固定 7 段转化骨架：首屏海报 → 机能实测 → 3D 结构 → 防污演示 → 场景融入 → 规格指南 → 质检售后。结果独立存储，不污染主图补齐候选。',
              )}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {projects.length > 0 && (
              <select
                aria-label={t('detailStudio.projectSelect', '选择详情项目')}
                value={activeProject?.id ?? ''}
                disabled={isBusy}
                onChange={e => {
                  const found = projects.find(p => p.id === e.target.value)
                  if (found) syncFormFromProject(found)
                }}
                className="px-2.5 py-1.5 border border-gray-300 rounded-lg bg-white text-xs"
              >
                {projects.map(p => (
                  <option key={p.id} value={p.id}>
                    {p.product_name || p.title || p.id}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              disabled={isBusy}
              onClick={() =>
                void withBusy(async () => {
                  const created = await detailStudioApi.createProject({
                    store_id: storeId,
                    preset_style: presetStyle,
                    target_width_px: targetWidthPx,
                    default_aspect_ratio: clampedDefault.aspect_ratio,
                    default_resolution: clampedDefault.resolution,
                    ai_model: aiModel,
                    review_model: reviewModel,
                    auto_review: autoReview,
                  })
                  syncFormFromProject(created)
                  setNotice({ type: 'success', text: '已新建空白 7 图详情项目' })
                })
              }
              className="px-2.5 py-1.5 rounded-lg border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
            >
              {t('detailStudio.newProject', '新建项目')}
            </button>
            {activeProject && (
              <button
                type="button"
                disabled={isBusy}
                onClick={() =>
                  void withBusy(async () => {
                    const deletingId = activeProject.id
                    await detailStudioApi.deleteProject(deletingId)
                    const rest = projects.filter(p => p.id !== deletingId)
                    if (rest.length > 0) {
                      setProjects(rest)
                      syncFormFromProject(rest[0])
                    } else {
                      const created = await detailStudioApi.createProject({ store_id: storeId })
                      setProjects([created])
                      syncFormFromProject(created)
                    }
                    setNotice({ type: 'info', text: '已删除详情项目' })
                  })
                }
                className="px-2.5 py-1.5 rounded-lg border border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100 disabled:opacity-50"
              >
                {t('detailStudio.deleteProject', '删除项目')}
              </button>
            )}
          </div>
        </div>

        <div className="rounded-lg bg-amber-50/70 border border-amber-200 px-3 py-2 text-[11px] text-amber-900 space-y-0.5">
          <div className="font-medium">
            {t('detailStudio.specBannerTitle', '淘宝详情图规格与发布边界说明')}
          </div>
          <p>
            {t(
              'detailStudio.specBannerDesc',
              '750px/790px 为电商通用经验宽（未在接口技术报告取得硬证据）；620px 为千牛神笔兜底基准宽。生图按标准比例请求后等比缩放到目标定宽（绝不插值放大）。不提供自动发布详情图，请预览与人工确认后导出 ZIP，发布走现有发布流水线人工确认。',
            )}
          </p>
        </div>
      </div>

      {notice && (
        <div
          role="status"
          className={`rounded-lg border px-3 py-2 text-xs ${
            notice.type === 'error'
              ? 'bg-rose-50 border-rose-200 text-rose-800'
              : notice.type === 'success'
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                : 'bg-sky-50 border-sky-200 text-sky-800'
          }`}
        >
          {notice.text}
        </div>
      )}

      <DetailConfigPanel
        storeId={storeId}
        storeItems={storeItems}
        activeProject={activeProject}
        models={models}
        modelsLoading={modelsLoading}
        isBusy={isBusy}
        productName={productName}
        setProductName={setProductName}
        sellingPointsText={sellingPointsText}
        setSellingPointsText={setSellingPointsText}
        presetStyle={presetStyle}
        setPresetStyle={setPresetStyle}
        userHints={userHints}
        setUserHints={setUserHints}
        targetWidthPx={targetWidthPx}
        setTargetWidthPx={setTargetWidthPx}
        defaultAspectRatio={clampedDefault.aspect_ratio}
        onChangeDefaultAspectRatio={setDefaultAspectRatio}
        defaultResolution={clampedDefault.resolution}
        onChangeDefaultResolution={nextRes => {
          const clamped = sizing.clamp(nextRes, clampedDefault.aspect_ratio)
          setDefaultResolution(clamped.resolution)
          setDefaultAspectRatio(clamped.aspect_ratio)
        }}
        resolutionOptions={sizing.resolutions}
        defaultAspectOptions={defaultAspectOptions}
        aiModel={aiModel}
        onChangeAiModel={setAiModel}
        reviewModel={reviewModel}
        setReviewModel={setReviewModel}
        autoReview={autoReview}
        setAutoReview={setAutoReview}
        concurrency={concurrency}
        setConcurrency={setConcurrency}
        aspectBlockedMessage={modelSizeMessage}
        onRefreshModels={() => void loadModels(true)}
        onUploadFiles={files =>
          void withBusy(async () => {
            if (!files || files.length === 0) return
            const proj = await ensureProject()
            const updated = await detailStudioApi.uploadReferences(proj.id, Array.from(files))
            applyProjectSnapshot(updated)
            setNotice({ type: 'success', text: `已导入 ${files.length} 张商品参考图` })
          })
        }
        onRemoveReference={refId =>
          void withBusy(async () => {
            if (!activeProject) return
            const updated = await detailStudioApi.removeReference(activeProject.id, refId)
            applyProjectSnapshot(updated)
          })
        }
        onImportStoreItem={item =>
          void withBusy(async () => {
            const proj = await ensureProject()
            let finalProj = await detailStudioApi.updateProject(proj.id, {
              item_id: item.item_id,
              title: item.title,
              product_name: item.title,
              selling_points: item.selling_points,
            })
            if (item.reference_urls.length > 0) {
              finalProj = await detailStudioApi.importReferencesFromUrls(
                proj.id,
                item.reference_urls.slice(0, 6),
              )
            }
            applyProjectSnapshot(finalProj)
            setProductName(finalProj.product_name || finalProj.title || '')
            setSellingPointsText(finalProj.selling_points.join('、'))
            setNotice({ type: 'success', text: `已导入店铺商品「${item.title}」的标题与参考图` })
          })
        }
        onPlan={useAiExtract =>
          void withBusy(async () => {
            const proj = await ensureProject()
            await saveMeta(proj)
            const planned = await detailStudioApi.planSlots(proj.id, {
              use_ai_extract: useAiExtract,
              product_name: productName,
              selling_points: parsePoints(sellingPointsText),
              preset_style: presetStyle,
              user_hints: userHints,
              review_model: reviewModel || undefined,
            })
            syncFormFromProject(planned)
            setNotice({
              type: 'success',
              text: useAiExtract
                ? '已完成商品视觉解析并规划 7 张详情图提示词'
                : '已按当前商品信息渲染 7 张详情图提示词模板',
            })
          })
        }
        onSaveConfig={() =>
          void withBusy(async () => {
            const proj = await ensureProject()
            await saveMeta(proj)
            setNotice({ type: 'success', text: '详情套图配置已保存' })
          })
        }
      />

      <div className="rounded-xl border border-gray-200 bg-white p-4 shadow-xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-gray-900">
              {t('detailStudio.step2Title', '步骤二：7 图成套槽位编排、批量生成与审核导出')}
            </h2>
            <p className="text-[11px] text-gray-500 mt-0.5">
              已生成 {generatedCount}/7 · 人工已确认 {approvedCount}/7
              {batchRunning && activeProject
                ? ` · 正在批量生成 (${activeProject.batch_state.completed}/${activeProject.batch_state.total})`
                : ''}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {batchRunning ? (
              <button
                type="button"
                data-testid="detail-stop-batch-btn"
                onClick={() =>
                  void withBusy(async () => {
                    if (!activeProject) return
                    const stopped = await detailStudioApi.stopBatch(activeProject.id)
                    applyProjectSnapshot(stopped)
                    setNotice({ type: 'info', text: '已发送停止指令，当前切片完成后将停止后续队列' })
                  })
                }
                className="px-3 py-1.5 rounded-lg bg-rose-600 text-white font-medium hover:bg-rose-700"
              >
                {t('detailStudio.stopBatchBtn', '停止批量生成')}
              </button>
            ) : (
              <>
                <button
                  type="button"
                  data-testid="detail-generate-all-btn"
                  disabled={isBusy || !activeProject?.references.length || modelSizeBlocked}
                  onClick={() =>
                    void withBusy(async () => {
                      const proj = await ensureProject()
                      await saveMeta(proj)
                      const started = await detailStudioApi.batchGenerate(proj.id, {
                        only_pending: true,
                        only_failed: false,
                        concurrency,
                        target_width_px: targetWidthPx,
                        ai_model: aiModel || undefined,
                        review_model: reviewModel || undefined,
                        auto_review: autoReview,
                      })
                      applyProjectSnapshot(started)
                      setNotice({ type: 'info', text: '已启动 7 图详情成套生成队列，请稍候…' })
                    })
                  }
                  className="px-3.5 py-1.5 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-700 disabled:opacity-50"
                >
                  {t('detailStudio.generateAllBtn', '一键成套生成（待处理槽位）')}
                </button>
                <button
                  type="button"
                  disabled={isBusy || !activeProject?.references.length || modelSizeBlocked}
                  onClick={() =>
                    void withBusy(async () => {
                      const proj = await ensureProject()
                      await saveMeta(proj)
                      const started = await detailStudioApi.batchGenerate(proj.id, {
                        only_pending: false,
                        only_failed: true,
                        concurrency,
                        target_width_px: targetWidthPx,
                        ai_model: aiModel || undefined,
                        review_model: reviewModel || undefined,
                        auto_review: autoReview,
                      })
                      applyProjectSnapshot(started)
                      setNotice({ type: 'info', text: '已启动失败项重试队列' })
                    })
                  }
                  className="px-2.5 py-1.5 rounded-lg border border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100 disabled:opacity-50"
                >
                  {t('detailStudio.retryFailedBtn', '仅重试失败项')}
                </button>
                <button
                  type="button"
                  data-testid="detail-batch-size-btn"
                  disabled={isBusy || !activeProject || slots.length === 0 || modelSizeBlocked}
                  onClick={handleOpenBatchSizeModal}
                  className="px-2.5 py-1.5 rounded-lg border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
                >
                  {t('detailStudio.batchSizeBtn', '批量设尺寸/分辨率')}
                </button>
              </>
            )}
            <button
              type="button"
              data-testid="detail-long-preview-btn"
              disabled={!activeProject}
              onClick={() => setShowLongPreview(true)}
              className="px-3 py-1.5 rounded-lg border border-gray-300 bg-white text-gray-700 font-medium hover:bg-gray-50 disabled:opacity-50"
            >
              {t('detailStudio.longPreviewBtn', '长图拼版预览')}
            </button>
            {activeProject && generatedCount > 0 && (
              <a
                href={detailStudioApi.exportZipUrl(activeProject.id, false)}
                download
                data-testid="detail-export-zip-link"
                className="px-3 py-1.5 rounded-lg bg-emerald-600 text-white font-medium hover:bg-emerald-700"
              >
                {t('detailStudio.exportAllZip', '导出全部 ZIP')}
              </a>
            )}
            {activeProject && approvedCount > 0 && (
              <a
                href={detailStudioApi.exportZipUrl(activeProject.id, true)}
                download
                className="px-2.5 py-1.5 rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-800 font-medium hover:bg-emerald-100"
              >
                {t('detailStudio.exportApprovedZip', '仅导出已确认 ZIP')} ({approvedCount})
              </a>
            )}
          </div>
        </div>

        {activeProject && (
          <DetailCompositionPanel key={activeProject.id} project={activeProject} busy={isBusy}
            onAsset={(role, file) => void withBusy(async () => {
              const updated = file
                ? await detailStudioApi.uploadComposition(activeProject.id, role, file)
                : await detailStudioApi.removeComposition(activeProject.id, role)
              applyProjectSnapshot(updated)
            })} />
        )}
        {modelPending && (
          <p id={modelPendingMessageId} role="status" className="text-xs text-amber-800">
            {t('detailStudio.pendingImageModel', '生图模型尚未保存。请先点击「保存规格配置」再调整单槽尺寸。生成时会保存当前配置并调整不兼容的槽位尺寸。')}
          </p>
        )}
        <div className="space-y-3">
          {slots.map(slot => (
            <DetailSlotCard
              key={slot.slot_id}
              slot={slot}
              references={activeProject?.references ?? []}
              sizing={sizing}
              defaultResolution={activeProject?.default_resolution || ''}
              sizeLockedBy={modelPending ? modelPendingMessageId : undefined}
              busy={isBusy}
              onSavePrompt={(slotId, prompt) =>
                withBusy(async () => {
                  if (!activeProject) return
                  const updated = await detailStudioApi.updateSlot(activeProject.id, slotId, { prompt })
                  applyProjectSnapshot(updated)
                })
              }
              onChangeSlotSize={(slotId, resolution, aspect) =>
                withBusy(async () => {
                  if (!activeProject || modelPending) return
                  const updated = await detailStudioApi.updateSlot(activeProject.id, slotId, {
                    resolution,
                    aspect_ratio: aspect,
                  })
                  applyProjectSnapshot(updated)
                })
              }
              onChangeRefIndex={(slotId, refIdx) =>
                withBusy(async () => {
                  if (!activeProject) return
                  const updated = await detailStudioApi.updateSlot(activeProject.id, slotId, {
                    ref_image_index: refIdx,
                  })
                  applyProjectSnapshot(updated)
                })
              }
              onRefinePrompt={(slotId, feedback) =>
                withBusy(async () => {
                  if (!activeProject) return
                  const updated = await detailStudioApi.refineSlot(activeProject.id, slotId, {
                    feedback,
                    review_model: reviewModel || undefined,
                  })
                  applyProjectSnapshot(updated)
                  setNotice({ type: 'success', text: `已通过 AI 优化 ${slot.stage_name} 提示词` })
                })
              }
              onGenerateOne={(slotId, prompt) =>
                withBusy(async () => {
                  if (!activeProject) return
                  const saved = await saveMeta(activeProject)
                  const savedSlot = saved.slots.find(s => s.slot_id === slotId)
                  const updated = await detailStudioApi.generateSlot(saved.id, slotId, {
                    prompt,
                    aspect_ratio: savedSlot?.aspect_ratio,
                    resolution: savedSlot?.resolution,
                    ref_image_index: slot.ref_image_index,
                    target_width_px: targetWidthPx,
                    ai_model: aiModel || undefined,
                    review_model: reviewModel || undefined,
                    auto_review: autoReview,
                  })
                  applyProjectSnapshot(updated)
                  setNotice({ type: 'success', text: `${slot.stage_name} 详情图已生成` })
                })
              }
              onAiReview={slotId =>
                withBusy(async () => {
                  if (!activeProject) return
                  const updated = await detailStudioApi.reviewSlot(
                    activeProject.id,
                    slotId,
                    reviewModel || undefined,
                  )
                  applyProjectSnapshot(updated)
                })
              }
              onOpenReviewModal={s => setReviewingSlot(s)}
            />
          ))}
        </div>
      </div>

      {activeProject && reviewingSlot && (
        <DetailReviewModal
          slot={reviewingSlot}
          references={activeProject.references}
          productName={activeProject.product_name || activeProject.title}
          busy={isBusy}
          onClose={() => setReviewingSlot(null)}
          onAiReview={slotId =>
            withBusy(async () => {
              const updated = await detailStudioApi.reviewSlot(
                activeProject.id,
                slotId,
                reviewModel || undefined,
              )
              applyProjectSnapshot(updated)
            })
          }
          onHumanReview={(slotId, decision: DetailHumanDecision, note, checklist) =>
            withBusy(async () => {
              const updated = await detailStudioApi.humanReviewSlot(activeProject.id, slotId, {
                decision,
                note,
                checklist,
              })
              applyProjectSnapshot(updated)
              setReviewingSlot(null)
              setNotice({
                type: decision === 'approve' ? 'success' : 'info',
                text: decision === 'approve' ? '已确认该详情图可用' : '已标记退回，可按意见润色重做',
              })
            })
          }
          onRefineAndRegenerate={(slotId, note) =>
            withBusy(async () => {
              await saveMeta(activeProject)
              const refinedProj = await detailStudioApi.refineSlot(activeProject.id, slotId, {
                feedback: note,
                review_model: reviewModel || undefined,
              })
              const nextSlot = refinedProj.slots.find(s => s.slot_id === slotId)
              const generated = await detailStudioApi.generateSlot(activeProject.id, slotId, {
                prompt: nextSlot?.prompt,
                aspect_ratio: nextSlot?.aspect_ratio,
                resolution: nextSlot?.resolution,
                ref_image_index: nextSlot?.ref_image_index,
                target_width_px: targetWidthPx,
                ai_model: aiModel || undefined,
                review_model: reviewModel || undefined,
                auto_review: autoReview,
              })
              applyProjectSnapshot(generated)
              setNotice({ type: 'success', text: '已按意见润色提示词并重新生成该详情图' })
            })
          }
        />
      )}

      {activeProject && showLongPreview && (
        <DetailPreviewModal
          project={activeProject}
          onClose={() => setShowLongPreview(false)}
        />
      )}

      {activeProject && showBatchSizeModal && (
        <div
          role="dialog"
          aria-modal="true"
          data-testid="detail-batch-size-dialog"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
        >
          <div className="w-full max-w-md rounded-xl border border-gray-200 bg-white p-4 shadow-xl space-y-3">
            <div>
              <h3 className="text-sm font-semibold text-gray-900">
                {t('detailStudio.batchSizeTitle', '批量设置尺寸与分辨率')}
              </h3>
              <p className="text-[11px] text-gray-500 mt-0.5">
                {t(
                  'detailStudio.batchSizeDesc',
                  '选项按当前生图模型能力联动，确认后将统一应用到全部 7 个详情槽位。',
                )}
              </p>
            </div>
            <div className="grid grid-cols-1 gap-3">
              <label className="space-y-1">
                <span className="text-gray-700 font-medium">
                  {t('detailStudio.slotResolution', '分辨率')}
                </span>
                <select
                  aria-label="批量分辨率"
                  value={batchResolution}
                  disabled={sizing.resolutions.length <= 1}
                  onChange={e => {
                    const clamped = sizing.clamp(e.target.value, batchAspect)
                    setBatchResolution(clamped.resolution)
                    setBatchAspect(clamped.aspect_ratio)
                  }}
                  className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white disabled:bg-gray-100"
                >
                  {sizing.resolutions.map(opt => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1">
                <span className="text-gray-700 font-medium">
                  {t('detailStudio.slotAspect', '切片尺寸')}
                </span>
                <select
                  aria-label="批量尺寸"
                  value={batchAspect}
                  onChange={e => setBatchAspect(e.target.value)}
                  className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
                >
                  {batchAspectOptions.map(opt => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setShowBatchSizeModal(false)}
                className="px-3 py-1.5 rounded-lg border border-gray-300 bg-white text-gray-700 hover:bg-gray-50"
              >
                {t('detailStudio.cancel', '取消')}
              </button>
              <button
                type="button"
                data-testid="detail-batch-size-apply-btn"
                disabled={isBusy}
                onClick={() =>
                  void withBusy(async () => {
                    await saveMeta(activeProject)
                    const updated = await detailStudioApi.batchUpdateSlotSizes(activeProject.id, {
                      resolution: batchResolution,
                      aspect_ratio: batchAspect,
                    })
                    applyProjectSnapshot(updated)
                    setDefaultResolution(batchResolution)
                    setDefaultAspectRatio(batchAspect)
                    setShowBatchSizeModal(false)
                    setNotice({
                      type: 'success',
                      text: `已将全部 7 个详情槽位设为 ${batchAspect} / ${batchResolution}`,
                    })
                  })
                }
                className="px-3.5 py-1.5 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-700 disabled:opacity-50"
              >
                {t('detailStudio.applyAllSlots', '应用到全部 7 槽')}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
