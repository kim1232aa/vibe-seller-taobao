import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Main34Item } from '../../types'
import { sourceLabel } from '../imageLibrary/helpers'
import { ImagePreview } from '../imageLibrary/ImagePreview'
import { LibraryDialog } from '../imageLibrary/LibraryDialog'
import { formatUploadBytes } from './slotUploadHelpers'
import { slotLibraryApi, type SlotLibraryPage } from './slotLibraryApi'

const copy = 'mainImageWorkbench.slotLibrary'
const button = 'rounded border border-gray-300 px-3 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-50'

type PageResult = { page: SlotLibraryPage } | { error: string }

export function SlotLibraryPicker({ item, slotIndex, busy, onClose, onUse }: {
  item: Main34Item
  slotIndex: number
  busy: boolean
  onClose: () => void
  onUse: (imageId: string) => Promise<void>
}) {
  const { t } = useTranslation()
  const [offset, setOffset] = useState(0)
  const [result, setResult] = useState<PageResult | null>(null)
  const [submissionError, setSubmissionError] = useState('')
  const [saving, setSaving] = useState(false)
  const pending = useRef(false)
  const { item_id, store_id } = item
  const title = t(`${copy}.title`, { index: slotIndex })

  useEffect(() => {
    const controller = new AbortController()
    void slotLibraryApi.list({ store_id, item_id }, offset, controller.signal).then(
      page => { if (!controller.signal.aborted) setResult({ page }) },
      (error: unknown) => {
        if (!controller.signal.aborted) setResult({ error: String(error instanceof Error ? error.message : error) })
      },
    )
    return () => controller.abort()
  }, [store_id, item_id, offset])

  const applyImage = async (id: string) => {
    if (busy || pending.current) return
    pending.current = true
    setSaving(true)
    setSubmissionError('')
    try {
      await onUse(id)
      onClose()
    } catch (error) {
      setSubmissionError(error instanceof Error ? error.message : String(error))
    } finally {
      pending.current = false
      setSaving(false)
    }
  }

  const page = result && 'page' in result ? result.page : null
  const goTo = (next: number) => {
    setResult(null)
    setOffset(next)
    setSubmissionError('')
  }

  return (
    <LibraryDialog title={title} onClose={() => { if (!pending.current) onClose() }}>
      <div className="space-y-3 p-4">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-sm font-semibold">{title}</h2>
          <button type="button" className={button} disabled={saving} onClick={onClose}>
            {t('imageLibrary.close', '关闭')}
          </button>
        </div>
        {!result && <p role="status" className="text-xs text-gray-600">{t('imageLibrary.loading', '正在加载图片…')}</p>}
        {result && 'error' in result && <p role="alert" className="text-xs text-rose-700">{result.error}</p>}
        {submissionError && <p role="alert" className="text-xs text-rose-700">{submissionError}</p>}
        {saving && <p role="status" className="text-xs text-gray-600">{t('mainImageWorkbench.slotUpload.processing', '处理中…')}</p>}
        {page && (page.items.length === 0
          ? <p className="text-xs text-gray-600">{t(`${copy}.empty`)}</p>
          : <ul className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {page.items.map(image => (
              <li key={image.id} className="min-w-0 overflow-hidden rounded-lg border border-gray-200 text-xs">
                <ImagePreview url={image.thumbnail_url} label={image.name} thumbnail />
                <div className="space-y-1.5 p-2">
                  <p className="truncate font-medium" title={image.title || image.name}>{image.title || image.name}</p>
                  <p className="text-gray-600">{sourceLabel(t, image.source)} · <span>{t(image.item_id === item_id ? `${copy}.sameItem` : `${copy}.sameStore`)}</span></p>
                  <p className="text-gray-600">{image.width}×{image.height} · {formatUploadBytes(image.size_bytes)}</p>
                  <button type="button" disabled={busy || saving}
                    aria-label={t(`${copy}.useImage`, { name: image.name })}
                    className="rounded bg-indigo-600 px-2 py-1 text-white hover:bg-indigo-700 disabled:opacity-50"
                    onClick={() => void applyImage(image.id)}>
                    {t(`${copy}.use`)}
                  </button>
                </div>
              </li>
            ))}
          </ul>)}
        {page && (offset > 0 || page.total > page.limit) && (
          <div className="flex justify-end gap-2">
            <button type="button" className={button} disabled={saving || offset === 0}
              onClick={() => goTo(Math.max(0, offset - page.limit))}>{t('imageLibrary.previousPage', '上一页')}</button>
            <button type="button" className={button} disabled={saving || offset + page.limit >= page.total}
              onClick={() => goTo(offset + page.limit)}>{t('imageLibrary.nextPage', '下一页')}</button>
          </div>
        )}
      </div>
    </LibraryDialog>
  )
}
