import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ModalShell } from '../ui/ModalShell'
import { FreeStudioComposer } from './FreeStudioComposer'
import { SessionSidebar } from './SessionSidebar'
import { TurnCard } from './TurnCard'
import { FreeStudioNodeCanvas } from './FreeStudioNodeCanvas'
import { formatFreeStudioError, freeStudioApi } from './freeStudioApi'
import {
  DEFAULT_REFERENCE_STRENGTHS,
  normalizeReferenceStrengths,
  type ReferenceStrengths,
} from './referenceControl'
import { clampModelSizeSelection, getFreeStudioModelSizing } from './sizeCapabilities'
import type {
  FreeStudioDraft as FreeStudioDraftShape,
  FreeStudioMode,
  FreeStudioModelsResponse,
  FreeStudioSessionDetail,
  FreeStudioSessionSummary,
  FreeStudioTurn,
  PromptLibraryItem,
  ReferenceAsset,
} from './types'

type ConfirmState =
  | { kind: 'session'; sessionId: string; title: string }
  | { kind: 'turn'; sessionId: string; turnId: string }
  | { kind: 'clearAll' }
  | null

type LightboxState = {
  images: Array<{ url: string; title: string }>
  index: number
} | null

export type FreeStudioDraft = FreeStudioDraftShape

export interface FreeStudioWorkbenchProps {
  className?: string
  initialDraft?: FreeStudioDraft
}

export function FreeStudioWorkbench({ className = '', initialDraft }: FreeStudioWorkbenchProps) {
  const { t } = useTranslation()

  const [modelsInfo, setModelsInfo] = useState<FreeStudioModelsResponse | null>(null)
  const [modelsLoading, setModelsLoading] = useState(false)
  const [sessions, setSessions] = useState<FreeStudioSessionSummary[]>([])
  const [sessionsLoading, setSessionsLoading] = useState(false)
  const [activeSession, setActiveSession] = useState<FreeStudioSessionDetail | null>(null)
  const [viewMode, setViewMode] = useState<'list' | 'canvas' | 'nodecanvas'>('list')
  const [canvasCols, setCanvasCols] = useState<number>(3)

  const [mode, setMode] = useState<FreeStudioMode>(initialDraft ? 'edit' : 'generate')
  const [promptDraft, setPromptDraft] = useState<{ text: string; template?: PromptLibraryItem | null }>({ text: initialDraft?.prompt ?? '' })
  const { text: prompt, template: promptTemplate = null } = promptDraft
  const [model, setModel] = useState(initialDraft?.model ?? '')
  const [outputSize, setOutputSize] = useState(initialDraft?.outputSize || '2k')
  const [aspectRatio, setAspectRatio] = useState(initialDraft?.aspect ?? '')
  const [count, setCount] = useState(1)
  const [references, setReferences] = useState<ReferenceAsset[]>(initialDraft ? [initialDraft.reference] : [])
  const [referenceStrengths, setReferenceStrengths] = useState<ReferenceStrengths>(
    DEFAULT_REFERENCE_STRENGTHS,
  )

  const [submitting, setSubmitting] = useState(false)
  const [uploadingRefs, setUploadingRefs] = useState(false)
  const [notice, setNotice] = useState<{ type: 'info' | 'success' | 'error'; text: string } | null>(
    null,
  )
  const [confirmState, setConfirmState] = useState<ConfirmState>(null)
  const [lightbox, setLightbox] = useState<LightboxState>(null)

  const modelRef = useRef(model)
  const outputSizeRef = useRef(outputSize)
  const aspectRatioRef = useRef(aspectRatio)
  modelRef.current = model
  outputSizeRef.current = outputSize
  aspectRatioRef.current = aspectRatio

  const selectedModelId = model || modelsInfo?.default_generation_model || ''
  const selectedModelCap = modelsInfo?.model_capabilities[selectedModelId]
  const sizing = useMemo(
    () => getFreeStudioModelSizing(selectedModelId, selectedModelCap),
    [selectedModelId, selectedModelCap],
  )

  const syncSelectionForModel = useCallback(
    (nextModel: string, desiredSize: string, desiredAspect: string) => {
      const cap = modelsInfo?.model_capabilities[nextModel]
      const clamped = clampModelSizeSelection(nextModel, desiredSize, desiredAspect, cap)
      setModel(nextModel)
      if (clamped.outputSize) setOutputSize(clamped.outputSize)
      setAspectRatio(clamped.aspectRatio)
    },
    [modelsInfo],
  )

  const loadModels = useCallback(async (refresh = false) => {
    if (refresh) setModelsLoading(true)
    try {
      const data = await freeStudioApi.getModels(refresh)
      setModelsInfo(data)
      const chosen =
        modelRef.current || data.default_generation_model || data.generation_models[0] || ''
      if (chosen) {
        const clamped = clampModelSizeSelection(
          chosen,
          outputSizeRef.current,
          aspectRatioRef.current,
          data.model_capabilities[chosen],
        )
        setModel(chosen)
        if (clamped.outputSize) setOutputSize(clamped.outputSize)
        setAspectRatio(clamped.aspectRatio)
      }
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      if (refresh) setModelsLoading(false)
    }
  }, [])

  const loadSessions = useCallback(async () => {
    setSessionsLoading(true)
    try {
      const list = await freeStudioApi.listSessions()
      setSessions(list)
      setActiveSession(prev => {
        if (prev && list.some(s => s.id === prev.id)) return prev
        return null
      })
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      setSessionsLoading(false)
    }
  }, [])

  const openSession = useCallback(async (sessionId: string) => {
    try {
      const detail = await freeStudioApi.getSession(sessionId)
      setActiveSession(detail)
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }, [])

  useEffect(() => {
    void loadModels(false)
    void loadSessions()
  }, [loadModels, loadSessions])

  // Auto-select latest session on initial load if none picked yet
  useEffect(() => {
    if (!activeSession && sessions.length > 0) {
      const id = initialDraft ? initialDraft.sessionId : sessions[0].id
      if (id && sessions.some(session => session.id === id)) void openSession(id)
    }
  }, [activeSession, sessions, openSession, initialDraft])

  const hasLoadingTurn = useMemo(() => {
    const activeBusy = activeSession?.turns.some(
      turn =>
        !turn.results_deleted &&
        (turn.status === 'queued' || turn.status === 'generating'),
    )
    const listBusy = sessions.some(s => s.active_count > 0)
    return Boolean(activeBusy || listBusy)
  }, [activeSession, sessions])

  useEffect(() => {
    if (!hasLoadingTurn) return
    const timer = window.setInterval(() => {
      void freeStudioApi.listSessions().then(setSessions).catch(() => {})
      if (activeSession) {
        void freeStudioApi
          .getSession(activeSession.id)
          .then(setActiveSession)
          .catch(() => {})
      }
    }, 1200)
    return () => window.clearInterval(timer)
  }, [hasLoadingTurn, activeSession])

  const handleModelChange = (nextModel: string) => {
    syncSelectionForModel(nextModel, outputSize, aspectRatio)
  }

  const handleOutputSizeChange = (nextSize: string) => {
    const clamped = clampModelSizeSelection(
      selectedModelId,
      nextSize,
      aspectRatio,
      selectedModelCap,
    )
    setOutputSize(clamped.outputSize || nextSize)
    setAspectRatio(clamped.aspectRatio)
  }

  const handleUploadFiles = async (files: File[]) => {
    setUploadingRefs(true)
    setNotice(null)
    try {
      const uploaded = await freeStudioApi.uploadReferences(files, 'general')
      setReferences(prev => [...prev, ...uploaded])
      setMode('edit')
      setNotice({
        type: 'success',
        text: t('freeStudio.refUploaded', '已添加 {{count}} 张参考图，已切换至图生图模式', {
          count: uploaded.length,
        }),
      })
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      setUploadingRefs(false)
    }
  }

  const handleUseImageAsReference = async (turnId: string, imageId: string) => {
    if (!activeSession) return
    setUploadingRefs(true)
    setNotice(null)
    try {
      const asset = await freeStudioApi.createReferenceFromImage({
        session_id: activeSession.id,
        turn_id: turnId,
        image_id: imageId,
        usage: 'general',
      })
      setReferences(prev => [...prev, asset])
      setMode('edit')
      setNotice({
        type: 'success',
        text: t('freeStudio.addedResultAsRef', '已将该图加入参考图区，可继续调整提示词或强度'),
      })
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      setUploadingRefs(false)
    }
  }

  const handleSubmit = async () => {
    const cleanPrompt = prompt.trim()
    if (!cleanPrompt) return
    setSubmitting(true)
    setNotice(null)
    try {
      const effectiveMode: FreeStudioMode = references.length > 0 ? 'edit' : 'generate'
      const res = await freeStudioApi.createTurn({
        session_id: activeSession?.id ?? initialDraft?.sessionId ?? null,
        ...(promptTemplate && cleanPrompt === promptTemplate.prompt
          ? { prompt_template_id: promptTemplate.id }
          : { prompt: cleanPrompt }),
        model: selectedModelId || undefined,
        mode: effectiveMode,
        output_size: outputSize,
        aspect_ratio: aspectRatio,
        count,
        references: references.map(r => ({
          ref_id: r.ref_id,
          usage: r.usage,
          name: r.name,
        })),
        reference_strengths: effectiveMode === 'edit' ? referenceStrengths : undefined,
      })
      setActiveSession(res.session)
      setPromptDraft({ text: '' })
      const list = await freeStudioApi.listSessions()
      setSessions(list)
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      setSubmitting(false)
    }
  }

  const handleReuseConfig = (turn: FreeStudioTurn) => {
    setPromptDraft({ text: turn.prompt })
    const targetModel = turn.model || selectedModelId
    syncSelectionForModel(targetModel, turn.output_size, turn.aspect_ratio)
    setCount(Math.min(20, Math.max(1, turn.count || 1)))
    setReferences(turn.references)
    setReferenceStrengths(normalizeReferenceStrengths(turn.reference_strengths))
    setMode(turn.references.length > 0 ? 'edit' : 'generate')
    setNotice({
      type: 'info',
      text: t('freeStudio.reusedConfig', '已复用该轮提示词与参数配置'),
    })
  }

  const handleRegenerateTurn = async (turnId: string) => {
    if (!activeSession) return
    setNotice(null)
    try {
      const res = await freeStudioApi.regenerateTurn(activeSession.id, turnId)
      setActiveSession(res.session)
      setSessions(await freeStudioApi.listSessions())
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const handleRetryImage = async (turnId: string, imageId: string) => {
    if (!activeSession) return
    setNotice(null)
    try {
      const res = await freeStudioApi.retryImage(activeSession.id, turnId, imageId)
      setActiveSession(res.session)
      setSessions(await freeStudioApi.listSessions())
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const handleCancelTurn = async (turnId: string) => {
    if (!activeSession) return
    try {
      const updated = await freeStudioApi.cancelTurn(activeSession.id, turnId)
      setActiveSession(updated)
      setSessions(await freeStudioApi.listSessions())
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const handleRenameSession = async (sessionId: string, title: string) => {
    try {
      const updated = await freeStudioApi.renameSession(sessionId, title)
      if (activeSession?.id === sessionId) setActiveSession(updated)
      setSessions(await freeStudioApi.listSessions())
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const executeConfirm = async () => {
    const target = confirmState
    setConfirmState(null)
    if (!target) return
    try {
      if (target.kind === 'clearAll') {
        await freeStudioApi.clearSessions()
        setSessions([])
        setActiveSession(null)
        setNotice({ type: 'info', text: t('freeStudio.clearedAll', '已清空全部会话') })
        return
      }
      if (target.kind === 'session') {
        await freeStudioApi.deleteSession(target.sessionId)
        const nextList = await freeStudioApi.listSessions()
        setSessions(nextList)
        if (activeSession?.id === target.sessionId) {
          setActiveSession(null)
          if (nextList.length > 0) await openSession(nextList[0].id)
        }
        return
      }
      if (target.kind === 'turn') {
        const updated = await freeStudioApi.deleteTurn(target.sessionId, target.turnId, 'all')
        setActiveSession(updated)
        setSessions(await freeStudioApi.listSessions())
      }
    } catch (err) {
      setNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const modelLabels = modelsInfo?.model_labels ?? {}
  const canvasImages = useMemo(() => {
    if (!activeSession) return []
    return activeSession.turns.flatMap((turn, turnIndex) =>
      turn.results_deleted
        ? []
        : turn.images
            .filter(im => im.status === 'success' && im.image_url)
            .map(im => ({
              turnId: turn.id,
              turnIndex,
              prompt: turn.prompt,
              image: im,
              url: im.image_url as string,
              title: `第 ${turnIndex + 1} 轮 · 图 ${im.index + 1}`,
            })),
    )
  }, [activeSession])

  const healthSummary = useMemo(() => {
    if (!modelsInfo?.gateway_health?.length) return null
    const totalKeys = modelsInfo.gateway_health.reduce((sum, g) => sum + g.key_count, 0)
    const cooled = modelsInfo.gateway_health.reduce((sum, g) => sum + g.cooled_count, 0)
    return { totalKeys, cooled }
  }, [modelsInfo])

  return (
    <section
      data-testid="free-studio-workbench"
      className={`flex h-full min-h-[640px] flex-col gap-3 p-3 sm:p-4 ${className}`}
    >
      {/* Top Bar */}
      <header className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-gray-200 bg-white px-4 py-2.5 shadow-xs">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-sm font-bold text-gray-900">
            {t('freeStudio.title', '自由生图工作台')}
          </h1>
          <span className="rounded-full bg-gray-100 px-2 py-0.5 text-[11px] text-gray-600">
            {t('freeStudio.subtitle', '不绑商品 · 多轮会话 · 1–20 张并发')}
          </span>
          {modelsInfo?.fake && (
            <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800">
              VISION_FAKE 离线模式
            </span>
          )}
          {healthSummary && healthSummary.totalKeys > 0 && (
            <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] text-emerald-700">
              {t('freeStudio.gatewayKeysHealth', '网关密钥 {{total}} 个 · 冷却 {{cooled}} 个', {
                total: healthSummary.totalKeys,
                cooled: healthSummary.cooled,
              })}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-lg border border-gray-200 bg-gray-100 p-0.5">
            <button
              type="button"
              onClick={() => setViewMode('list')}
              className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                viewMode === 'list'
                  ? 'bg-white text-gray-900 shadow-xs'
                  : 'text-gray-600 hover:text-gray-900'
              }`}
            >
              {t('freeStudio.listView', '对话列表')}
            </button>
            <button
              type="button"
              onClick={() => setViewMode('canvas')}
              className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                viewMode === 'canvas'
                  ? 'bg-white text-gray-900 shadow-xs'
                  : 'text-gray-600 hover:text-gray-900'
              }`}
            >
              {t('freeStudio.canvasView', '画布视图')}
            </button>
            <button
              type="button"
              onClick={() => setViewMode('nodecanvas')}
              className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                viewMode === 'nodecanvas'
                  ? 'bg-white text-gray-900 shadow-xs'
                  : 'text-gray-600 hover:text-gray-900'
              }`}
            >
              {t('freeStudio.nodeCanvasView', '节点画布')}
            </button>
          </div>
        </div>
      </header>

      {/* Gateway readiness / notice banners */}
      {modelsInfo && !modelsInfo.gateway_ready && (
        <div
          role="alert"
          className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2 text-xs text-amber-900"
        >
          {modelsInfo.gateway_reason ||
            t('freeStudio.gatewayUnconfigured', '未配置生图网关凭据，请先在设置中配置后再试。')}
        </div>
      )}

      {notice && (
        <div
          role={notice.type === 'error' ? 'alert' : 'status'}
          className={`flex items-center justify-between gap-2 rounded-lg border px-3.5 py-2 text-xs ${
            notice.type === 'error'
              ? 'border-rose-200 bg-rose-50 text-rose-800'
              : notice.type === 'success'
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-sky-200 bg-sky-50 text-sky-800'
          }`}
        >
          <span>{notice.text}</span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="text-xs opacity-70 hover:opacity-100"
          >
            ×
          </button>
        </div>
      )}

      {/* Main Split Workspace */}
      {viewMode === 'nodecanvas' ? (
        <div className="min-h-0 flex-1">
          <FreeStudioNodeCanvas
            initialDraft={initialDraft}
            session={activeSession}
            modelsInfo={modelsInfo}
            imageCount={canvasImages.length}
            onSessionUpdated={nextSession => {
              setActiveSession(nextSession)
              void freeStudioApi.listSessions().then(setSessions).catch(() => {})
            }}
            onNotice={setNotice}
            onPreviewImage={(url, title) =>
              setLightbox({ images: [{ url, title: title || '预览' }], index: 0 })
            }
          />
        </div>
      ) : (
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 lg:grid-cols-[260px_1fr]">
        <SessionSidebar
          sessions={sessions}
          selectedSessionId={activeSession?.id ?? null}
          loading={sessionsLoading}
          onCreateNew={() => {
            setActiveSession(null)
            setPromptDraft({ text: '' })
          }}
          onSelectSession={id => void openSession(id)}
          onRenameSession={handleRenameSession}
          onDeleteSession={id => {
            const found = sessions.find(s => s.id === id)
            setConfirmState({ kind: 'session', sessionId: id, title: found?.title ?? '' })
          }}
          onClearAll={() => setConfirmState({ kind: 'clearAll' })}
        />

        <div className="flex min-h-0 flex-col gap-3">
          {/* Turns or Canvas Viewport */}
          <div className="min-h-0 flex-1 overflow-y-auto rounded-xl border border-gray-200 bg-gray-50/70 p-3 space-y-3">
            {!activeSession || activeSession.turns.length === 0 ? (
              <div className="flex h-full min-h-[240px] flex-col items-center justify-center gap-2 text-center text-sm text-gray-500">
                <p className="font-medium text-gray-700">
                  {t('freeStudio.emptyCanvasTitle', '开始你的自由创作')}
                </p>
                <p className="max-w-md text-xs text-gray-500">
                  {t(
                    'freeStudio.emptyCanvasHint',
                    '支持纯文生图与多参考图图生图，可选 1K/2K/4K 档位，单轮最多 20 张并发出图并支持单张重新生成。',
                  )}
                </p>
              </div>
            ) : viewMode === 'canvas' ? (
              <div className="space-y-3">
                <div className="flex items-center justify-between rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs text-gray-600">
                  <span>
                    {t('freeStudio.canvasStats', '共 {{count}} 张成图', {
                      count: canvasImages.length,
                    })}
                  </span>
                  <label className="flex items-center gap-2">
                    <span>{t('freeStudio.gridDensity', '列数')}</span>
                    <input
                      type="range"
                      min={2}
                      max={5}
                      value={canvasCols}
                      onChange={e => setCanvasCols(Number(e.target.value))}
                      className="w-24 accent-indigo-600"
                    />
                  </label>
                </div>
                <div
                  className="grid gap-3"
                  style={{ gridTemplateColumns: `repeat(${canvasCols}, minmax(0, 1fr))` }}
                >
                  {canvasImages.map((item, idx) => (
                    <div
                      key={item.image.id}
                      className="overflow-hidden rounded-lg border border-gray-200 bg-white shadow-xs"
                    >
                      <button
                        type="button"
                        onClick={() =>
                          setLightbox({
                            images: canvasImages.map(c => ({ url: c.url, title: c.title })),
                            index: idx,
                          })
                        }
                        className="block aspect-square w-full bg-gray-100"
                      >
                        <img
                          src={item.url}
                          alt={item.title}
                          className="h-full w-full object-cover"
                        />
                      </button>
                      <div className="p-2 space-y-1.5">
                        <p className="line-clamp-2 text-[11px] text-gray-700">{item.prompt}</p>
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            onClick={() => void handleRetryImage(item.turnId, item.image.id)}
                            className="flex-1 rounded border border-gray-300 bg-white px-2 py-0.5 text-[11px] text-gray-700 hover:bg-gray-50"
                          >
                            {t('freeStudio.regenerateSingle', '单张重新生成')}
                          </button>
                          <button
                            type="button"
                            onClick={() =>
                              void handleUseImageAsReference(item.turnId, item.image.id)
                            }
                            className="rounded border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] text-indigo-700 hover:bg-indigo-100"
                          >
                            {t('freeStudio.asRef', '作参考')}
                          </button>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              activeSession.turns.map((turn, idx) => (
                <TurnCard
                  key={turn.id}
                  sessionId={activeSession.id}
                  turn={turn}
                  turnIndex={idx}
                  modelLabel={modelLabels[turn.model] || turn.model}
                  onReuseConfig={handleReuseConfig}
                  onRegenerateTurn={tid => void handleRegenerateTurn(tid)}
                  onDeleteTurn={tid =>
                    setConfirmState({ kind: 'turn', sessionId: activeSession.id, turnId: tid })
                  }
                  onCancelTurn={tid => void handleCancelTurn(tid)}
                  onRetryImage={(tid, iid) => void handleRetryImage(tid, iid)}
                  onUseImageAsReference={(tid, iid) => void handleUseImageAsReference(tid, iid)}
                  onPreviewImages={(images, index) => setLightbox({ images, index })}
                />
              ))
            )}
          </div>

          <FreeStudioComposer
            mode={mode}
            prompt={prompt}
            promptTemplate={promptTemplate}
            model={selectedModelId}
            outputSize={outputSize}
            aspectRatio={aspectRatio}
            count={count}
            references={references}
            referenceStrengths={referenceStrengths}
            modelsInfo={modelsInfo}
            modelsLoading={modelsLoading}
            sizing={sizing}
            submitting={submitting}
            uploadingRefs={uploadingRefs}
            onModeChange={nextMode => {
              if (nextMode === 'generate' && references.length > 0) return
              setMode(nextMode)
            }}
            onPromptChange={text => setPromptDraft(prev => ({ ...prev, text }))}
            onSelectPromptTemplate={(template, fillPrompt) => setPromptDraft(prev => ({
              template, text: fillPrompt && template ? template.prompt : prev.text,
            }))}
            onModelChange={handleModelChange}
            onOutputSizeChange={handleOutputSizeChange}
            onAspectRatioChange={setAspectRatio}
            onCountChange={setCount}
            onUploadFiles={handleUploadFiles}
            onRefreshModels={() => void loadModels(true)}
            onChangeRefUsage={(refId, usage) =>
              setReferences(prev =>
                prev.map(r => (r.ref_id === refId ? { ...r, usage } : r)),
              )
            }
            onRemoveRef={refId => {
              setReferences(prev => {
                const next = prev.filter(r => r.ref_id !== refId)
                if (next.length === 0) setMode('generate')
                return next
              })
            }}
            onClearAllRefs={() => {
              setReferences([])
              setMode('generate')
            }}
            onChangeStrength={(key, value) =>
              setReferenceStrengths(prev =>
                normalizeReferenceStrengths({ ...prev, [key]: value }),
              )
            }
            onResetStrengths={() => setReferenceStrengths(DEFAULT_REFERENCE_STRENGTHS)}
            onPreviewImage={(url, title) =>
              setLightbox({ images: [{ url, title: title || '参考图' }], index: 0 })
            }
            onSubmit={handleSubmit}
          />
        </div>
      </div>
      )}

      {/* Delete Confirmation Modal */}
      {confirmState && (
        <ModalShell>
          <div className="p-5 space-y-4">
            <h2 className="text-sm font-bold text-gray-900">
              {confirmState.kind === 'clearAll'
                ? t('freeStudio.confirmClearTitle', '确认清空全部会话')
                : confirmState.kind === 'session'
                  ? t('freeStudio.confirmDeleteSessionTitle', '确认删除会话')
                  : t('freeStudio.confirmDeleteTurnTitle', '确认删除本轮')}
            </h2>
            <p className="text-xs leading-5 text-gray-600">
              {confirmState.kind === 'clearAll'
                ? t('freeStudio.confirmClearDesc', '清空后将删除所有自由生图会话和结果图片，且不可恢复。')
                : confirmState.kind === 'session'
                  ? t(
                      'freeStudio.confirmDeleteSessionDesc',
                      '确认删除会话「{{title}}」及其中所有生成结果吗？',
                      { title: confirmState.title },
                    )
                  : t('freeStudio.confirmDeleteTurnDesc', '确认删除该轮提示词及生成结果吗？')}
            </p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setConfirmState(null)}
                className="rounded-md border border-gray-300 bg-white px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-50"
              >
                {t('freeStudio.cancel', '取消')}
              </button>
              <button
                type="button"
                onClick={() => void executeConfirm()}
                className="rounded-md bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-700"
              >
                {t('freeStudio.confirmDelete', '确认删除')}
              </button>
            </div>
          </div>
        </ModalShell>
      )}

      {/* Lightbox Modal */}
      {lightbox && lightbox.images[lightbox.index] && (
        <ModalShell>
          <div className="p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate text-xs font-semibold text-gray-800">
                {lightbox.images[lightbox.index].title}
              </span>
              <button
                type="button"
                onClick={() => setLightbox(null)}
                className="rounded px-2 py-0.5 text-xs text-gray-500 hover:bg-gray-100"
              >
                {t('freeStudio.close', '关闭')}
              </button>
            </div>
            <div className="flex max-h-[60vh] items-center justify-center overflow-hidden rounded-lg bg-gray-900">
              <img
                src={lightbox.images[lightbox.index].url}
                alt={lightbox.images[lightbox.index].title}
                className="max-h-[60vh] w-auto object-contain"
              />
            </div>
            <div className="flex items-center justify-between text-xs">
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={lightbox.index <= 0}
                  onClick={() =>
                    setLightbox(prev => (prev ? { ...prev, index: prev.index - 1 } : null))
                  }
                  className="rounded border border-gray-300 px-2.5 py-1 disabled:opacity-40"
                >
                  {t('freeStudio.prevImage', '上一张')}
                </button>
                <button
                  type="button"
                  disabled={lightbox.index >= lightbox.images.length - 1}
                  onClick={() =>
                    setLightbox(prev => (prev ? { ...prev, index: prev.index + 1 } : null))
                  }
                  className="rounded border border-gray-300 px-2.5 py-1 disabled:opacity-40"
                >
                  {t('freeStudio.nextImage', '下一张')}
                </button>
              </div>
              <span className="text-gray-500">
                {lightbox.index + 1} / {lightbox.images.length}
              </span>
            </div>
          </div>
        </ModalShell>
      )}
    </section>
  )
}
