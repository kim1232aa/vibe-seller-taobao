import { useMemo, useRef, useState } from 'react'
import {
  findMentionQuery,
  insertMentionToken,
  NODE_KIND_META,
  resolveNodeDisplayImage,
} from './canvasHelpers'
import {
  getReferenceStrengthTone,
  getReferenceUsageShortLabel,
  REFERENCE_STRENGTH_OPTIONS,
  REFERENCE_USAGE_OPTIONS,
  type ReferenceImageUsage,
  type ReferenceStrengths,
} from './referenceControl'
import { clampModelSizeSelection, getFreeStudioModelSizing } from './sizeCapabilities'
import type {
  CanvasEdge,
  CanvasEdgeUsage,
  CanvasNode,
  FreeStudioModelsResponse,
  FreeStudioSessionDetail,
  PromptTemplateItem,
} from './types'

export interface CanvasNodeInspectorProps {
  node: CanvasNode | null
  selectedEdge: CanvasEdge | null
  allNodes: CanvasNode[]
  edges: CanvasEdge[]
  session: FreeStudioSessionDetail | null
  modelsInfo: FreeStudioModelsResponse | null
  promptTemplates: PromptTemplateItem[]
  uploadingRef: boolean
  onUpdateNode: (nodeId: string, patch: Partial<CanvasNode>) => void
  onUploadNodeImage: (nodeId: string, file: File) => void
  onAddEdge: (sourceId: string, targetId: string, usage?: CanvasEdgeUsage) => void
  onUpdateEdge: (edgeId: string, patch: Partial<CanvasEdge>) => void
  onDeleteEdge: (edgeId: string) => void
  onTriggerGenerate: (nodeId: string) => void
  onOpenEdit: (nodeId: string) => void
  onOpenCompare: (nodeId: string) => void
  onRetryImage: (turnId: string, imageId: string) => void
  onRegenerateTurn: (turnId: string) => void
  onCancelTurn: (turnId: string) => void
  onGetPsdUrl: (node: CanvasNode) => string | null
  onPreviewImage: (url: string, title: string) => void
}

export function CanvasNodeInspector({
  node,
  selectedEdge,
  allNodes,
  edges,
  session,
  modelsInfo,
  promptTemplates,
  uploadingRef,
  onUpdateNode,
  onUploadNodeImage,
  onAddEdge,
  onUpdateEdge,
  onDeleteEdge,
  onTriggerGenerate,
  onOpenEdit,
  onOpenCompare,
  onRetryImage,
  onRegenerateTurn,
  onCancelTurn,
  onGetPsdUrl,
  onPreviewImage,
}: CanvasNodeInspectorProps) {
  const fileRef = useRef<HTMLInputElement | null>(null)
  const promptRef = useRef<HTMLTextAreaElement | null>(null)
  const [mentionState, setMentionState] = useState<{ start: number; cursor: number; query: string } | null>(
    null,
  )
  const [connectSourceId, setConnectSourceId] = useState('')
  const [showSliders, setShowSliders] = useState(false)

  const selectedModelId =
    (node?.model || modelsInfo?.default_generation_model || modelsInfo?.generation_models[0] || '')
  const modelCap = modelsInfo?.model_capabilities[selectedModelId]
  const sizing = useMemo(
    () => getFreeStudioModelSizing(selectedModelId, modelCap),
    [selectedModelId, modelCap],
  )

  if (selectedEdge && !node) {
    const src = allNodes.find(n => n.id === selectedEdge.source)
    const tgt = allNodes.find(n => n.id === selectedEdge.target)
    return (
      <aside className="flex w-80 shrink-0 flex-col border-l border-gray-200 bg-white p-3.5 text-xs space-y-3 overflow-y-auto">
        <div className="flex items-center justify-between">
          <h2 className="font-bold text-gray-900">连线关系属性</h2>
          <button
            type="button"
            onClick={() => onDeleteEdge(selectedEdge.id)}
            className="rounded border border-rose-200 bg-rose-50 px-2 py-0.5 text-[11px] text-rose-700 hover:bg-rose-100"
          >
            断开连线
          </button>
        </div>
        <div className="rounded-lg border border-gray-200 bg-gray-50 p-2.5 space-y-1">
          <div className="text-[11px] text-gray-500">流向</div>
          <div className="font-medium text-gray-900">
            @{src?.title ?? selectedEdge.source} → @{tgt?.title ?? selectedEdge.target}
          </div>
        </div>
        <label className="block space-y-1">
          <span className="font-medium text-gray-700">参考用途映射</span>
          <select
            value={selectedEdge.usage}
            onChange={e =>
              onUpdateEdge(selectedEdge.id, { usage: e.target.value as CanvasEdgeUsage })
            }
            className="w-full rounded-md border border-gray-300 bg-white px-2 py-1.5 text-xs"
          >
            <option value="auto">自动继承源节点类型</option>
            {REFERENCE_USAGE_OPTIONS.map(opt => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
      </aside>
    )
  }

  if (!node) {
    return (
      <aside className="flex w-80 shrink-0 flex-col items-center justify-center border-l border-gray-200 bg-white p-5 text-center text-xs text-gray-500">
        <p className="font-medium text-gray-700">节点属性检查器</p>
        <p className="mt-1 leading-5">
          点击画布中的任意节点或连线，可编辑节点设定、@ 资源提示词、模型尺寸与源图工具。
        </p>
      </aside>
    )
  }

  const meta = NODE_KIND_META[node.kind]
  const displayUrl = resolveNodeDisplayImage(node, session)
  const psdUrl = onGetPsdUrl(node)
  const incomingEdges = edges.filter(e => e.target === node.id)
  const otherNodes = allNodes.filter(n => n.id !== node.id)
  const connectableSources = otherNodes.filter(
    n => !incomingEdges.some(e => e.source === n.id),
  )
  const mentionMatches = mentionState
    ? otherNodes.filter(n =>
        n.title.toLowerCase().includes(mentionState.query.toLowerCase()),
      )
    : []

  const turn =
    node.turn_id && session ? session.turns.find(t => t.id === node.turn_id) ?? null : null
  const aspectOptions = sizing.getAspectOptions(node.output_size || sizing.defaultResolution || '2k')
  const modelBlocked = sizing.isVideo || sizing.unsupportedModelTier

  const handleApplyMention = (targetTitle: string) => {
    if (!mentionState) return
    const { nextText, nextCursor } = insertMentionToken(
      node.prompt,
      mentionState.start,
      mentionState.cursor,
      targetTitle,
    )
    onUpdateNode(node.id, { prompt: nextText })
    setMentionState(null)
    window.requestAnimationFrame(() => {
      if (promptRef.current) {
        promptRef.current.focus()
        promptRef.current.setSelectionRange(nextCursor, nextCursor)
      }
    })
  }

  return (
    <aside
      data-testid="canvas-node-inspector"
      className="flex w-80 shrink-0 flex-col border-l border-gray-200 bg-white text-xs overflow-y-auto"
    >
      <input
        ref={fileRef}
        type="file"
        accept="image/*,.psd"
        className="hidden"
        onChange={e => {
          const file = e.currentTarget.files?.[0]
          e.currentTarget.value = ''
          if (file) onUploadNodeImage(node.id, file)
        }}
      />

      <div className="border-b border-gray-200 px-3.5 py-2.5 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${meta.badgeClass}`}>
            {meta.label}
          </span>
          <span className="font-bold text-gray-900">节点检查器</span>
        </div>
        {psdUrl && (
          <a
            href={psdUrl}
            download
            className="rounded border border-gray-300 bg-white px-2 py-0.5 text-[11px] text-gray-700 hover:bg-gray-50"
          >
            导出 PSD
          </a>
        )}
      </div>

      <div className="p-3.5 space-y-3">
        {/* Title */}
        <label className="block space-y-1">
          <span className="font-medium text-gray-700">节点名称（@引用标识）</span>
          <input
            aria-label="节点名称"
            type="text"
            value={node.title}
            onChange={e => onUpdateNode(node.id, { title: e.target.value })}
            className="w-full rounded-md border border-gray-300 px-2.5 py-1.5 text-xs focus:border-indigo-500 focus:outline-none"
          />
        </label>

        {/* Image preview + upload / edit */}
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <span className="font-medium text-gray-700">节点图像</span>
            <div className="flex items-center gap-1">
              <button
                type="button"
                disabled={uploadingRef}
                onClick={() => fileRef.current?.click()}
                className="rounded border border-gray-300 bg-white px-2 py-0.5 text-[11px] text-gray-700 hover:bg-gray-50 disabled:opacity-50"
              >
                {uploadingRef ? '上传中…' : displayUrl ? '替换图片/PSD' : '+ 上传图片/PSD'}
              </button>
              {displayUrl && (
                <button
                  type="button"
                  onClick={() => onOpenEdit(node.id)}
                  className="rounded border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
                >
                  编辑源图
                </button>
              )}
            </div>
          </div>
          {displayUrl && (
            <div className="relative overflow-hidden rounded-lg border border-gray-200 bg-gray-100">
              <button
                type="button"
                onClick={() => onPreviewImage(displayUrl, node.title)}
                className="block w-full"
              >
                <img src={displayUrl} alt={node.title} className="max-h-40 w-full object-contain" />
              </button>
              {(node.source_image_url || incomingEdges.length > 0) && (
                <button
                  type="button"
                  onClick={() => onOpenCompare(node.id)}
                  className="absolute bottom-1.5 right-1.5 rounded bg-black/70 px-2 py-0.5 text-[10px] text-white hover:bg-black"
                >
                  前后对比
                </button>
              )}
            </div>
          )}
        </div>

        {/* Input-node description & usage */}
        {node.kind !== 'image' && (
          <>
            <label className="block space-y-1">
              <span className="font-medium text-gray-700">参考用途标签</span>
              <select
                aria-label="节点参考用途"
                value={node.usage}
                onChange={e =>
                  onUpdateNode(node.id, { usage: e.target.value as ReferenceImageUsage })
                }
                className="w-full rounded-md border border-gray-300 bg-white px-2 py-1.5 text-xs"
              >
                {REFERENCE_USAGE_OPTIONS.map(opt => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-gray-700">
                {node.kind === 'character'
                  ? '角色外观与特征描述'
                  : node.kind === 'scene'
                    ? '场景环境与光影描述'
                    : node.kind === 'prop'
                      ? '道具/商品材质与卖点描述'
                      : '参考图补充说明'}
              </span>
              <textarea
                rows={4}
                value={node.description}
                onChange={e => onUpdateNode(node.id, { description: e.target.value })}
                placeholder="连入生成节点或被 @提及时自动并入提示词上下文…"
                className="w-full resize-y rounded-md border border-gray-300 px-2.5 py-1.5 text-xs focus:border-indigo-500 focus:outline-none"
              />
            </label>
          </>
        )}

        {/* Image generation node editor */}
        {node.kind === 'image' && (
          <>
            {/* Connected upstream inputs */}
            <div className="space-y-1.5 rounded-lg border border-gray-200 bg-gray-50 p-2.5">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-gray-800">
                  上游连线输入 ({incomingEdges.length})
                </span>
              </div>
              {incomingEdges.length > 0 && (
                <div className="space-y-1">
                  {incomingEdges.map(edge => {
                    const src = allNodes.find(n => n.id === edge.source)
                    return (
                      <div
                        key={edge.id}
                        className="flex items-center justify-between gap-1 rounded border border-gray-200 bg-white px-2 py-1"
                      >
                        <span className="truncate font-medium text-gray-800">
                          @{src?.title ?? edge.source}
                        </span>
                        <div className="flex items-center gap-1">
                          <select
                            aria-label={`连线 ${src?.title ?? edge.source} 用途`}
                            value={edge.usage}
                            onChange={e =>
                              onUpdateEdge(edge.id, {
                                usage: e.target.value as CanvasEdgeUsage,
                              })
                            }
                            className="rounded border border-gray-200 px-1 py-0.5 text-[10px]"
                          >
                            <option value="auto">
                              自动({getReferenceUsageShortLabel(src?.usage)})
                            </option>
                            {REFERENCE_USAGE_OPTIONS.map(opt => (
                              <option key={opt.value} value={opt.value}>
                                {opt.shortLabel}
                              </option>
                            ))}
                          </select>
                          <button
                            type="button"
                            onClick={() => onDeleteEdge(edge.id)}
                            className="text-rose-500 hover:text-rose-700"
                          >
                            ×
                          </button>
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
              {connectableSources.length > 0 && (
                <div className="flex items-center gap-1 pt-0.5">
                  <select
                    aria-label="选择要连接的上游节点"
                    value={connectSourceId}
                    onChange={e => setConnectSourceId(e.target.value)}
                    className="min-w-0 flex-1 rounded border border-gray-300 bg-white px-1.5 py-1 text-[11px]"
                  >
                    <option value="">选择上游节点…</option>
                    {connectableSources.map(src => (
                      <option key={src.id} value={src.id}>
                        [{NODE_KIND_META[src.kind].label}] @{src.title}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={!connectSourceId}
                    onClick={() => {
                      if (!connectSourceId) return
                      onAddEdge(connectSourceId, node.id, 'auto')
                      setConnectSourceId('')
                    }}
                    className="rounded bg-indigo-600 px-2 py-1 text-[11px] text-white disabled:opacity-40"
                  >
                    + 连接
                  </button>
                </div>
              )}
            </div>

            {/* Prompt editor with @ mentions */}
            <div className="relative space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="font-medium text-gray-700">提示词（输入 @ 引用节点）</span>
                {promptTemplates.length > 0 && (
                  <select
                    aria-label="插入提示词模板"
                    value=""
                    onChange={e => {
                      const tpl = promptTemplates.find(t => t.id === e.target.value)
                      if (tpl) {
                        onUpdateNode(node.id, {
                          prompt: node.prompt ? `${node.prompt}\n${tpl.prompt}` : tpl.prompt,
                        })
                      }
                    }}
                    className="max-w-[120px] rounded border border-gray-300 bg-white px-1 py-0.5 text-[10px]"
                  >
                    <option value="">+ 模板片段</option>
                    {promptTemplates.map(tpl => (
                      <option key={tpl.id} value={tpl.id}>
                        {tpl.category} · {tpl.title}
                      </option>
                    ))}
                  </select>
                )}
              </div>
              <textarea
                ref={promptRef}
                aria-label="节点提示词"
                rows={4}
                value={node.prompt}
                onChange={e => {
                  const val = e.target.value
                  const cursor = e.target.selectionStart ?? val.length
                  onUpdateNode(node.id, { prompt: val })
                  const found = findMentionQuery(val, cursor)
                  setMentionState(found ? { ...found, cursor } : null)
                }}
                placeholder="描述画面构图、光线与动作；输入 @ 可联想并关联画布内角色/场景/道具节点…"
                className="w-full resize-y rounded-md border border-gray-300 px-2.5 py-1.5 text-xs focus:border-indigo-500 focus:outline-none"
              />

              {/* @ mention autocomplete */}
              {mentionState && mentionMatches.length > 0 && (
                <div
                  data-testid="mention-autocomplete"
                  className="max-h-36 overflow-y-auto rounded-lg border border-indigo-200 bg-white shadow-lg"
                >
                  {mentionMatches.map(cand => (
                    <button
                      key={cand.id}
                      type="button"
                      onClick={() => handleApplyMention(cand.title)}
                      className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left text-xs hover:bg-indigo-50"
                    >
                      <span className={`rounded px-1 text-[10px] ${NODE_KIND_META[cand.kind].badgeClass}`}>
                        {NODE_KIND_META[cand.kind].label}
                      </span>
                      <span className="font-medium text-gray-900">@{cand.title}</span>
                    </button>
                  ))}
                </div>
              )}

              {otherNodes.length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {otherNodes.slice(0, 6).map(src => (
                    <button
                      key={src.id}
                      type="button"
                      onClick={() =>
                        onUpdateNode(node.id, {
                          prompt: `${node.prompt ? `${node.prompt.trimEnd()} ` : ''}@${src.title} `,
                        })
                      }
                      className="rounded border border-gray-200 bg-gray-50 px-1.5 py-0.5 text-[10px] text-gray-700 hover:border-indigo-300 hover:bg-indigo-50"
                    >
                      + @{src.title}
                    </button>
                  ))}
                </div>
              )}
            </div>

            {/* Model / Resolution / Aspect / Count */}
            <div className="space-y-2 rounded-lg border border-gray-200 bg-gray-50 p-2.5">
              <label className="block space-y-1">
                <span className="font-medium text-gray-700">生图模型</span>
                <select
                  aria-label="节点生图模型"
                  value={selectedModelId}
                  onChange={e => {
                    const nextModel = e.target.value
                    const clamped = clampModelSizeSelection(
                      nextModel,
                      node.output_size,
                      node.aspect_ratio,
                      modelsInfo?.model_capabilities[nextModel],
                    )
                    onUpdateNode(node.id, {
                      model: nextModel,
                      output_size: clamped.outputSize || node.output_size,
                      aspect_ratio: clamped.aspectRatio,
                    })
                  }}
                  className="w-full rounded border border-gray-300 bg-white px-2 py-1 text-xs"
                >
                  {(modelsInfo?.generation_models ?? []).map(mid => {
                    const cap = modelsInfo?.model_capabilities[mid]
                    const label = modelsInfo?.model_labels[mid] || mid
                    return (
                      <option key={mid} value={mid} disabled={Boolean(cap?.is_video)}>
                        {cap?.is_video ? `${label} [视频不可用]` : label}
                      </option>
                    )
                  })}
                </select>
              </label>

              <div className="flex flex-wrap items-center gap-1">
                {sizing.resolutions.map(opt => (
                  <button
                    key={opt.value}
                    type="button"
                    disabled={!opt.enabled}
                    title={opt.reason}
                    onClick={() => {
                      const clamped = clampModelSizeSelection(
                        selectedModelId,
                        opt.value,
                        node.aspect_ratio,
                        modelCap,
                      )
                      onUpdateNode(node.id, {
                        output_size: clamped.outputSize || opt.value,
                        aspect_ratio: clamped.aspectRatio,
                      })
                    }}
                    className={`rounded px-2 py-1 text-[11px] font-medium ${
                      node.output_size === opt.value
                        ? 'bg-indigo-600 text-white'
                        : opt.enabled
                          ? 'border border-gray-300 bg-white text-gray-700'
                          : 'border border-gray-200 bg-gray-100 text-gray-400 line-through'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              <div className="grid grid-cols-2 gap-2">
                <label className="space-y-1">
                  <span className="text-[11px] text-gray-600">比例</span>
                  <select
                    aria-label="节点画面比例"
                    value={node.aspect_ratio}
                    disabled={modelBlocked}
                    onChange={e => onUpdateNode(node.id, { aspect_ratio: e.target.value })}
                    className="w-full rounded border border-gray-300 bg-white px-2 py-1 text-xs"
                  >
                    {aspectOptions.map(opt => (
                      <option key={opt.value || 'auto'} value={opt.value} disabled={!opt.enabled}>
                        {opt.label}
                        {opt.dimensions ? ` (${opt.dimensions})` : ''}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-gray-600">张数 (1–20)</span>
                  <input
                    aria-label="节点生成张数"
                    type="number"
                    min={1}
                    max={20}
                    value={node.count}
                    onChange={e =>
                      onUpdateNode(node.id, {
                        count: Math.min(20, Math.max(1, Number(e.target.value) || 1)),
                      })
                    }
                    className="w-full rounded border border-gray-300 bg-white px-2 py-1 text-xs"
                  />
                </label>
              </div>
            </div>

            {/* 6-axis reference sliders */}
            <div className="rounded-lg border border-gray-200 p-2 space-y-2">
              <button
                type="button"
                onClick={() => setShowSliders(v => !v)}
                className="flex w-full items-center justify-between text-[11px] font-semibold text-gray-700"
              >
                <span>参考图控制强度 (6 维)</span>
                <span className="text-indigo-600">{showSliders ? '收起' : '展开'}</span>
              </button>
              {showSliders && (
                <div className="space-y-1.5">
                  {REFERENCE_STRENGTH_OPTIONS.map(opt => {
                    const val = node.reference_strengths[opt.key]
                    return (
                      <label key={opt.key} className="block text-[11px]">
                        <div className="flex justify-between">
                          <span>{opt.label}</span>
                          <span className="font-mono font-semibold">{val}</span>
                        </div>
                        <input
                          type="range"
                          min={0}
                          max={100}
                          value={val}
                          onChange={e =>
                            onUpdateNode(node.id, {
                              reference_strengths: {
                                ...node.reference_strengths,
                                [opt.key]: Number(e.target.value),
                              } as ReferenceStrengths,
                            })
                          }
                          className="h-1 w-full accent-indigo-600"
                        />
                        <div className="text-[10px] text-gray-400">
                          {getReferenceStrengthTone(val)}
                        </div>
                      </label>
                    )
                  })}
                </div>
              )}
            </div>

            {/* Trigger confirm generate */}
            <button
              type="button"
              disabled={modelBlocked}
              onClick={() => onTriggerGenerate(node.id)}
              className="w-full rounded-lg bg-indigo-600 py-2 text-xs font-semibold text-white hover:bg-indigo-700 disabled:bg-gray-300"
            >
              预览参数并确认出图
            </button>

            {/* Linked Turn results & retries */}
            {turn && !turn.results_deleted && (
              <div className="space-y-2 rounded-lg border border-gray-200 bg-gray-50 p-2.5">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-gray-800">本节点出图记录</span>
                  <div className="flex gap-1">
                    {(turn.status === 'queued' || turn.status === 'generating') && (
                      <button
                        type="button"
                        onClick={() => onCancelTurn(turn.id)}
                        className="rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-800"
                      >
                        停止
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => onRegenerateTurn(turn.id)}
                      className="rounded border border-gray-300 bg-white px-1.5 py-0.5 text-[10px] text-gray-700 hover:bg-gray-100"
                    >
                      整轮重绘
                    </button>
                  </div>
                </div>
                <div className="grid grid-cols-3 gap-1.5">
                  {turn.images.map(im => (
                    <div
                      key={im.id}
                      className={`overflow-hidden rounded border bg-white p-1 ${
                        node.image_id === im.id ? 'border-indigo-500' : 'border-gray-200'
                      }`}
                    >
                      {im.status === 'success' && im.image_url ? (
                        <button
                          type="button"
                          onClick={() => onUpdateNode(node.id, { image_id: im.id })}
                          className="block aspect-square w-full overflow-hidden rounded bg-gray-100"
                        >
                          <img src={im.image_url} alt={`#${im.index + 1}`} className="h-full w-full object-cover" />
                        </button>
                      ) : (
                        <div className="flex aspect-square flex-col items-center justify-center gap-1 bg-rose-50/70 p-1 text-center text-[10px] text-rose-700">
                          <span>{im.status === 'loading' ? '生成中' : '失败'}</span>
                          {im.status !== 'loading' && (
                            <button
                              type="button"
                              onClick={() => onRetryImage(turn.id, im.id)}
                              className="rounded bg-gray-900 px-1.5 py-0.5 text-[10px] text-white"
                            >
                              重试
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  )
}
