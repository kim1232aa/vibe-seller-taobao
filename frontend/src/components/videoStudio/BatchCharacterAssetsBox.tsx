import { useRef, useState } from 'react'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type { BatchImageItem } from '../../videoStudioTypes'

export interface BatchCharacterAssetsBoxProps {
  femaleCharacters: BatchImageItem[]
  maleCharacters: BatchImageItem[]
  disabled: boolean
  onFemaleChange: (next: BatchImageItem[]) => void
  onMaleChange: (next: BatchImageItem[]) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

function GenderSlotGroup({
  label,
  testPrefix,
  items,
  disabled,
  onChange,
  onNotice,
}: {
  label: string
  testPrefix: string
  items: BatchImageItem[]
  disabled: boolean
  onChange: (next: BatchImageItem[]) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const [localPath, setLocalPath] = useState('')
  const [busy, setBusy] = useState(false)

  const handleUpload = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return
    const room = 2 - items.length
    if (room <= 0) {
      onNotice({ type: 'error', text: `${label}最多支持 2 张` })
      return
    }
    setBusy(true)
    try {
      const res = await videoStudioApi.uploadBatchImages(
        Array.from(fileList).slice(0, room),
      )
      onChange([...items, ...(res.images || [])].slice(0, 2))
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setBusy(false)
    }
  }

  const handleLocal = async () => {
    const trimmed = localPath.trim()
    if (!trimmed || items.length >= 2) return
    setBusy(true)
    try {
      const img = await videoStudioApi.addLocalBatchImage(trimmed)
      onChange([...items, img].slice(0, 2))
      setLocalPath('')
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="p-2 rounded bg-white border border-gray-200 space-y-1.5 text-[11px]">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <span className="font-medium text-gray-700">
          {label}（{items.length}/2，仅自有/合成参考）
        </span>
        <div className="flex items-center gap-1">
          <input
            ref={inputRef}
            type="file"
            multiple
            data-testid={`${testPrefix}-input`}
            accept="image/png,image/jpeg,image/webp"
            disabled={disabled || busy || items.length >= 2}
            onChange={e => {
              void handleUpload(e.target.files)
              e.target.value = ''
            }}
            className="hidden"
          />
          <button
            type="button"
            data-testid={`${testPrefix}-upload-btn`}
            disabled={disabled || busy || items.length >= 2}
            onClick={() => inputRef.current?.click()}
            className="px-2 py-0.5 bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100 disabled:opacity-50"
          >
            ＋ 上传
          </button>
          <input
            type="text"
            value={localPath}
            disabled={disabled || busy || items.length >= 2}
            onChange={e => setLocalPath(e.target.value)}
            placeholder="安全路径"
            className="w-28 px-1.5 py-0.5 border border-gray-300 rounded"
          />
          <button
            type="button"
            disabled={disabled || busy || !localPath.trim() || items.length >= 2}
            onClick={() => void handleLocal()}
            className="px-1.5 py-0.5 border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50"
          >
            导入
          </button>
        </div>
      </div>
      {items.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {items.map((img, idx) => (
            <span
              key={`${img.file}-${idx}`}
              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-gray-50 border border-gray-200"
            >
              <span className="max-w-[110px] truncate">
                {img.original_name || img.file}
              </span>
              {!disabled && (
                <button
                  type="button"
                  onClick={() =>
                    onChange(items.filter((_, itemIdx) => itemIdx !== idx))
                  }
                  className="text-rose-600 hover:underline"
                >
                  ✕
                </button>
              )}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

export function BatchCharacterAssetsBox({
  femaleCharacters,
  maleCharacters,
  disabled,
  onFemaleChange,
  onMaleChange,
  onNotice,
}: BatchCharacterAssetsBoxProps) {
  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-2">
      <GenderSlotGroup
        label="女性角色资产"
        testPrefix="vs-batch-female-char"
        items={femaleCharacters}
        disabled={disabled}
        onChange={onFemaleChange}
        onNotice={onNotice}
      />
      <GenderSlotGroup
        label="男性角色资产"
        testPrefix="vs-batch-male-char"
        items={maleCharacters}
        disabled={disabled}
        onChange={onMaleChange}
        onNotice={onNotice}
      />
    </div>
  )
}
