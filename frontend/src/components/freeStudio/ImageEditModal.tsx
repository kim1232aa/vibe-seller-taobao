import { useEffect, useRef, useState } from 'react'
import { ModalShell } from '../ui/ModalShell'
import { formatFreeStudioError, freeStudioApi } from './freeStudioApi'
import type { CanvasNode, ImageSourceRefInput, ReferenceAsset } from './types'

type EditTab = 'crop' | 'rotate' | 'resize' | 'split' | 'white' | 'adjust' | 'mask' | 'compare'

export interface ImageEditModalProps {
  node: CanvasNode
  sessionId: string | null
  imageUrl: string
  compareBeforeUrl: string | null
  initialTab?: EditTab
  onClose: () => void
  onAppliedAsset: (nodeId: string, asset: ReferenceAsset, note?: string) => void
  onAppliedSplit: (nodeId: string, assets: ReferenceAsset[]) => void
  onMaskReadyForConfirm: (nodeId: string, maskAsset: ReferenceAsset, editPrompt: string) => void
}

function buildSourceRef(node: CanvasNode, sessionId: string | null): ImageSourceRefInput {
  if (node.ref_id) {
    return { ref_id: node.ref_id, usage: node.usage, name: node.title }
  }
  return {
    session_id: sessionId,
    turn_id: node.turn_id,
    image_id: node.image_id,
    usage: node.usage,
    name: node.title,
  }
}

export function ImageEditModal({
  node,
  sessionId,
  imageUrl,
  compareBeforeUrl,
  initialTab = 'crop',
  onClose,
  onAppliedAsset,
  onAppliedSplit,
  onMaskReadyForConfirm,
}: ImageEditModalProps) {
  const [tab, setTab] = useState<EditTab>(initialTab)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  // Crop (normalized 0..1)
  const [cropX, setCropX] = useState(0.1)
  const [cropY, setCropY] = useState(0.1)
  const [cropW, setCropW] = useState(0.8)
  const [cropH, setCropH] = useState(0.8)

  // Rotate & Flip
  const [angle, setAngle] = useState(0)
  const [flipX, setFlipX] = useState(false)
  const [flipY, setFlipY] = useState(false)

  // Resize (non-AI)
  const [resizeW, setResizeW] = useState(node.width_px || 1024)
  const [resizeH, setResizeH] = useState(node.height_px || 1024)

  // Split
  const [splitMode, setSplitMode] = useState<'grid' | 'triptych'>('grid')
  const [splitCols, setSplitCols] = useState(2)
  const [splitRows, setSplitRows] = useState(2)

  // White bg / Cutout
  const [whiteAction, setWhiteAction] = useState<'cutout' | 'purify'>('cutout')
  const [tolerance, setTolerance] = useState(27)

  // Adjust
  const [brightness, setBrightness] = useState(1.0)
  const [contrast, setContrast] = useState(1.0)
  const [saturation, setSaturation] = useState(1.0)
  const [sharpness, setSharpness] = useState(1.0)

  // Mask brush & Compare
  const [brushSize, setBrushSize] = useState(22)
  const [maskPrompt, setMaskPrompt] = useState('仅重绘蒙版涂抹区域，保持主体与其余画面不变')
  const [comparePos, setComparePos] = useState(50)
  const maskCanvasRef = useRef<HTMLCanvasElement | null>(null)
  const drawingRef = useRef(false)

  useEffect(() => {
    setTab(initialTab)
  }, [initialTab])

  const srcRef = buildSourceRef(node, sessionId)

  const runEdit = async (fn: () => Promise<void>) => {
    setBusy(true)
    setError('')
    try {
      await fn()
    } catch (err) {
      setError(formatFreeStudioError(err))
    } finally {
      setBusy(false)
    }
  }

  const paintPoint = (clientX: number, clientY: number) => {
    const cvs = maskCanvasRef.current
    if (!cvs) return
    const rect = cvs.getBoundingClientRect()
    const x = ((clientX - rect.left) / Math.max(1, rect.width)) * cvs.width
    const y = ((clientY - rect.top) / Math.max(1, rect.height)) * cvs.height
    const ctx = cvs.getContext('2d')
    if (!ctx) return
    ctx.fillStyle = 'rgba(239, 68, 68, 0.85)'
    ctx.beginPath()
    ctx.arc(x, y, brushSize / 2, 0, Math.PI * 2)
    ctx.fill()
  }

  const clearMaskCanvas = () => {
    const cvs = maskCanvasRef.current
    if (!cvs) return
    const ctx = cvs.getContext('2d')
    ctx?.clearRect(0, 0, cvs.width, cvs.height)
  }

  const exportMaskDataUrl = (): string => {
    const cvs = maskCanvasRef.current
    if (!cvs) return ''
    return cvs.toDataURL('image/png')
  }

  const psdUrl = node.ref_id
    ? freeStudioApi.getReferencePsdUrl(node.ref_id)
    : sessionId && node.turn_id && node.image_id
      ? freeStudioApi.getOutputPsdUrl(sessionId, node.turn_id, node.image_id)
      : null

  return (
    <ModalShell>
      <div data-testid="canvas-image-edit-modal" className="w-full max-w-3xl p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-200 pb-2.5">
          <div>
            <h2 className="text-sm font-bold text-gray-900">源图编辑工作台 · @{node.title}</h2>
            <p className="text-[11px] text-gray-500">
              本地裁剪/旋转/缩放/切分/泛洪去背/调色/蒙版均为离线 Pillow 处理，不消耗生图额度。
            </p>
          </div>
          <div className="flex items-center gap-2">
            {psdUrl && (
              <a
                href={psdUrl}
                download
                className="rounded-md border border-gray-300 bg-white px-2.5 py-1 text-xs text-gray-700 hover:bg-gray-50"
              >
                导出单层 PSD
              </a>
            )}
            <button
              type="button"
              onClick={onClose}
              className="rounded-md border border-gray-300 px-2.5 py-1 text-xs text-gray-600 hover:bg-gray-50"
            >
              关闭
            </button>
          </div>
        </div>

        {/* Tool Tabs */}
        <div className="flex flex-wrap gap-1 border-b border-gray-200 pb-2 text-xs">
          {(
            [
              ['crop', '裁剪'],
              ['rotate', '旋转/翻转'],
              ['resize', '基础缩放'],
              ['split', '网格/三联分割'],
              ['white', '泛洪去背/白底'],
              ['adjust', '调色'],
              ['mask', '画笔蒙版/重绘'],
              ['compare', '前后对比'],
            ] as Array<[EditTab, string]>
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`rounded-md px-2.5 py-1 font-medium ${
                tab === id
                  ? 'bg-indigo-600 text-white'
                  : 'bg-gray-100 text-gray-700 hover:bg-gray-200'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {error && (
          <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
            {error}
          </div>
        )}

        {/* Workspace content */}
        <div className="grid grid-cols-1 gap-4 md:grid-cols-[1fr_260px]">
          <div className="relative flex min-h-[280px] items-center justify-center overflow-hidden rounded-lg border border-gray-200 bg-gray-900 p-2">
            {tab === 'compare' ? (
              compareBeforeUrl ? (
                <div className="relative h-72 w-full select-none overflow-hidden">
                  <img
                    src={imageUrl}
                    alt="当前图"
                    className="h-full w-full object-contain"
                  />
                  <div
                    className="absolute inset-0 overflow-hidden"
                    style={{ clipPath: `inset(0 ${100 - comparePos}% 0 0)` }}
                  >
                    <img
                      src={compareBeforeUrl}
                      alt="对比源图"
                      className="h-full w-full object-contain"
                    />
                  </div>
                  <div
                    className="absolute inset-y-0 w-0.5 bg-amber-400"
                    style={{ left: `${comparePos}%` }}
                  />
                </div>
              ) : (
                <div className="text-xs text-gray-300">
                  当前节点尚无关联上游源图或前置版本可供对比。
                </div>
              )
            ) : tab === 'mask' ? (
              <div className="relative inline-block max-h-72">
                <img
                  src={imageUrl}
                  alt="蒙版底图"
                  className="max-h-72 w-auto select-none object-contain"
                />
                <canvas
                  ref={maskCanvasRef}
                  width={360}
                  height={360}
                  onMouseDown={e => {
                    drawingRef.current = true
                    paintPoint(e.clientX, e.clientY)
                  }}
                  onMouseMove={e => {
                    if (drawingRef.current) paintPoint(e.clientX, e.clientY)
                  }}
                  onMouseUp={() => {
                    drawingRef.current = false
                  }}
                  onMouseLeave={() => {
                    drawingRef.current = false
                  }}
                  className="absolute inset-0 h-full w-full cursor-crosshair"
                />
              </div>
            ) : (
              <img
                src={imageUrl}
                alt={node.title}
                style={{
                  transform:
                    tab === 'rotate'
                      ? `rotate(${angle}deg) scaleX(${flipX ? -1 : 1}) scaleY(${flipY ? -1 : 1})`
                      : undefined,
                  filter:
                    tab === 'adjust'
                      ? `brightness(${brightness}) contrast(${contrast}) saturate(${saturation})`
                      : undefined,
                }}
                className="max-h-72 w-auto object-contain transition-transform"
              />
            )}
          </div>

          {/* Right control column */}
          <div className="space-y-3 text-xs">
            {tab === 'crop' && (
              <>
                <div className="grid grid-cols-2 gap-2">
                  <label className="space-y-1">
                    <span>起点 X (0–0.9)</span>
                    <input type="number" step={0.05} min={0} max={0.9} value={cropX} onChange={e => setCropX(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                  </label>
                  <label className="space-y-1">
                    <span>起点 Y (0–0.9)</span>
                    <input type="number" step={0.05} min={0} max={0.9} value={cropY} onChange={e => setCropY(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                  </label>
                  <label className="space-y-1">
                    <span>宽度比例</span>
                    <input type="number" step={0.05} min={0.1} max={1} value={cropW} onChange={e => setCropW(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                  </label>
                  <label className="space-y-1">
                    <span>高度比例</span>
                    <input type="number" step={0.05} min={0.1} max={1} value={cropH} onChange={e => setCropH(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                  </label>
                </div>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editCrop({
                        ...srcRef,
                        x: cropX,
                        y: cropY,
                        width: cropW,
                        height: cropH,
                        normalized: true,
                      })
                      onAppliedAsset(node.id, res.asset, res.note)
                    })
                  }
                  className="w-full rounded-lg bg-indigo-600 py-2 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  应用裁剪
                </button>
              </>
            )}

            {tab === 'rotate' && (
              <>
                <div className="flex flex-wrap gap-1.5">
                  {[-90, 90, 180, 0].map(deg => (
                    <button
                      key={deg}
                      type="button"
                      onClick={() => setAngle(deg)}
                      className="rounded border border-gray-300 px-2 py-1 hover:bg-gray-50"
                    >
                      {deg === 0 ? '归零' : `${deg > 0 ? `+${deg}` : deg}°`}
                    </button>
                  ))}
                </div>
                <label className="block space-y-1">
                  <span>自定义旋转角度 ({angle}°)</span>
                  <input type="range" min={-180} max={180} value={angle} onChange={e => setAngle(Number(e.target.value))} className="w-full accent-indigo-600" />
                </label>
                <div className="flex gap-3">
                  <label className="inline-flex items-center gap-1">
                    <input type="checkbox" checked={flipX} onChange={e => setFlipX(e.target.checked)} />
                    水平镜像
                  </label>
                  <label className="inline-flex items-center gap-1">
                    <input type="checkbox" checked={flipY} onChange={e => setFlipY(e.target.checked)} />
                    垂直翻转
                  </label>
                </div>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editRotate({
                        ...srcRef,
                        angle,
                        flip_x: flipX,
                        flip_y: flipY,
                      })
                      onAppliedAsset(node.id, res.asset, res.note)
                    })
                  }
                  className="w-full rounded-lg bg-indigo-600 py-2 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  应用旋转/镜像
                </button>
              </>
            )}

            {tab === 'resize' && (
              <>
                <div className="rounded border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-900">
                  能力边界：本仓未接入 AI 超分模型，此处为 Pillow Lanczos 常规重采样缩放；如需增加细节请用 2K/4K 图生图重绘。
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <label className="space-y-1">
                    <span>宽度 (px)</span>
                    <input type="number" min={16} max={4096} value={resizeW} onChange={e => setResizeW(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                  </label>
                  <label className="space-y-1">
                    <span>高度 (px)</span>
                    <input type="number" min={16} max={4096} value={resizeH} onChange={e => setResizeH(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                  </label>
                </div>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editResize({
                        ...srcRef,
                        width: resizeW,
                        height: resizeH,
                      })
                      onAppliedAsset(node.id, res.asset, res.note)
                    })
                  }
                  className="w-full rounded-lg bg-indigo-600 py-2 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  应用尺寸缩放
                </button>
              </>
            )}

            {tab === 'split' && (
              <>
                <label className="block space-y-1">
                  <span>切分方式</span>
                  <select value={splitMode} onChange={e => setSplitMode(e.target.value as 'grid' | 'triptych')} className="w-full rounded border bg-white px-2 py-1">
                    <option value="grid">等分网格切图</option>
                    <option value="triptych">27:16 三联白缝智能切分</option>
                  </select>
                </label>
                {splitMode === 'grid' && (
                  <div className="grid grid-cols-2 gap-2">
                    <label className="space-y-1">
                      <span>列数</span>
                      <input type="number" min={1} max={4} value={splitCols} onChange={e => setSplitCols(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                    </label>
                    <label className="space-y-1">
                      <span>行数</span>
                      <input type="number" min={1} max={4} value={splitRows} onChange={e => setSplitRows(Number(e.target.value))} className="w-full rounded border px-2 py-1" />
                    </label>
                  </div>
                )}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editSplit({
                        ...srcRef,
                        mode: splitMode,
                        cols: splitCols,
                        rows: splitRows,
                      })
                      onAppliedSplit(node.id, res.assets)
                    })
                  }
                  className="w-full rounded-lg bg-indigo-600 py-2 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  切分并加入画布子图
                </button>
              </>
            )}

            {tab === 'white' && (
              <>
                <div className="rounded border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-900">
                  能力边界：仅基于白色边缘连通泛洪去背（非 AI 语义分割）；复杂背景请改用图生图。
                </div>
                <label className="block space-y-1">
                  <span>处理模式</span>
                  <select value={whiteAction} onChange={e => setWhiteAction(e.target.value as 'cutout' | 'purify')} className="w-full rounded border bg-white px-2 py-1">
                    <option value="cutout">透明底抠图 (RGBA PNG)</option>
                    <option value="purify">纯白底净化 (#FFFFFF)</option>
                  </select>
                </label>
                <label className="block space-y-1">
                  <span>近白容差 ({tolerance})</span>
                  <input type="range" min={5} max={70} value={tolerance} onChange={e => setTolerance(Number(e.target.value))} className="w-full accent-indigo-600" />
                </label>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editWhiteBg({
                        ...srcRef,
                        action: whiteAction,
                        tolerance,
                      })
                      onAppliedAsset(node.id, res.asset, res.note)
                    })
                  }
                  className="w-full rounded-lg bg-indigo-600 py-2 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  执行去背/白底处理
                </button>
              </>
            )}

            {tab === 'adjust' && (
              <>
                <label className="block space-y-1">
                  <span>亮度 ({brightness.toFixed(2)})</span>
                  <input type="range" min={0.4} max={1.8} step={0.05} value={brightness} onChange={e => setBrightness(Number(e.target.value))} className="w-full accent-indigo-600" />
                </label>
                <label className="block space-y-1">
                  <span>对比度 ({contrast.toFixed(2)})</span>
                  <input type="range" min={0.4} max={1.8} step={0.05} value={contrast} onChange={e => setContrast(Number(e.target.value))} className="w-full accent-indigo-600" />
                </label>
                <label className="block space-y-1">
                  <span>饱和度 ({saturation.toFixed(2)})</span>
                  <input type="range" min={0} max={2} step={0.05} value={saturation} onChange={e => setSaturation(Number(e.target.value))} className="w-full accent-indigo-600" />
                </label>
                <label className="block space-y-1">
                  <span>锐度 ({sharpness.toFixed(2)})</span>
                  <input type="range" min={0} max={2} step={0.05} value={sharpness} onChange={e => setSharpness(Number(e.target.value))} className="w-full accent-indigo-600" />
                </label>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editAdjust({
                        ...srcRef,
                        brightness,
                        contrast,
                        saturation,
                        sharpness,
                      })
                      onAppliedAsset(node.id, res.asset, res.note)
                    })
                  }
                  className="w-full rounded-lg bg-indigo-600 py-2 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  应用调色
                </button>
              </>
            )}

            {tab === 'mask' && (
              <>
                <label className="block space-y-1">
                  <span>画笔粗细 ({brushSize}px)</span>
                  <input type="range" min={6} max={60} value={brushSize} onChange={e => setBrushSize(Number(e.target.value))} className="w-full accent-rose-600" />
                </label>
                <button
                  type="button"
                  onClick={clearMaskCanvas}
                  className="w-full rounded border border-gray-300 py-1 hover:bg-gray-50"
                >
                  清空蒙版涂抹
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editComposite({
                        base: srcRef,
                        overlay_data_url: exportMaskDataUrl(),
                        opacity: 0.75,
                      })
                      onAppliedAsset(node.id, res.asset, '已将图层涂鸦叠合保存为新图')
                    })
                  }
                  className="w-full rounded border border-gray-300 bg-white py-1.5 font-medium text-gray-700 hover:bg-gray-50"
                >
                  仅保存图层叠合结果
                </button>
                <label className="block space-y-1 pt-1 border-t border-gray-200">
                  <span>局部重绘指令</span>
                  <textarea rows={2} value={maskPrompt} onChange={e => setMaskPrompt(e.target.value)} className="w-full rounded border px-2 py-1" />
                </label>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runEdit(async () => {
                      const res = await freeStudioApi.editMask({
                        source: srcRef,
                        mask_data_url: exportMaskDataUrl(),
                      })
                      onMaskReadyForConfirm(node.id, res.asset, maskPrompt)
                    })
                  }
                  className="w-full rounded-lg bg-indigo-600 py-2 font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  保存蒙版并确认重绘
                </button>
              </>
            )}

            {tab === 'compare' && compareBeforeUrl && (
              <label className="block space-y-1">
                <span>左右分割线 ({comparePos}%)</span>
                <input type="range" min={0} max={100} value={comparePos} onChange={e => setComparePos(Number(e.target.value))} className="w-full accent-indigo-600" />
                <p className="text-[11px] text-gray-500">左侧为源图/上游图，右侧为当前结果图。</p>
              </label>
            )}
          </div>
        </div>
      </div>
    </ModalShell>
  )
}
