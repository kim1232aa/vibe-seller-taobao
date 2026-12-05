import { useTranslation } from 'react-i18next'
import { formatTime, recordLabel, reviewLabel, sourceLabel } from './helpers'
import { ImagePreview } from './ImagePreview'
import type { ImageLibraryImage } from './types'

export function LibraryImages({ items, traces, selected, onSelect, onOpen, onDownload, onPackage }: {
  items: ImageLibraryImage[]
  traces: boolean
  selected: Set<string>
  onSelect: (id: string) => void
  onOpen: (item: ImageLibraryImage) => void
  onDownload: (item: ImageLibraryImage) => void
  onPackage: (item: ImageLibraryImage) => void
}) {
  const { t, i18n } = useTranslation()
  const selection = (item: ImageLibraryImage) => (
    <input type="checkbox" checked={selected.has(item.id)} onChange={() => onSelect(item.id)}
      aria-label={t('imageLibrary.selectImage', '选择 {{title}}', { title: recordLabel(item) })}
      className="h-4 w-4 accent-indigo-600" />
  )
  const actionClass = 'rounded border border-gray-200 bg-white px-2 py-1.5 text-xs text-gray-600 hover:border-indigo-300 hover:text-indigo-700'
  if (traces) return (
    <div className="overflow-x-auto rounded-lg border border-gray-200 bg-white">
      <table aria-label={t('imageLibrary.traceRecords', '生成追踪记录')} className="w-full text-left text-xs">
        <thead className="border-b border-gray-200 bg-gray-50 text-gray-500"><tr>
          <th scope="col" className="p-3">{t('imageLibrary.select', '选择')}</th>
          <th scope="col" className="p-3">{t('imageLibrary.image', '图片')}</th>
          <th scope="col" className="p-3">{t('imageLibrary.timeSource', '时间 / 来源')}</th>
          <th scope="col" className="p-3">{t('imageLibrary.modelPrompt', '模型 / 提示词')}</th>
          <th scope="col" className="p-3">{t('imageLibrary.reviewLabel', '审核状态')}</th>
          <th scope="col" className="p-3">{t('imageLibrary.actions', '操作')}</th>
        </tr></thead>
        <tbody className="divide-y divide-gray-100">{items.map(item => <tr key={item.id}>
          <td className="p-3">{selection(item)}</td>
          <td className="w-24 min-w-24 p-2"><button type="button" className="block w-20 rounded bg-gray-100" aria-label={t('imageLibrary.viewImage', '查看 {{title}}', { title: recordLabel(item) })} onClick={() => onOpen(item)}><ImagePreview thumbnail url={item.thumbnail_url} label={recordLabel(item)} /></button></td>
          <td className="min-w-32 p-3"><div>{formatTime(item.created_at, i18n.language)}</div><div className="mt-1 text-gray-500">{sourceLabel(t, item.source)} · {item.store_name || t('imageLibrary.unassigned', '未归属店铺')}</div></td>
          <td className="min-w-56 max-w-md p-3"><div className="break-all font-medium text-gray-900">{item.model || t('imageLibrary.notRecorded', '未记录')}</div><p className="mt-1 line-clamp-3 whitespace-pre-wrap break-words text-gray-500">{item.prompt || t('imageLibrary.noPrompt', '未保存提示词')}</p></td>
          <td className="min-w-28 p-3">{reviewLabel(t, item.review_status)}</td>
          <td className="min-w-40 p-3"><button type="button" className={actionClass} onClick={() => onPackage(item)}>{t('imageLibrary.package', '打包提示词和图片')}</button></td>
        </tr>)}</tbody>
      </table>
    </div>
  )
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5">
      {items.map(item => <article key={item.id} className={`overflow-hidden rounded-lg border bg-white ${selected.has(item.id) ? 'border-indigo-400 ring-1 ring-indigo-200' : 'border-gray-200'}`}>
        <div className="relative bg-gray-100">
          <button type="button" className="block w-full focus-visible:outline-2 focus-visible:outline-indigo-500" aria-label={t('imageLibrary.viewImage', '查看 {{title}}', { title: recordLabel(item) })} onClick={() => onOpen(item)}><ImagePreview thumbnail url={item.thumbnail_url} label={recordLabel(item)} /></button>
          <label className="absolute left-2 top-2 rounded bg-white/95 p-2 shadow-sm">{selection(item)}</label>
          <span className="absolute bottom-2 left-2 rounded bg-white/95 px-2 py-1 text-[11px] text-gray-600">{sourceLabel(t, item.source)}</span>
        </div>
        <div className="space-y-2 p-3 text-xs">
          <h3 className="truncate font-medium text-gray-900" title={recordLabel(item)}>{recordLabel(item)}</h3>
          <div className="flex flex-wrap items-center justify-between gap-1 text-gray-500"><span>{item.store_name || t('imageLibrary.unassigned', '未归属店铺')}</span><span>{reviewLabel(t, item.review_status)}</span></div>
          <time dateTime={item.created_at} className="block text-[11px] text-gray-400">{formatTime(item.created_at, i18n.language)}</time>
          <div className="flex min-h-5 flex-wrap gap-1">{item.tags.map(tag => <span key={tag} className="rounded bg-indigo-50 px-1.5 py-0.5 text-indigo-700">{tag}</span>)}</div>
          <div className="flex flex-wrap gap-2"><button type="button" className={actionClass} onClick={() => onDownload(item)}>{t('imageLibrary.download', '单图下载')}</button><button type="button" className={actionClass} onClick={() => onPackage(item)}>{t('imageLibrary.trace', '生成记录包')}</button></div>
        </div>
      </article>)}
    </div>
  )
}
