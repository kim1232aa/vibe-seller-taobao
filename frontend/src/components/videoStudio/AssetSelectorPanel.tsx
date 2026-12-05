import { useRef, useState } from 'react'
import type { VideoProject } from '../../videoStudioTypes'

export interface AssetSelectorPanelProps {
  project: VideoProject
  busy: boolean
  onUploadFile: (file: File) => Promise<void>
  onAddLocalPath: (path: string) => Promise<void>
  onRemoveAsset: (assetId: string) => Promise<void>
  onConfirmImages: (note?: string) => Promise<void>
}

export function AssetSelectorPanel({
  project,
  busy,
  onUploadFile,
  onAddLocalPath,
  onRemoveAsset,
  onConfirmImages,
}: AssetSelectorPanelProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [localPath, setLocalPath] = useState('')
  const [confirmNote, setConfirmNote] = useState('')

  const imagesConfirmed = project.confirmations.images.confirmed

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    await onUploadFile(file)
  }

  const handleLocalImport = async () => {
    const trimmed = localPath.trim()
    if (!trimmed) return
    await onAddLocalPath(trimmed)
    setLocalPath('')
  }

  return (
    <section className="bg-white border border-gray-200 rounded-xl p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            1. 商品图片选择与人工确认
          </h3>
          <p className="text-[11px] text-gray-500">
            支持本地上传或从用户工作区安全路径导入（PNG / JPG / WEBP，单张 ≤ 20MB）。修改图片后需重新人工确认。
          </p>
        </div>
        <span
          data-testid="vs-images-confirm-badge"
          className={`px-2 py-0.5 rounded text-[11px] font-medium ${
            imagesConfirmed
              ? 'bg-emerald-100 text-emerald-800'
              : 'bg-amber-100 text-amber-800'
          }`}
        >
          {imagesConfirmed ? '✓ 图片已人工确认' : '待人工确认图片'}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <input
          ref={fileInputRef}
          type="file"
          data-testid="vs-asset-file-input"
          accept="image/png,image/jpeg,image/webp"
          onChange={e => void handleFileChange(e)}
          className="hidden"
        />
        <button
          type="button"
          data-testid="vs-upload-asset-btn"
          disabled={busy}
          onClick={() => fileInputRef.current?.click()}
          className="px-3 py-1.5 text-xs font-medium bg-indigo-50 text-indigo-700 border border-indigo-200 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
        >
          ＋ 上传商品图片
        </button>

        <div className="flex items-center gap-1.5 flex-1 min-w-[240px]">
          <input
            type="text"
            data-testid="vs-local-path-input"
            value={localPath}
            onChange={e => setLocalPath(e.target.value)}
            placeholder="输入授权工作区内的安全图片路径（如 stores/tb/item.jpg）"
            className="flex-1 px-2.5 py-1.5 text-xs border border-gray-300 rounded-lg focus:outline-none focus:ring-1 focus:ring-indigo-500"
          />
          <button
            type="button"
            data-testid="vs-add-local-asset-btn"
            disabled={busy || !localPath.trim()}
            onClick={() => void handleLocalImport()}
            className="px-3 py-1.5 text-xs font-medium bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 disabled:opacity-50 whitespace-nowrap"
          >
            安全路径导入
          </button>
        </div>
      </div>

      {project.assets.length === 0 ? (
        <div className="p-4 rounded-lg border border-dashed border-gray-300 text-center text-xs text-gray-400">
          尚未选择任何商品图片，请先上传或通过安全路径导入
        </div>
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          {project.assets.map((asset, idx) => (
            <div
              key={asset.asset_id}
              data-testid={`vs-asset-card-${asset.asset_id}`}
              className="rounded-lg border border-gray-200 bg-gray-50 overflow-hidden flex flex-col"
            >
              <div className="aspect-square bg-white flex items-center justify-center overflow-hidden border-b border-gray-200">
                <img
                  src={asset.preview_url}
                  alt={asset.source_name || asset.filename}
                  className="w-full h-full object-contain"
                />
              </div>
              <div className="p-2 space-y-1 text-[11px]">
                <div className="font-medium text-gray-800 truncate">
                  #{idx + 1} {asset.source_name || asset.filename}
                </div>
                <div className="text-gray-500 flex items-center justify-between">
                  <span>
                    {asset.width}×{asset.height} · {asset.format.toUpperCase()}
                  </span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void onRemoveAsset(asset.asset_id)}
                    className="text-rose-600 hover:underline"
                  >
                    移除
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-gray-100">
        <input
          type="text"
          value={confirmNote}
          onChange={e => setConfirmNote(e.target.value)}
          placeholder="图片确认备注（可选，例如：白底与细节图核对无误）"
          className="flex-1 min-w-[200px] px-2.5 py-1.5 text-xs border border-gray-300 rounded-md"
        />
        <button
          type="button"
          data-testid="vs-confirm-images-btn"
          disabled={busy || project.assets.length === 0}
          onClick={() => void onConfirmImages(confirmNote || undefined)}
          className={`px-4 py-1.5 text-xs font-medium rounded-lg disabled:opacity-50 ${
            imagesConfirmed
              ? 'bg-emerald-600 text-white hover:bg-emerald-700'
              : 'bg-indigo-600 text-white hover:bg-indigo-700'
          }`}
        >
          {imagesConfirmed ? '重新确认商品图片' : '确认商品图片'}
        </button>
      </div>
    </section>
  )
}
