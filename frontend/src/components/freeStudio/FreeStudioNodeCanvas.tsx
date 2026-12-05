import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type WheelEvent as ReactWheelEvent,
} from 'react'
import { CanvasAssistantPanel } from './CanvasAssistantPanel'
import { CanvasCapabilitiesModal } from './CanvasCapabilitiesModal'
import {
  buildGraphFromSessionOrDraft,
  centerOnNodeViewport,
  clampViewport,
  computeEdgeGeometry,
  createCanvasId,
  createNodeTemplate,
  fitNodesToViewport,
  resolveNodeDisplayImage,
} from './canvasHelpers'
import { CanvasHistoryDrawer } from './CanvasHistoryDrawer'
import { CanvasMinimap } from './CanvasMinimap'
import { CanvasNodeCard } from './CanvasNodeCard'
import { CanvasNodeInspector } from './CanvasNodeInspector'
import { ConfirmGenerateModal } from './ConfirmGenerateModal'
import { formatFreeStudioError, freeStudioApi } from './freeStudioApi'
import { ImageEditModal } from './ImageEditModal'
import type {
  AssistantDraft,
  CanvasEdge,
  CanvasEdgeUsage,
  CanvasNode,
  CanvasNodeKind,
  CanvasNodePreview,
  CanvasProject,
  CanvasSummary,
  CanvasViewport,
  FreeStudioCapabilities,
  FreeStudioDraft,
  FreeStudioModelsResponse,
  FreeStudioSessionDetail,
  HistoryImageItem,
  ReferenceAsset,
} from './types'

export interface FreeStudioNodeCanvasProps {
  initialDraft?: FreeStudioDraft
  session: FreeStudioSessionDetail | null
  modelsInfo: FreeStudioModelsResponse | null
  imageCount: number
  onSessionUpdated: (session: FreeStudioSessionDetail) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
  onPreviewImage: (url: string, title: string) => void
}

export function FreeStudioNodeCanvas({
  initialDraft,
  session,
  modelsInfo,
  imageCount,
  onSessionUpdated,
  onNotice,
  onPreviewImage,
}: FreeStudioNodeCanvasProps) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const initializedRef = useRef(false)
  const [canvases, setCanvases] = useState<CanvasSummary[]>([])
  const [activeCanvas, setActiveCanvas] = useState<CanvasProject | null>(null)
  const [nodes, setNodes] = useState<CanvasNode[]>([])
  const [edges, setEdges] = useState<CanvasEdge[]>([])
  const [viewport, setViewport] = useState<CanvasViewport>({ x: 40, y: 40, zoom: 1 })
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null)

  const [panning, setPanning] = useState(false)
  const panStartRef = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null)
  const [draggingNodeId, setDraggingNodeId] = useState<string | null>(null)
  const dragStartRef = useRef<{ x: number; y: number; nx: number; ny: number } | null>(null)
  const [linkingFromId, setLinkingFromId] = useState<string | null>(null)

  const [historyOpen, setHistoryOpen] = useState(false)
  const [assistantOpen, setAssistantOpen] = useState(false)
  const [capabilitiesOpen, setCapabilitiesOpen] = useState(false)
  const [capabilities, setCapabilities] = useState<FreeStudioCapabilities | null>(null)
  const [historyImages, setHistoryImages] = useState<HistoryImageItem[]>([])
  const [references, setReferences] = useState<ReferenceAsset[]>([])
  const [submittingNodeId, setSubmittingNodeId] = useState<string | null>(null)
  const [confirmPreview, setConfirmPreview] = useState<{
    preview: CanvasNodePreview
    node: CanvasNode
  } | null>(null)
  const [editModalNode, setEditModalNode] = useState<{
    node: CanvasNode
    initialTab?: 'crop' | 'rotate' | 'resize' | 'split' | 'white' | 'adjust' | 'mask' | 'compare'
  } | null>(null)
  const [saving, setSaving] = useState(false)
  const [uploadingRef, setUploadingRef] = useState(false)

  const defaultModel =
    modelsInfo?.default_generation_model || modelsInfo?.generation_models[0] || ''

  const loadCanvasesList = useCallback(async () => {
    try {
      const [list, caps] = await Promise.all([
        freeStudioApi.listCanvases(),
        freeStudioApi.getCapabilities(),
      ])
      setCanvases(list)
      setCapabilities(caps)
      return list
    } catch (err) {
      onNotice({ type: 'error', text: formatFreeStudioError(err) })
      return []
    }
  }, [onNotice])

  const openCanvasById = useCallback(
    async (canvasId: string) => {
      try {
        const proj = await freeStudioApi.getCanvas(canvasId)
        setActiveCanvas(proj)
        setNodes(proj.nodes)
        setEdges(proj.edges)
        setViewport(clampViewport(proj.viewport))
        setSelectedNodeId(proj.nodes[0]?.id ?? null)
      } catch (err) {
        onNotice({ type: 'error', text: formatFreeStudioError(err) })
      }
    },
    [onNotice],
  )

  useEffect(() => {
    if (initializedRef.current) return
    initializedRef.current = true
    void loadCanvasesList().then(async list => {
      if (initialDraft || list.length === 0) {
        const { nodes: initNodes, edges: initEdges } = buildGraphFromSessionOrDraft({
          session,
          draft: initialDraft,
          defaultModel,
        })
        const created = await freeStudioApi.createCanvas({
          title: initialDraft
            ? `重画画布 · ${initialDraft.reference.name}`
            : session?.title
              ? `${session.title} 画布`
              : '自由生图画布',
          session_id: initialDraft?.sessionId ?? session?.id ?? null,
          viewport: { x: 40, y: 40, zoom: 1 },
          nodes: initNodes,
          edges: initEdges,
        })
        setActiveCanvas(created)
        setNodes(created.nodes)
        setEdges(created.edges)
        setViewport(clampViewport(created.viewport))
        setSelectedNodeId(created.nodes.find(n => n.kind === 'image')?.id ?? created.nodes[0]?.id ?? null)
        void loadCanvasesList()
      } else {
        await openCanvasById(list[0].id)
      }
    })
  }, [loadCanvasesList, openCanvasById, session, initialDraft, defaultModel])

  const handleSaveWorkspace = useCallback(async () => {
    if (!activeCanvas) return
    setSaving(true)
    try {
      const updated = await freeStudioApi.saveCanvas(activeCanvas.id, {
        title: activeCanvas.title,
        session_id: activeCanvas.session_id,
        viewport,
        nodes,
        edges,
      })
      setActiveCanvas(updated)
      onNotice({ type: 'success', text: '画布工作区已保存' })
      void loadCanvasesList()
    } catch (err) {
      onNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      setSaving(false)
    }
  }, [activeCanvas, viewport, nodes, edges, onNotice, loadCanvasesList])

  const handleWheel = (e: ReactWheelEvent) => {
    e.preventDefault()
    const rect = containerRef.current?.getBoundingClientRect()
    if (!rect) return
    const mx = e.clientX - rect.left
    const my = e.clientY - rect.top
    const nextZoom = Math.max(0.25, Math.min(2.0, viewport.zoom * (e.deltaY < 0 ? 1.12 : 0.89)))
    setViewport(
      clampViewport({
        x: mx - (mx - viewport.x) * (nextZoom / viewport.zoom),
        y: my - (my - viewport.y) * (nextZoom / viewport.zoom),
        zoom: nextZoom,
      }),
    )
  }

  const handleMouseDownCanvas = (e: ReactMouseEvent) => {
    if (e.target !== containerRef.current && !(e.target as HTMLElement).classList.contains('canvas-grid-bg')) {
      return
    }
    setSelectedNodeId(null)
    setSelectedEdgeId(null)
    setLinkingFromId(null)
    setPanning(true)
    panStartRef.current = { x: e.clientX, y: e.clientY, vx: viewport.x, vy: viewport.y }
  }

  const handleMouseMove = (e: ReactMouseEvent) => {
    if (panning && panStartRef.current) {
      setViewport(prev =>
        clampViewport({
          ...prev,
          x: panStartRef.current!.vx + (e.clientX - panStartRef.current!.x),
          y: panStartRef.current!.vy + (e.clientY - panStartRef.current!.y),
        }),
      )
    } else if (draggingNodeId && dragStartRef.current) {
      const nextX = Math.round(
        dragStartRef.current.nx + (e.clientX - dragStartRef.current.x) / viewport.zoom,
      )
      const nextY = Math.round(
        dragStartRef.current.ny + (e.clientY - dragStartRef.current.y) / viewport.zoom,
      )
      setNodes(prev => prev.map(n => (n.id === draggingNodeId ? { ...n, x: nextX, y: nextY } : n)))
    }
  }

  const handleMouseUp = () => {
    setPanning(false)
    panStartRef.current = null
    setDraggingNodeId(null)
    dragStartRef.current = null
  }

  const handleStartDragNode = (e: ReactMouseEvent, nodeId: string) => {
    const target = nodes.find(n => n.id === nodeId)
    if (!target) return
    setDraggingNodeId(nodeId)
    dragStartRef.current = { x: e.clientX, y: e.clientY, nx: target.x, ny: target.y }
  }

  const handleAddNode = (kind: CanvasNodeKind) => {
    const rect = containerRef.current?.getBoundingClientRect()
    const cx = rect ? (rect.width / 2 - viewport.x) / viewport.zoom - 145 : 120
    const cy = rect ? (rect.height / 2 - viewport.y) / viewport.zoom - 100 : 120
    const created = createNodeTemplate(kind, {
      x: Math.round(cx),
      y: Math.round(cy),
      model: defaultModel,
    })
    setNodes(prev => [...prev, created])
    setSelectedNodeId(created.id)
  }

  const handleDeleteNode = (nodeId: string) => {
    setNodes(prev => prev.filter(n => n.id !== nodeId))
    setEdges(prev => prev.filter(e => e.source !== nodeId && e.target !== nodeId))
    if (selectedNodeId === nodeId) setSelectedNodeId(null)
  }

  const handleAddEdge = (sourceId: string, targetId: string, usage: CanvasEdgeUsage = 'auto') => {
    if (sourceId === targetId || edges.some(e => e.source === sourceId && e.target === targetId)) return
    setEdges(prev => [...prev, { id: createCanvasId('ed'), source: sourceId, target: targetId, usage, label: '' }])
  }

  const handleBranchDownstream = (sourceNodeId: string) => {
    const src = nodes.find(n => n.id === sourceNodeId)
    if (!src) return
    const downstream = createNodeTemplate('image', {
      title: `${src.title}_下游`,
      x: src.x + (src.width || 290) + 90,
      y: src.y,
      model: src.model || defaultModel,
      prompt: `延续 @${src.title} 的主体细节，`,
    })
    setNodes(prev => [...prev, downstream])
    handleAddEdge(sourceNodeId, downstream.id, 'auto')
    setSelectedNodeId(downstream.id)
  }

  const handleTriggerGenerate = async (nodeId: string) => {
    if (!activeCanvas) return
    const targetNode = nodes.find(n => n.id === nodeId)
    if (!targetNode || targetNode.kind !== 'image') return
    try {
      const prev = await freeStudioApi.previewCanvasNode(activeCanvas.id, nodeId, {
        nodes,
        edges,
        viewport,
      })
      setConfirmPreview({ preview: prev, node: targetNode })
    } catch (err) {
      onNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const handleExecuteGenerate = async () => {
    if (!activeCanvas || !confirmPreview) return
    const { node } = confirmPreview
    setSubmittingNodeId(node.id)
    try {
      const res = await freeStudioApi.generateCanvasNode(activeCanvas.id, node.id, {
        nodes,
        edges,
        viewport,
        confirmed: true,
        wait: false,
      })
      setActiveCanvas(res.canvas)
      setNodes(res.canvas.nodes)
      setEdges(res.canvas.edges)
      onSessionUpdated(res.session)
      onNotice({ type: 'success', text: `节点「${node.title}」已下发生成任务` })
      setConfirmPreview(null)
    } catch (err) {
      onNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      setSubmittingNodeId(null)
    }
  }

  const handleUploadNodeImage = async (nodeId: string, file: File) => {
    setUploadingRef(true)
    try {
      const uploaded = await freeStudioApi.uploadReferences([file], 'general')
      const asset = uploaded[0]
      if (asset) {
        setNodes(prev =>
          prev.map(n =>
            n.id === nodeId
              ? { ...n, ref_id: asset.ref_id, width_px: asset.width, height_px: asset.height, image_url: asset.url }
              : n,
          ),
        )
        onNotice({ type: 'success', text: `已为节点上传 ${asset.name}` })
      }
    } catch (err) {
      onNotice({ type: 'error', text: formatFreeStudioError(err) })
    } finally {
      setUploadingRef(false)
    }
  }

  const handleImportProjectZip = async (file: File) => {
    try {
      const imported = await freeStudioApi.importCanvas(file)
      setActiveCanvas(imported)
      setNodes(imported.nodes)
      setEdges(imported.edges)
      setViewport(clampViewport(imported.viewport))
      setSelectedNodeId(imported.nodes[0]?.id ?? null)
      if (imported.session) onSessionUpdated(imported.session)
      onNotice({ type: 'success', text: `成功导入项目「${imported.title}」` })
      void loadCanvasesList()
    } catch (err) {
      onNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const handleOpenHistoryDrawer = async () => {
    setHistoryOpen(true)
    try {
      const [hist, refs] = await Promise.all([
        freeStudioApi.listHistoryImages(activeCanvas?.session_id ?? null, 100),
        freeStudioApi.listReferences(),
      ])
      setHistoryImages(hist)
      setReferences(refs)
    } catch (err) {
      onNotice({ type: 'error', text: formatFreeStudioError(err) })
    }
  }

  const selectedNode = nodes.find(n => n.id === selectedNodeId) ?? null
  const selectedEdge = edges.find(e => e.id === selectedEdgeId) ?? null
  const getCompareBeforeUrl = (targetNode: CanvasNode): string | null => {
    if (targetNode.source_image_url) return targetNode.source_image_url
    const inEdge = edges.find(e => e.target === targetNode.id)
    const srcNode = inEdge ? nodes.find(n => n.id === inEdge.source) : null
    return srcNode ? resolveNodeDisplayImage(srcNode, session) : null
  }

  return (
    <section
      data-testid="free-studio-node-canvas"
      className="relative flex h-full min-h-[600px] flex-col overflow-hidden rounded-xl border border-gray-200 bg-gray-50 shadow-xs"
    >
      <header className="z-10 flex flex-wrap items-center justify-between gap-2 border-b border-gray-200 bg-white px-3.5 py-2 text-xs shadow-xs">
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="选择画布项目"
            value={activeCanvas?.id ?? ''}
            onChange={e => void openCanvasById(e.target.value)}
            className="rounded-lg border border-gray-300 bg-white px-2.5 py-1 text-xs font-semibold text-gray-800"
          >
            {canvases.map(c => (
              <option key={c.id} value={c.id}>
                {c.title} ({c.node_count} 节点)
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={async () => {
              const created = await freeStudioApi.createCanvas({
                title: '新建自由节点画布',
                session_id: session?.id ?? null,
                viewport: { x: 40, y: 40, zoom: 1 },
              })
              setActiveCanvas(created)
              setNodes(created.nodes)
              setEdges(created.edges)
              setViewport(clampViewport(created.viewport))
              setSelectedNodeId(null)
              void loadCanvasesList()
            }}
            className="rounded-md border border-gray-300 bg-white px-2 py-1 text-gray-700 hover:bg-gray-50"
          >
            + 新建项目
          </button>
          <span className="rounded bg-gray-100 px-2 py-0.5 text-[11px] text-gray-600">
            共 {imageCount} 张成图
          </span>

          <div className="inline-flex items-center gap-1 border-l border-gray-200 pl-2">
            <button type="button" onClick={() => handleAddNode('reference')} className="rounded bg-sky-50 px-2 py-1 font-medium text-sky-700 hover:bg-sky-100">+ 参考图</button>
            <button type="button" onClick={() => handleAddNode('character')} className="rounded bg-pink-50 px-2 py-1 font-medium text-pink-700 hover:bg-pink-100">+ 角色</button>
            <button type="button" onClick={() => handleAddNode('scene')} className="rounded bg-emerald-50 px-2 py-1 font-medium text-emerald-700 hover:bg-emerald-100">+ 场景</button>
            <button type="button" onClick={() => handleAddNode('prop')} className="rounded bg-amber-50 px-2 py-1 font-medium text-amber-700 hover:bg-amber-100">+ 道具</button>
            <button type="button" onClick={() => handleAddNode('image')} className="rounded bg-indigo-600 px-2.5 py-1 font-semibold text-white hover:bg-indigo-700">+ 生图节点</button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <div className="inline-flex items-center rounded-lg border border-gray-200 bg-gray-50 px-2 py-1 font-mono text-[11px] text-gray-600">
            <span>{Math.round(viewport.zoom * 100)}%</span>
            <button type="button" onClick={() => setViewport(p => clampViewport({ ...p, zoom: p.zoom + 0.15 }))} className="ml-1.5 px-1 font-bold hover:text-black">+</button>
            <button type="button" onClick={() => setViewport(p => clampViewport({ ...p, zoom: p.zoom - 0.15 }))} className="px-1 font-bold hover:text-black">-</button>
            <button
              type="button"
              onClick={() => {
                const rect = containerRef.current?.getBoundingClientRect()
                if (rect) setViewport(fitNodesToViewport(nodes, rect.width - 320, rect.height))
              }}
              className="ml-1 rounded border border-gray-300 bg-white px-1.5 font-sans text-[10px] hover:bg-gray-100"
            >
              适屏
            </button>
          </div>
          <button type="button" onClick={handleOpenHistoryDrawer} className="rounded-md border border-gray-300 bg-white px-2 py-1 text-gray-700 hover:bg-gray-50">历史与参考库</button>
          <button type="button" onClick={() => setAssistantOpen(v => !v)} className={`rounded-md px-2 py-1 font-medium ${assistantOpen ? 'bg-indigo-600 text-white' : 'border border-indigo-200 bg-indigo-50 text-indigo-700'}`}>AI 助手</button>
          <button type="button" onClick={() => setCapabilitiesOpen(true)} className="rounded-md border border-gray-300 bg-white px-2 py-1 text-gray-700 hover:bg-gray-50">能力说明</button>
          {activeCanvas && (
            <a href={freeStudioApi.exportCanvasZipUrl(activeCanvas.id)} download className="rounded-md border border-gray-300 bg-white px-2 py-1 text-gray-700 hover:bg-gray-50">导出 ZIP</a>
          )}
          <label className="cursor-pointer rounded-md border border-gray-300 bg-white px-2 py-1 text-gray-700 hover:bg-gray-50">
            导入项目
            <input
              type="file"
              accept=".zip,.json"
              className="hidden"
              onChange={e => {
                const file = e.currentTarget.files?.[0]
                e.currentTarget.value = ''
                if (file) void handleImportProjectZip(file)
              }}
            />
          </label>
          <button type="button" disabled={saving} onClick={() => void handleSaveWorkspace()} className="rounded-md bg-gray-900 px-3 py-1 font-semibold text-white hover:bg-gray-800 disabled:opacity-50">
            {saving ? '保存中…' : '保存画布'}
          </button>
        </div>
      </header>

      <div className="relative flex min-h-0 flex-1">
        <div
          ref={containerRef}
          tabIndex={0}
          onWheel={handleWheel}
          onMouseDown={handleMouseDownCanvas}
          onMouseMove={handleMouseMove}
          onMouseUp={handleMouseUp}
          className="canvas-grid-bg relative flex-1 cursor-grab active:cursor-grabbing overflow-hidden bg-[#fafafa] focus:outline-none"
          style={{
            backgroundImage: 'radial-gradient(circle, #cbd5e1 1.2px, transparent 1.2px)',
            backgroundSize: `${32 * viewport.zoom}px ${32 * viewport.zoom}px`,
            backgroundPosition: `${viewport.x}px ${viewport.y}px`,
          }}
        >
          <div
            style={{ transform: `translate(${viewport.x}px, ${viewport.y}px) scale(${viewport.zoom})`, transformOrigin: '0 0' }}
            className="pointer-events-none absolute inset-0"
          >
            <svg className="pointer-events-auto absolute inset-0 h-[8000px] w-[8000px] overflow-visible">
              <defs>
                <marker id="canvas-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#6366f1" />
                </marker>
              </defs>
              {edges.map(edge => {
                const src = nodes.find(n => n.id === edge.source)
                const tgt = nodes.find(n => n.id === edge.target)
                if (!src || !tgt) return null
                const geo = computeEdgeGeometry(src, tgt)
                const selected = selectedEdgeId === edge.id
                return (
                  <g key={edge.id}>
                    <path
                      d={geo.path}
                      stroke={selected ? '#4f46e5' : '#818cf8'}
                      strokeWidth={selected ? 3.5 : 2.2}
                      strokeDasharray={edge.usage === 'style' ? '6 4' : undefined}
                      fill="none"
                      markerEnd="url(#canvas-arrow)"
                      onClick={e => {
                        e.stopPropagation()
                        setSelectedEdgeId(edge.id)
                        setSelectedNodeId(null)
                      }}
                      className="cursor-pointer hover:stroke-indigo-600"
                    />
                  </g>
                )
              })}
            </svg>

            <div className="pointer-events-auto absolute inset-0">
              {nodes.map(node => (
                <CanvasNodeCard
                  key={node.id}
                  node={node}
                  selected={selectedNodeId === node.id}
                  session={session}
                  linkingFromId={linkingFromId}
                  upstreamCount={edges.filter(e => e.target === node.id).length}
                  onSelect={id => {
                    setSelectedNodeId(id)
                    setSelectedEdgeId(null)
                  }}
                  onStartDrag={handleStartDragNode}
                  onStartLink={sid => {
                    setLinkingFromId(sid)
                    onNotice({ type: 'info', text: '请点击下游生图节点的左侧输入端口以完成连线' })
                  }}
                  onCompleteLink={tid => {
                    if (linkingFromId) {
                      handleAddEdge(linkingFromId, tid, 'auto')
                      setLinkingFromId(null)
                    }
                  }}
                  onTriggerGenerate={handleTriggerGenerate}
                  onOpenEdit={id => {
                    const n = nodes.find(item => item.id === id)
                    if (n) setEditModalNode({ node: n, initialTab: 'crop' })
                  }}
                  onOpenCompare={id => {
                    const n = nodes.find(item => item.id === id)
                    if (n) setEditModalNode({ node: n, initialTab: 'compare' })
                  }}
                  onBranchDownstream={handleBranchDownstream}
                  onDeleteNode={handleDeleteNode}
                  onSelectTurnImage={(nid, imgId) =>
                    setNodes(prev => prev.map(n => (n.id === nid ? { ...n, image_id: imgId } : n)))
                  }
                />
              ))}
            </div>
          </div>

          <CanvasMinimap
            nodes={nodes}
            viewport={viewport}
            canvasWidth={containerRef.current?.clientWidth ?? 900}
            canvasHeight={containerRef.current?.clientHeight ?? 600}
            onPanToNode={targetNode => {
              const rect = containerRef.current?.getBoundingClientRect()
              if (rect) setViewport(centerOnNodeViewport(targetNode, rect.width - 320, rect.height, viewport.zoom))
              setSelectedNodeId(targetNode.id)
            }}
          />

          <CanvasHistoryDrawer
            open={historyOpen}
            historyImages={historyImages}
            references={references}
            loading={false}
            onClose={() => setHistoryOpen(false)}
            onAddHistoryAsNode={item => {
              const created = createNodeTemplate('image', {
                title: item.prompt ? item.prompt.slice(0, 10) : '历史引用',
                x: -viewport.x / viewport.zoom + 100,
                y: -viewport.y / viewport.zoom + 100,
                prompt: item.prompt,
                model: item.model,
                output_size: item.output_size,
                aspect_ratio: item.aspect_ratio,
                turn_id: item.turn_id,
                image_id: item.image_id,
                image_url: item.image_url,
              })
              setNodes(prev => [...prev, created])
              setSelectedNodeId(created.id)
            }}
            onAddRefAsNode={ref => {
              const created = createNodeTemplate('reference', {
                title: ref.name || '参考图',
                x: -viewport.x / viewport.zoom + 100,
                y: -viewport.y / viewport.zoom + 100,
                ref_id: ref.ref_id,
                usage: ref.usage,
                width_px: ref.width,
                height_px: ref.height,
                image_url: ref.url,
              })
              setNodes(prev => [...prev, created])
              setSelectedNodeId(created.id)
            }}
            onPreviewImage={onPreviewImage}
          />

          <CanvasAssistantPanel
            open={assistantOpen}
            capabilities={capabilities}
            activeNodeContext={
              selectedNode
                ? `节点类型: ${selectedNode.kind}, 标题: @${selectedNode.title}, 内容: ${selectedNode.prompt || selectedNode.description}`
                : '当前未选中节点'
            }
            onClose={() => setAssistantOpen(false)}
            onApplyDraft={(draft: AssistantDraft) => {
              if (!selectedNodeId) return
              setNodes(prev =>
                prev.map(n =>
                  n.id === selectedNodeId
                    ? { ...n, prompt: draft.prompt || n.prompt, output_size: draft.output_size || n.output_size, aspect_ratio: draft.aspect_ratio || n.aspect_ratio }
                    : n,
                ),
              )
              onNotice({ type: 'success', text: '已将 AI 草案应用到当前节点' })
            }}
          />
        </div>

        <CanvasNodeInspector
          node={selectedNode}
          selectedEdge={selectedEdge}
          allNodes={nodes}
          edges={edges}
          session={session}
          modelsInfo={modelsInfo}
          promptTemplates={capabilities?.prompt_templates ?? []}
          uploadingRef={uploadingRef}
          onUpdateNode={(nid, patch) => setNodes(prev => prev.map(n => (n.id === nid ? { ...n, ...patch } : n)))}
          onUploadNodeImage={handleUploadNodeImage}
          onAddEdge={handleAddEdge}
          onUpdateEdge={(eid, patch) => setEdges(prev => prev.map(e => (e.id === eid ? { ...e, ...patch } : e)))}
          onDeleteEdge={eid => {
            setEdges(prev => prev.filter(e => e.id !== eid))
            if (selectedEdgeId === eid) setSelectedEdgeId(null)
          }}
          onTriggerGenerate={handleTriggerGenerate}
          onOpenEdit={nid => {
            const n = nodes.find(item => item.id === nid)
            if (n) setEditModalNode({ node: n, initialTab: 'crop' })
          }}
          onOpenCompare={nid => {
            const n = nodes.find(item => item.id === nid)
            if (n) setEditModalNode({ node: n, initialTab: 'compare' })
          }}
          onRetryImage={(tid, iid) => session && void freeStudioApi.retryImage(session.id, tid, iid).then(r => onSessionUpdated(r.session))}
          onRegenerateTurn={tid => session && void freeStudioApi.regenerateTurn(session.id, tid).then(r => onSessionUpdated(r.session))}
          onCancelTurn={tid => session && void freeStudioApi.cancelTurn(session.id, tid).then(s => onSessionUpdated(s))}
          onGetPsdUrl={node =>
            node.ref_id
              ? freeStudioApi.getReferencePsdUrl(node.ref_id)
              : session && node.turn_id && node.image_id
                ? freeStudioApi.getOutputPsdUrl(session.id, node.turn_id, node.image_id)
                : null
          }
          onPreviewImage={onPreviewImage}
        />
      </div>

      {confirmPreview && (
        <ConfirmGenerateModal
          preview={confirmPreview.preview}
          nodeTitle={confirmPreview.node.title}
          modelLabel={modelsInfo?.model_labels[confirmPreview.preview.model] || confirmPreview.preview.model}
          fake={Boolean(capabilities?.fake || modelsInfo?.fake)}
          submitting={submittingNodeId === confirmPreview.node.id}
          onCancel={() => setConfirmPreview(null)}
          onConfirm={() => void handleExecuteGenerate()}
        />
      )}

      {capabilitiesOpen && capabilities && (
        <CanvasCapabilitiesModal capabilities={capabilities} onClose={() => setCapabilitiesOpen(false)} />
      )}

      {editModalNode && (
        <ImageEditModal
          node={editModalNode.node}
          sessionId={activeCanvas?.session_id ?? session?.id ?? null}
          imageUrl={resolveNodeDisplayImage(editModalNode.node, session) || ''}
          compareBeforeUrl={getCompareBeforeUrl(editModalNode.node)}
          initialTab={editModalNode.initialTab}
          onClose={() => setEditModalNode(null)}
          onAppliedAsset={(nid, asset, note) => {
            setNodes(prev =>
              prev.map(n =>
                n.id === nid
                  ? { ...n, ref_id: asset.ref_id, source_ref_id: n.ref_id || asset.ref_id, width_px: asset.width, height_px: asset.height, image_url: asset.url }
                  : n,
              ),
            )
            onNotice({ type: 'success', text: note || `已更新节点源图为 ${asset.name}` })
            setEditModalNode(null)
          }}
          onAppliedSplit={(nid, splitAssets) => {
            const baseNode = nodes.find(n => n.id === nid)
            if (!baseNode) return
            const newNodes = splitAssets.map((asset, i) =>
              createNodeTemplate('reference', {
                title: `${baseNode.title}_分块${i + 1}`,
                x: baseNode.x + 320,
                y: baseNode.y + i * 160,
                ref_id: asset.ref_id,
                source_ref_id: baseNode.ref_id,
                width_px: asset.width,
                height_px: asset.height,
                image_url: asset.url,
              }),
            )
            setNodes(prev => [...prev, ...newNodes])
            onNotice({ type: 'success', text: `已切分出 ${newNodes.length} 个子图节点` })
            setEditModalNode(null)
          }}
          onMaskReadyForConfirm={(nid, maskAsset, editPrompt) => {
            setNodes(prev =>
              prev.map(n =>
                n.id === nid
                  ? { ...n, prompt: editPrompt || n.prompt, metadata: { ...n.metadata, mask_ref_id: maskAsset.ref_id } }
                  : n,
              ),
            )
            setEditModalNode(null)
            void handleTriggerGenerate(nid)
          }}
        />
      )}
    </section>
  )
}
