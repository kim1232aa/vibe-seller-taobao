import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { imageLibraryApi } from './api'
import { saveRedrawHandoff } from './helpers'
import { ImageDetail } from './ImageDetail'
import { LibraryDialog } from './LibraryDialog'
import { LibraryFilters } from './LibraryFilters'
import { LibraryImages } from './LibraryImages'
import type { ImageLibraryFilters, ImageLibraryImage, LibraryPage, LibraryTag, RedrawHandoff } from './types'

const emptyPage: LibraryPage = { items: [], total: 0, offset: 0, limit: 24, stores: [] }
const emptyFilters: ImageLibraryFilters = {
  store_id: '', source: '', review_status: '', start_date: '', end_date: '', tag: [], q: '', offset: 0, limit: 24,
}
const button = 'rounded border border-gray-300 bg-white px-3 py-2 text-xs text-gray-700 hover:bg-gray-50 disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-indigo-500'

export interface ImageLibraryWorkbenchProps {
  onRedraw: (handoff: RedrawHandoff) => void | Promise<void>
  onFreeRedraw?: (handoff: RedrawHandoff) => void | Promise<void>
  initialStoreId?: string
}

export function ImageLibraryWorkbench({ onRedraw, onFreeRedraw, initialStoreId = '' }: ImageLibraryWorkbenchProps) {
  const { t } = useTranslation()
  const tabId = useId()
  const [traces, setTraces] = useState(false)
  const [filters, setFilters] = useState<ImageLibraryFilters>({ ...emptyFilters, store_id: initialStoreId })
  const [page, setPage] = useState<LibraryPage>(emptyPage)
  const [tags, setTags] = useState<LibraryTag[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [focused, setFocused] = useState<ImageLibraryImage | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<{ tag: string; count: number } | null>(null)
  const [notice, setNotice] = useState<{ error: boolean; text: string } | null>(null)
  const sequence = useRef(0)
  const actionBusy = useRef(false)
  const psdInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const requestId = ++sequence.current
    const controller = new AbortController()
    const load = async () => {
      setLoading(true)
      try {
        const [nextPage, nextTags] = await Promise.all([
          imageLibraryApi.list(filters, traces, controller.signal), imageLibraryApi.tags(controller.signal),
        ])
        if (controller.signal.aborted || requestId !== sequence.current) return
        setPage(nextPage)
        setTags(nextTags.tags)
        setNotice(current => current?.error ? null : current)
      } catch (error) {
        if (controller.signal.aborted || requestId !== sequence.current) return
        setPage(previous => ({ ...emptyPage, stores: previous.stores }))
        setNotice({ error: true, text: error instanceof Error ? error.message : t('imageLibrary.loadFailed', '加载图库失败') })
      } finally {
        if (!controller.signal.aborted && requestId === sequence.current) setLoading(false)
      }
    }
    void load()
    return () => { controller.abort() }
  }, [filters, traces, revision, t])

  const changeFilters = (change: Partial<ImageLibraryFilters>) => {
    setSelected(new Set())
    setNotice(null)
    setFilters(current => ({ ...current, ...change, offset: 0 }))
  }
  const toggle = (id: string) => setSelected(current => {
    const next = new Set(current)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })
  const allSelected = page.items.length > 0 && page.items.every(item => selected.has(item.id))
  const run = async (action: () => Promise<void>) => {
    if (actionBusy.current) return
    actionBusy.current = true
    setBusy(true)
    setNotice(null)
    try { await action() } catch (error) {
      setNotice({ error: true, text: error instanceof Error ? error.message : t('imageLibrary.actionFailed', '操作失败') })
    } finally { actionBusy.current = false; setBusy(false) }
  }
  const importPsd = (file: File) => void run(async () => {
    if (file.size > 64 * 1024 * 1024) throw new Error(t('imageLibrary.psdTooLarge', 'PSD 文件不能超过 64 MB'))
    const imported = await imageLibraryApi.importPsd(file, initialStoreId || filters.store_id)
    setFocused(imported)
    setTraces(false)
    setSelected(new Set())
    setFilters({ ...emptyFilters, store_id: imported.store_id || '', source: 'imported' })
    setNotice({ error: false, text: t('imageLibrary.psdImported', 'PSD 已导入为 PNG 参考图') })
  })
  const redraw = (item: ImageLibraryImage, free = false) => void run(async () => {
    const handoff = await imageLibraryApi.redraw(item.id)
    saveRedrawHandoff(handoff)
    await (free && onFreeRedraw ? onFreeRedraw : onRedraw)(handoff)
  })
  const download = (item: ImageLibraryImage, trace = false) => void run(async () => {
    await (trace ? imageLibraryApi.downloadTrace(item.id) : imageLibraryApi.downloadImage(item.id))
  })
  const previewDelete = (tag: string) => void run(async () => {
    const preview = await imageLibraryApi.deletePreview(tag)
    setDeleteTarget({ tag: preview.tag, count: preview.affected_images })
  })
  const totalPages = Math.max(1, Math.ceil(page.total / filters.limit))
  const currentPage = Math.floor(filters.offset / filters.limit) + 1
  const visibleItems = loading ? [] : page.items
  return (
    <div data-testid="image-library-workbench" className="flex h-full min-h-0 flex-col overflow-y-auto bg-gray-50 text-gray-900">
      <header className="border-b border-gray-200 bg-white px-4 pt-4">
        <h1 className="text-base font-semibold">{t('imageLibrary.title', '全局图库')}</h1>
        <p className="mt-1 text-xs text-gray-500">{t('imageLibrary.subtitle', '汇总主图、素材、买家秀和自由生图，按图找提示词与审核记录')}</p>
        {!traces && <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-gray-600">
          <input hidden ref={psdInput} type="file" accept=".psd,image/vnd.adobe.photoshop" onChange={event => {
            const file = event.currentTarget.files?.[0]
            event.currentTarget.value = ''
            if (file) importPsd(file)
          }} />
          <button type="button" disabled={busy} className={button} onClick={() => psdInput.current?.click()}>{t('imageLibrary.importPsd', '导入 PSD')}</button>
          <span>{t('imageLibrary.psdScope', 'PSD v1 导入为 PNG（8 位 RGB 像素层或可读合成预览）；导出为单个可编辑 RGBA 像素层。')}</span>
        </div>}
        <div role="tablist" aria-label={t('imageLibrary.views', '图库视图')} className="mt-3 flex gap-5">
          {([false, true] as const).map(value => <button key={String(value)} type="button" role="tab"
            id={`${tabId}-${value}`} aria-controls={`${tabId}-panel`} aria-selected={traces === value}
            tabIndex={traces === value ? 0 : -1}
            className={`border-b-2 py-2 text-xs font-semibold ${traces === value ? 'border-indigo-600 text-indigo-600' : 'border-transparent text-gray-500'}`}
            onClick={() => setTraces(value)} onKeyDown={event => {
              if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
                event.preventDefault()
                setTraces(event.key === 'Home' ? false : event.key === 'End' ? true : !traces)
                const next = event.key === 'Home' ? false : event.key === 'End' ? true : !traces
                document.getElementById(`${tabId}-${next}`)?.focus()
              }
            }}>{value ? t('imageLibrary.traces', '生成追踪') : t('imageLibrary.gallery', '图片网格')}</button>)}
        </div>
      </header>
      <LibraryFilters filters={filters} stores={page.stores} tags={tags} busy={busy}
        onChange={changeFilters} onSearch={() => setRevision(value => value + 1)} onDeleteTag={previewDelete} />
      {notice && <div role={notice.error ? 'alert' : 'status'} className={`border-b px-4 py-2 text-xs ${notice.error ? 'border-rose-200 bg-rose-50 text-rose-800' : 'border-emerald-200 bg-emerald-50 text-emerald-800'}`}>{notice.text}</div>}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-gray-200 bg-white px-4 py-3 text-xs text-gray-600">
        <div className="flex flex-wrap items-center gap-3">
          <span>{t('imageLibrary.total', '共 {{count}} 张', { count: page.total })}</span>
          <label className="inline-flex items-center gap-2"><input type="checkbox" className="accent-indigo-600" checked={allSelected} disabled={loading || page.items.length === 0} onChange={() => setSelected(current => {
            const next = new Set(current)
            page.items.forEach(item => { if (allSelected) next.delete(item.id); else next.add(item.id) })
            return next
          })} />{t('imageLibrary.selectPage', '本页全选')}</label>
          <span aria-live="polite">{t('imageLibrary.selected', '已选 {{count}} 张', { count: selected.size })}</span>
          <button type="button" disabled={selected.size === 0} className="text-indigo-600 disabled:opacity-50" onClick={() => setSelected(new Set())}>{t('imageLibrary.clearSelection', '取消选择')}</button>
        </div>
        <button type="button" disabled={selected.size === 0 || selected.size > 100 || busy} className={button} onClick={() => void run(async () => { await imageLibraryApi.downloadSelected([...selected]) })}>{t('imageLibrary.downloadSelected', '下载所选 ZIP')}</button>
      </div>
      {selected.size > 100 && <p role="alert" className="px-4 pt-3 text-xs text-amber-800">{t('imageLibrary.batchLimit', '每包最多 100 张，请取消部分选择后再下载')}</p>}
      <section id={`${tabId}-panel`} role="tabpanel" aria-labelledby={`${tabId}-${traces}`} aria-busy={loading} className="flex-1 p-4">
        {loading ? <p role="status" className="py-12 text-center text-sm text-gray-500">{t('imageLibrary.loading', '正在加载图片…')}</p>
          : visibleItems.length === 0 ? <p className="rounded-lg border border-dashed border-gray-300 py-14 text-center text-sm text-gray-500">{t('imageLibrary.empty', '当前筛选下没有图片')}</p>
            : <LibraryImages items={visibleItems} traces={traces} selected={selected} onSelect={toggle} onOpen={setFocused}
              onDownload={item => download(item)} onPackage={item => download(item, true)} />}
      </section>
      <footer className="flex flex-wrap items-center justify-end gap-3 border-t border-gray-200 bg-white px-4 py-3 text-xs text-gray-500">
        <span>{t('imageLibrary.page', '第 {{page}} / {{total}} 页', { page: currentPage, total: totalPages })}</span>
        <button type="button" className={button} disabled={loading || filters.offset === 0} onClick={() => setFilters(current => ({ ...current, offset: Math.max(0, current.offset - current.limit) }))}>{t('imageLibrary.previousPage', '上一页')}</button>
        <button type="button" className={button} disabled={loading || filters.offset + filters.limit >= page.total} onClick={() => setFilters(current => ({ ...current, offset: current.offset + current.limit }))}>{t('imageLibrary.nextPage', '下一页')}</button>
      </footer>
      {focused && <ImageDetail key={focused.id} item={focused} busy={busy} onClose={() => setFocused(null)}
        onDownload={() => download(focused)} onPackage={() => download(focused, true)} onRedraw={() => redraw(focused)}
        onFreeRedraw={onFreeRedraw ? () => redraw(focused, true) : undefined}
        onPsd={() => void run(async () => { await imageLibraryApi.downloadPsd(focused.id) })}
        onCopyPrompt={() => void run(async () => {
          await navigator.clipboard.writeText(focused.prompt)
          setNotice({ error: false, text: t('imageLibrary.promptCopied', '已复制提示词') })
        })}
        onFavorite={() => void run(async () => {
          const id = focused.id
          const { favorite } = await imageLibraryApi.setFavorite(id, !focused.favorite)
          setFocused(current => current?.id === id ? { ...current, favorite } : current)
          setPage(current => ({ ...current, items: current.items.map(item => item.id === id ? { ...item, favorite } : item) }))
          if (filters.favorites_only) setRevision(value => value + 1)
        })}
        onSaveTags={async values => { await run(async () => {
          const result = await imageLibraryApi.setTags(focused.id, values)
          const updated = { ...focused, tags: result.tags }
          setFocused(updated)
          setPage(current => ({ ...current, items: current.items.map(item => item.id === updated.id ? updated : item) }))
          setRevision(current => current + 1)
          setNotice({ error: false, text: t('imageLibrary.tagsSaved', '标签已保存') })
        }) }} />}
      {deleteTarget && <LibraryDialog title={t('imageLibrary.deleteTagTitle', '删除全局标签')} onClose={() => { if (!busy) setDeleteTarget(null) }}>
        <div className="space-y-4 p-5">
          <h2 className="text-sm font-semibold">{t('imageLibrary.deleteTagTitle', '删除全局标签')}</h2>
          <p className="text-sm text-gray-600">{t('imageLibrary.deleteTagPreview', '将从 {{count}} 张图片移除“{{tag}}”，图片文件会保留。', { count: deleteTarget.count, tag: deleteTarget.tag })}</p>
          <div className="flex justify-end gap-2">
            <button type="button" disabled={busy} className={button} onClick={() => setDeleteTarget(null)}>{t('imageLibrary.cancel', '取消')}</button>
            <button type="button" disabled={busy} className="rounded bg-rose-600 px-3 py-2 text-xs text-white hover:bg-rose-700 disabled:opacity-50" onClick={() => void run(async () => {
              const removed = await imageLibraryApi.deleteTag(deleteTarget.tag)
              const deletedTag = deleteTarget.tag
              setTags(current => current.filter(tag => tag.name !== deletedTag))
              setPage(current => ({ ...current, items: current.items.map(item => ({ ...item, tags: item.tags.filter(tag => tag !== deletedTag) })) }))
              setFocused(current => current ? { ...current, tags: current.tags.filter(tag => tag !== deletedTag) } : null)
              if (filters.tag.includes(deletedTag)) setFilters(current => ({ ...current, tag: current.tag.filter(tag => tag !== deletedTag), offset: 0 }))
              setDeleteTarget(null)
              setNotice({ error: false, text: t('imageLibrary.tagDeleted', '标签已删除，影响 {{count}} 张图片', { count: removed.removed_from }) })
            })}>{t('imageLibrary.confirmDeleteTag', '确认删除标签')}</button>
          </div>
        </div>
      </LibraryDialog>}
    </div>
  )
}
