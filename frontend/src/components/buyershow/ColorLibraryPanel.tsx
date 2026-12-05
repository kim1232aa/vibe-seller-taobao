import { useRef, useState } from 'react'
import type { BuyerShowColorLibrary, BuyerShowDrawCount } from '../../buyerShowTypes'
import { ColorMatchPreview } from './ColorMatchPreview'

export interface ColorLibraryPanelProps {
  colorLibrary: BuyerShowColorLibrary | null
  drawCount: BuyerShowDrawCount
  onDrawCountChange: (count: BuyerShowDrawCount) => void
  busy: boolean
  onRefresh: () => void
  onAddQueue: (name: string) => Promise<void>
  onDeleteQueue: (colorId: string, name: string) => Promise<void>
  onUploadImages: (colorId: string, files: File[]) => Promise<void>
  onDeleteImage: (colorId: string, index: number) => Promise<void>
  onScanFolder: (colorId: string, folder: string) => Promise<void>
  onPreview: (url: string, title?: string) => void
}

export function ColorLibraryPanel({
  colorLibrary,
  drawCount,
  onDrawCountChange,
  busy,
  onRefresh,
  onAddQueue,
  onDeleteQueue,
  onUploadImages,
  onDeleteImage,
  onScanFolder,
  onPreview,
}: ColorLibraryPanelProps) {
  const [adding, setAdding] = useState(false)
  const [newName, setNewName] = useState('')
  const [folderInputs, setFolderInputs] = useState<Record<string, string>>({})
  const fileInputRefs = useRef<Record<string, HTMLInputElement | null>>({})

  const queues = colorLibrary?.queues ?? []

  const submitAdd = async () => {
    const trimmed = newName.trim()
    if (!trimmed) return
    await onAddQueue(trimmed)
    setNewName('')
    setAdding(false)
  }

  return (
    <section
      aria-label="多色系商品参考图库"
      className="bg-white border border-gray-200 rounded-xl p-3 space-y-3"
    >
      <div className="flex items-center justify-between gap-2">
        <div>
          <h2 className="text-xs font-bold text-gray-900">多色系商品参考图库</h2>
          <p className="text-[11px] text-gray-500">按反推主色智能匹配 · Round-Robin 轮询抽图</p>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          disabled={busy}
          className="px-2 py-1 text-[11px] border border-gray-200 rounded-md text-gray-600 hover:bg-gray-50 disabled:opacity-50"
        >
          刷新
        </button>
      </div>

      <div className="flex items-center justify-between gap-2 bg-gray-50 border border-gray-200 rounded-lg px-2.5 py-1.5 text-xs">
        <span className="text-gray-600">单次抽图数</span>
        <select
          aria-label="单次参考图抽取数"
          value={drawCount}
          onChange={e => onDrawCountChange(e.target.value as BuyerShowDrawCount)}
          className="bg-white border border-gray-300 rounded px-2 py-0.5 text-xs text-gray-800"
        >
          <option value="1">固定抽 1 张</option>
          <option value="2">固定抽 2 张</option>
          <option value="random">随机抽 1~2 张</option>
        </select>
      </div>

      <ColorMatchPreview drawCount={drawCount} onPreview={onPreview} />

      {adding ? (
        <div className="flex items-center gap-1.5">
          <input
            type="text"
            value={newName}
            onChange={e => setNewName(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter') {
                e.preventDefault()
                void submitAdd()
              }
            }}
            placeholder="输入色系名称（如：粉色 / 卡其色）"
            className="flex-1 min-w-0 px-2.5 py-1 text-xs border border-indigo-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
          />
          <button
            type="button"
            disabled={busy || !newName.trim()}
            onClick={() => void submitAdd()}
            className="px-2.5 py-1 text-xs font-medium bg-indigo-600 text-white rounded-md hover:bg-indigo-700 disabled:opacity-50"
          >
            确定
          </button>
          <button
            type="button"
            onClick={() => {
              setAdding(false)
              setNewName('')
            }}
            className="px-2 py-1 text-xs text-gray-500 hover:text-gray-700"
          >
            取消
          </button>
        </div>
      ) : (
        <button
          type="button"
          data-testid="buyershow-add-color-btn"
          onClick={() => setAdding(true)}
          className="w-full py-1.5 text-xs font-medium border border-dashed border-indigo-300 text-indigo-700 bg-indigo-50/50 hover:bg-indigo-50 rounded-lg transition-colors"
        >
          + 添加色系队列
        </button>
      )}

      <div className="space-y-2.5 max-h-[340px] overflow-y-auto pr-0.5">
        {queues.map(q => {
          const nextIdx = q.count > 0 ? q.current_index % q.count : 0
          return (
            <div
              key={q.id}
              data-testid={`color-queue-${q.id}`}
              className="border border-gray-200 rounded-lg p-2.5 bg-gray-50/60 space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 min-w-0">
                  <span className="text-xs font-semibold text-gray-900 truncate">{q.name}</span>
                  <span
                    className={`text-[10px] px-1.5 py-0.5 rounded font-mono ${
                      q.count > 0
                        ? 'bg-indigo-100 text-indigo-700'
                        : 'bg-gray-200 text-gray-500'
                    }`}
                  >
                    {q.count > 0 ? `待用 ${nextIdx + 1}/${q.count}` : '空队列'}
                  </span>
                </div>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void onDeleteQueue(q.id, q.name)}
                  aria-label={`删除色系 ${q.name}`}
                  className="text-[11px] text-rose-600 hover:text-rose-700 disabled:opacity-50"
                >
                  删除
                </button>
              </div>

              <div className="flex items-center gap-1">
                <input
                  type="text"
                  value={folderInputs[q.id] ?? q.folder}
                  onChange={e =>
                    setFolderInputs(prev => ({ ...prev, [q.id]: e.target.value }))
                  }
                  placeholder="可选：扫描本地目录路径"
                  className="flex-1 min-w-0 px-2 py-1 text-[11px] bg-white border border-gray-200 rounded"
                />
                <button
                  type="button"
                  disabled={busy || !(folderInputs[q.id] ?? q.folder).trim()}
                  onClick={() =>
                    void onScanFolder(q.id, (folderInputs[q.id] ?? q.folder).trim())
                  }
                  className="px-2 py-1 text-[11px] bg-white border border-gray-200 rounded hover:bg-gray-100 disabled:opacity-50 shrink-0"
                >
                  扫描
                </button>
              </div>

              <div className="grid grid-cols-4 gap-1.5">
                {q.images.map(img => {
                  const onlineImages = q.images.filter(i => i.exists)
                  const nextOnline =
                    onlineImages.length > 0
                      ? onlineImages[q.current_index % onlineImages.length]
                      : null
                  const isNext = nextOnline?.index === img.index
                  return (
                    <div
                      key={`${q.id}-${img.index}-${img.name}`}
                      className={`group relative aspect-square rounded-md overflow-hidden border bg-white ${
                        isNext ? 'border-indigo-500 ring-1 ring-indigo-500' : 'border-gray-200'
                      }`}
                    >
                      {img.exists ? (
                        <button
                          type="button"
                          onClick={() => onPreview(img.url, `${q.name} · ${img.name}`)}
                          className="w-full h-full block"
                        >
                          <img
                            src={img.url}
                            alt={img.name}
                            className="w-full h-full object-cover"
                          />
                        </button>
                      ) : (
                        <div
                          title={`离线路径不可用：${img.name}`}
                          className="w-full h-full flex flex-col items-center justify-center bg-gray-100 text-[9px] text-gray-500 px-1 text-center"
                        >
                          <span>离线</span>
                          <span className="truncate w-full">{img.name}</span>
                        </div>
                      )}
                      {isNext && (
                        <span className="absolute top-0.5 left-0.5 px-1 py-0.2 bg-indigo-600 text-white text-[9px] rounded font-semibold">
                          下张
                        </span>
                      )}
                      <button
                        type="button"
                        aria-label={`移除参考图 ${img.name}`}
                        disabled={busy}
                        onClick={() => void onDeleteImage(q.id, img.index)}
                        className="absolute top-0.5 right-0.5 w-4 h-4 rounded bg-black/70 text-white text-[10px] leading-none flex items-center justify-center opacity-0 group-hover:opacity-100 focus:opacity-100"
                      >
                        ×
                      </button>
                    </div>
                  )
                })}

                <button
                  type="button"
                  disabled={busy}
                  onClick={() => fileInputRefs.current[q.id]?.click()}
                  className="aspect-square rounded-md border border-dashed border-gray-300 bg-white hover:border-indigo-400 hover:bg-indigo-50/40 flex flex-col items-center justify-center text-[10px] text-gray-500 hover:text-indigo-700 disabled:opacity-50"
                >
                  <span className="text-sm font-bold">+</span>
                  <span>加图</span>
                </button>
                <input
                  ref={el => {
                    fileInputRefs.current[q.id] = el
                  }}
                  type="file"
                  accept="image/*"
                  multiple
                  aria-label={`上传参考图到 ${q.name}`}
                  className="hidden"
                  onChange={e => {
                    const list = Array.from(e.target.files ?? [])
                    if (list.length > 0) {
                      void onUploadImages(q.id, list)
                    }
                    e.target.value = ''
                  }}
                />
              </div>
            </div>
          )
        })}
      </div>
    </section>
  )
}
