import { useState } from 'react'
import { getReferenceUsageShortLabel } from './referenceControl'
import type { HistoryImageItem, ReferenceAsset } from './types'

export interface CanvasHistoryDrawerProps {
  open: boolean
  historyImages: HistoryImageItem[]
  references: ReferenceAsset[]
  loading: boolean
  onClose: () => void
  onAddHistoryAsNode: (item: HistoryImageItem) => void
  onAddRefAsNode: (ref: ReferenceAsset) => void
  onPreviewImage: (url: string, title: string) => void
}

export function CanvasHistoryDrawer({
  open,
  historyImages,
  references,
  loading,
  onClose,
  onAddHistoryAsNode,
  onAddRefAsNode,
  onPreviewImage,
}: CanvasHistoryDrawerProps) {
  const [tab, setTab] = useState<'history' | 'references'>('history')

  if (!open) return null

  return (
    <aside
      data-testid="canvas-history-drawer"
      className="absolute bottom-0 left-0 top-0 z-20 flex w-80 flex-col border-r border-gray-200 bg-white/95 text-xs shadow-xl backdrop-blur-sm"
    >
      <div className="flex items-center justify-between border-b border-gray-200 px-3.5 py-2.5">
        <div className="flex gap-1">
          <button
            type="button"
            onClick={() => setTab('history')}
            className={`rounded px-2.5 py-1 font-semibold ${
              tab === 'history' ? 'bg-indigo-600 text-white' : 'text-gray-600 hover:bg-gray-100'
            }`}
          >
            出图历史 ({historyImages.length})
          </button>
          <button
            type="button"
            onClick={() => setTab('references')}
            className={`rounded px-2.5 py-1 font-semibold ${
              tab === 'references' ? 'bg-indigo-600 text-white' : 'text-gray-600 hover:bg-gray-100'
            }`}
          >
            参考素材 ({references.length})
          </button>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded px-2 py-0.5 text-gray-400 hover:bg-gray-100 hover:text-gray-700"
        >
          ×
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
        {loading ? (
          <div className="py-8 text-center text-gray-400">加载中…</div>
        ) : tab === 'history' ? (
          historyImages.length === 0 ? (
            <div className="py-8 text-center text-gray-400">暂无成功出图记录</div>
          ) : (
            historyImages.map(item => (
              <div
                key={`${item.turn_id}-${item.image_id}`}
                className="overflow-hidden rounded-lg border border-gray-200 bg-white shadow-xs"
              >
                <div className="relative aspect-video w-full overflow-hidden bg-gray-100">
                  <button
                    type="button"
                    onClick={() => onPreviewImage(item.image_url, item.prompt)}
                    className="block h-full w-full"
                  >
                    <img src={item.image_url} alt="" className="h-full w-full object-cover" />
                  </button>
                  <span className="absolute bottom-1 right-1 rounded bg-black/70 px-1 text-[10px] text-white font-mono">
                    {item.width}×{item.height}
                  </span>
                </div>
                <div className="p-2 space-y-1.5">
                  <p className="line-clamp-2 text-[11px] text-gray-700">{item.prompt}</p>
                  <div className="flex items-center justify-between text-[10px] text-gray-500">
                    <span>{item.output_size.toUpperCase()} · {item.aspect_ratio || '自动'}</span>
                    <button
                      type="button"
                      onClick={() => onAddHistoryAsNode(item)}
                      className="rounded bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700 hover:bg-indigo-100"
                    >
                      + 引用到画布
                    </button>
                  </div>
                </div>
              </div>
            ))
          )
        ) : references.length === 0 ? (
          <div className="py-8 text-center text-gray-400">暂无参考素材</div>
        ) : (
          <div className="grid grid-cols-2 gap-2">
            {references.map(ref => (
              <div
                key={ref.ref_id}
                className="overflow-hidden rounded-lg border border-gray-200 bg-white p-1 text-center shadow-xs space-y-1"
              >
                <button
                  type="button"
                  onClick={() => onPreviewImage(ref.url, ref.name)}
                  className="block aspect-square w-full overflow-hidden rounded bg-gray-100"
                >
                  <img src={ref.url} alt={ref.name} className="h-full w-full object-cover" />
                </button>
                <div className="truncate text-[10px] text-gray-700">{ref.name}</div>
                <div className="flex items-center justify-between text-[10px]">
                  <span className="rounded bg-gray-100 px-1 text-gray-600">
                    {getReferenceUsageShortLabel(ref.usage)}
                  </span>
                  <button
                    type="button"
                    onClick={() => onAddRefAsNode(ref)}
                    className="text-indigo-600 hover:underline"
                  >
                    + 节点
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </aside>
  )
}
