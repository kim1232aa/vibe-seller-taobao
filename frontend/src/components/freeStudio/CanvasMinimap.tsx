import { useMemo } from 'react'
import { NODE_KIND_META } from './canvasHelpers'
import type { CanvasNode, CanvasViewport } from './types'

export interface CanvasMinimapProps {
  nodes: CanvasNode[]
  viewport: CanvasViewport
  canvasWidth: number
  canvasHeight: number
  onPanToNode: (node: CanvasNode) => void
}

export function CanvasMinimap({
  nodes,
  viewport,
  canvasWidth,
  canvasHeight,
  onPanToNode,
}: CanvasMinimapProps) {
  const bounds = useMemo(() => {
    if (nodes.length === 0) {
      return { minX: 0, minY: 0, maxX: 1000, maxY: 800, width: 1000, height: 800 }
    }
    let minX = Infinity
    let minY = Infinity
    let maxX = -Infinity
    let maxY = -Infinity
    for (const n of nodes) {
      minX = Math.min(minX, n.x)
      minY = Math.min(minY, n.y)
      maxX = Math.max(maxX, n.x + (n.width || 290))
      maxY = Math.max(maxY, n.y + 260)
    }
    const pad = 120
    const w = Math.max(600, maxX - minX + pad * 2)
    const h = Math.max(450, maxY - minY + pad * 2)
    return {
      minX: minX - pad,
      minY: minY - pad,
      maxX: maxX + pad,
      maxY: maxY + pad,
      width: w,
      height: h,
    }
  }, [nodes])

  const mapW = 160
  const mapH = 110
  const scaleX = mapW / bounds.width
  const scaleY = mapH / bounds.height

  // Viewport box
  const viewLeft = Math.max(0, (-viewport.x / viewport.zoom - bounds.minX) * scaleX)
  const viewTop = Math.max(0, (-viewport.y / viewport.zoom - bounds.minY) * scaleY)
  const viewW = Math.min(mapW, (canvasWidth / viewport.zoom) * scaleX)
  const viewH = Math.min(mapH, (canvasHeight / viewport.zoom) * scaleY)

  return (
    <div
      data-testid="canvas-minimap"
      className="absolute bottom-3 right-3 z-10 overflow-hidden rounded-lg border border-gray-300 bg-white/90 p-1 shadow-md backdrop-blur-xs select-none"
      style={{ width: `${mapW + 8}px`, height: `${mapH + 8}px` }}
    >
      <div className="relative h-full w-full rounded bg-gray-100">
        {nodes.map(n => {
          const nx = (n.x - bounds.minX) * scaleX
          const ny = (n.y - bounds.minY) * scaleY
          const nw = Math.max(6, (n.width || 290) * scaleX)
          const nh = Math.max(5, 200 * scaleY)
          const meta = NODE_KIND_META[n.kind]
          return (
            <button
              key={n.id}
              type="button"
              title={`定位到 @${n.title}`}
              onClick={e => {
                e.stopPropagation()
                onPanToNode(n)
              }}
              style={{
                left: `${nx}px`,
                top: `${ny}px`,
                width: `${nw}px`,
                height: `${nh}px`,
                backgroundColor: meta.accent,
              }}
              className="absolute rounded-[2px] opacity-75 hover:opacity-100"
            />
          )
        })}

        {/* Viewport frame */}
        <div
          style={{
            left: `${viewLeft}px`,
            top: `${viewTop}px`,
            width: `${viewW}px`,
            height: `${viewH}px`,
          }}
          className="pointer-events-none absolute border-2 border-indigo-600 bg-indigo-500/15 rounded-xs"
        />
      </div>
    </div>
  )
}
