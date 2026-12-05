import { useEffect, useId, useRef, useState } from 'react'
import {
  COPY_LABELS,
  COPY_LIMITS,
  type MaterialCenterCopyDraft,
  type MaterialCenterItem,
} from '../../materialCenterTypes'

export interface MaterialCopyModalProps {
  item: MaterialCenterItem
  busy: boolean
  onClose: () => void
  onGenerateCopy: (item: MaterialCenterItem) => Promise<void>
  onSaveCopy: (item: MaterialCenterItem, draft: MaterialCenterCopyDraft) => Promise<void>
  onSaveAndWriteback?: (item: MaterialCenterItem, draft: MaterialCenterCopyDraft) => Promise<void>
}

const FIELDS: Array<keyof MaterialCenterCopyDraft> = [
  'sell_point_1',
  'sell_point_2',
  'short_title',
  'item_title_8',
  'recommend_reason',
]

export function MaterialCopyModal({
  item,
  busy,
  onClose,
  onGenerateCopy,
  onSaveCopy,
  onSaveAndWriteback,
}: MaterialCopyModalProps) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDialogElement | null>(null)
  const [draft, setDraft] = useState<MaterialCenterCopyDraft>(() => ({ ...item.copy_draft }))
  const [copiedKey, setCopiedKey] = useState<string | null>(null)

  useEffect(() => {
    const dlg = dialogRef.current
    if (!dlg) return
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal()
    } else {
      dlg.setAttribute('open', '')
    }
    const handleClose = () => {
      dlg.returnValue = ''
      onClose()
    }
    dlg.addEventListener('close', handleClose)
    return () => dlg.removeEventListener('close', handleClose)
  }, [onClose])

  const closeSafely = () => {
    const dlg = dialogRef.current
    if (dlg && typeof dlg.close === 'function' && dlg.open) {
      dlg.close()
    } else {
      onClose()
    }
  }

  const copyField = async (key: keyof MaterialCenterCopyDraft) => {
    const val = draft[key] || ''
    if (!val) return
    try {
      await navigator.clipboard.writeText(val)
      setCopiedKey(key)
      window.setTimeout(() => setCopiedKey(prev => (prev === key ? null : prev)), 1500)
    } catch {
      // Ignore clipboard failures in restricted environments
    }
  }

  return (
    <dialog
      ref={dialogRef}
      data-testid="mc-copy-dialog"
      aria-labelledby={titleId}
      className="m-auto rounded-xl shadow-2xl border border-gray-200 max-w-xl w-[94vw] p-0 bg-white text-xs overflow-hidden"
    >
      <div className="px-4 py-3 border-b border-gray-200 bg-gray-50 flex items-center justify-between gap-2">
        <div className="min-w-0">
          <h1 id={titleId} className="text-sm font-semibold text-gray-900">
            卖点文案与短标题编辑
          </h1>
          <p className="text-[11px] text-gray-500 truncate mt-0.5">
            {item.title} · ID {item.item_id}
          </p>
        </div>
        <button
          type="button"
          onClick={closeSafely}
          aria-label="关闭弹窗"
          className="text-gray-400 hover:text-gray-700 p-1 text-base leading-none"
        >
          ✕
        </button>
      </div>

      <div className="p-4 space-y-3">
        <div className="flex items-center justify-between gap-2 bg-indigo-50/70 border border-indigo-100 rounded-lg px-3 py-2">
          <span className="text-[11px] text-indigo-900">
            AI 会自动读取商品标题与干净主图，按千牛字段字数上限生成（已避开禁用词）。
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={() => void onGenerateCopy(item)}
            className="px-3 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 whitespace-nowrap shrink-0"
          >
            {busy ? '生成中…' : 'AI 生成卖点文案'}
          </button>
        </div>

        {FIELDS.map(key => {
          const val = draft[key] || ''
          const limit = COPY_LIMITS[key]
          const over = val.length > limit
          return (
            <div key={key} className="space-y-1">
              <div className="flex items-center justify-between">
                <label htmlFor={`copy-${key}`} className="font-medium text-gray-800">
                  {COPY_LABELS[key]}
                </label>
                <span className={`tabular-nums text-[11px] ${over ? 'text-rose-600 font-semibold' : 'text-gray-500'}`}>
                  {val.length}/{limit}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <input
                  id={`copy-${key}`}
                  type="text"
                  autoFocus={key === 'sell_point_1'}
                  value={val}
                  onChange={e => setDraft(prev => ({ ...prev, [key]: e.target.value }))}
                  className={`flex-1 px-2.5 py-1.5 border rounded-md text-xs focus:outline-none focus:ring-1 ${
                    over ? 'border-rose-400 focus:ring-rose-500' : 'border-gray-300 focus:ring-indigo-500'
                  }`}
                />
                <button
                  type="button"
                  disabled={!val}
                  onClick={() => void copyField(key)}
                  className="px-2.5 py-1.5 text-[11px] border border-gray-300 rounded-md hover:bg-gray-50 disabled:opacity-40 whitespace-nowrap"
                >
                  {copiedKey === key ? '已复制' : '复制'}
                </button>
              </div>
            </div>
          )
        })}
      </div>

      <div className="px-4 py-3 border-t border-gray-200 bg-gray-50 flex items-center justify-end gap-2">
        <button
          type="button"
          onClick={closeSafely}
          className="px-3 py-1.5 text-xs font-medium text-gray-700 bg-white border border-gray-300 rounded-lg hover:bg-gray-50"
        >
          关闭
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => void onSaveCopy(item, draft)}
          className="px-4 py-1.5 text-xs font-medium text-indigo-700 bg-indigo-50 border border-indigo-200 rounded-lg hover:bg-indigo-100 disabled:opacity-50"
        >
          保存文案草稿
        </button>
        {onSaveAndWriteback && (
          <button
            type="button"
            data-testid="mc-copy-writeback-btn"
            disabled={busy}
            onClick={() => void onSaveAndWriteback(item, draft)}
            className="px-4 py-1.5 text-xs font-medium text-white bg-emerald-600 rounded-lg hover:bg-emerald-700 disabled:opacity-50"
          >
            {busy ? '同步中…' : '保存并同步到千牛'}
          </button>
        )}
      </div>
    </dialog>
  )
}
