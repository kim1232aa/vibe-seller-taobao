import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import { reviewLabel, sourceLabel } from './helpers'
import type { ImageLibraryFilters, ImageSource, LibraryPage, LibraryTag, ReviewStatus } from './types'

const field = 'rounded border border-gray-300 bg-white px-2 py-2 text-xs text-gray-700 focus:border-indigo-500 focus:outline-indigo-500'

export function LibraryFilters({ filters, stores, tags, busy, onChange, onSearch, onDeleteTag }: {
  filters: ImageLibraryFilters
  stores: LibraryPage['stores']
  tags: LibraryTag[]
  busy: boolean
  onChange: (change: Partial<ImageLibraryFilters>) => void
  onSearch: () => void
  onDeleteTag: (name: string) => void
}) {
  const { t } = useTranslation()
  const prefix = useId()
  return (
    <div className="space-y-3 border-b border-gray-200 bg-white px-4 py-3">
      <form className="flex flex-wrap items-end gap-3" onSubmit={event => { event.preventDefault(); onSearch() }}>
        <label htmlFor={`${prefix}-store`} className="grid gap-1 text-xs text-gray-500">{t('imageLibrary.store', '店铺')}
          <select id={`${prefix}-store`} value={filters.store_id} className={field} onChange={event => onChange({ store_id: event.target.value })}>
            <option value="">{t('imageLibrary.allStores', '全部店铺')}</option>
            {stores.map(store => <option key={store.id} value={store.id}>{store.name || t('imageLibrary.unassigned', '未归属店铺')} ({store.count})</option>)}
          </select>
        </label>
        <label htmlFor={`${prefix}-source`} className="grid gap-1 text-xs text-gray-500">{t('imageLibrary.sourceLabel', '来源')}
          <select id={`${prefix}-source`} value={filters.source} className={field} onChange={event => onChange({ source: event.target.value as ImageSource | '' })}>
            <option value="">{t('imageLibrary.allSources', '全部来源')}</option>
            {(['main34', 'material', 'buyershow', 'free_studio', 'imported'] as const).map(source => <option key={source} value={source}>{sourceLabel(t, source)}</option>)}
          </select>
        </label>
        <label htmlFor={`${prefix}-review`} className="grid gap-1 text-xs text-gray-500">{t('imageLibrary.reviewLabel', '审核状态')}
          <select id={`${prefix}-review`} value={filters.review_status} className={field} onChange={event => onChange({ review_status: event.target.value as ReviewStatus | '' })}>
            <option value="">{t('imageLibrary.allReviews', '全部审核状态')}</option>
            {(['unreviewed', 'pending_human', 'approved', 'ai_rejected', 'human_rejected'] as const).map(review => <option key={review} value={review}>{reviewLabel(t, review)}</option>)}
          </select>
        </label>
        <label htmlFor={`${prefix}-start`} className="grid gap-1 text-xs text-gray-500">{t('imageLibrary.startDate', '开始日期')}
          <input id={`${prefix}-start`} type="date" className={field} value={filters.start_date} max={filters.end_date || undefined} onChange={event => onChange({ start_date: event.target.value })} />
        </label>
        <label htmlFor={`${prefix}-end`} className="grid gap-1 text-xs text-gray-500">{t('imageLibrary.endDate', '结束日期')}
          <input id={`${prefix}-end`} type="date" className={field} value={filters.end_date} min={filters.start_date || undefined} onChange={event => onChange({ end_date: event.target.value })} />
        </label>
        <label htmlFor={`${prefix}-query`} className="grid min-w-40 flex-1 gap-1 text-xs text-gray-500">{t('imageLibrary.search', '搜索')}
          <input id={`${prefix}-query`} type="search" className={field} value={filters.q} onChange={event => onChange({ q: event.target.value })} placeholder={t('imageLibrary.searchPlaceholder', '商品、模型、提示词')} />
        </label>
        <label className="flex items-center gap-2 self-center text-xs">
          <input type="checkbox" checked={!!filters.prompt_only} onChange={event => onChange({ prompt_only: event.target.checked })} />
          {t('imageLibrary.promptOnly', '仅检索提示词')}
        </label>
        <label className="flex items-center gap-2 self-center text-xs">
          <input type="checkbox" checked={!!filters.favorites_only} onChange={event => onChange({ favorites_only: event.target.checked })} />
          {t('imageLibrary.favoritesOnly', '仅我的收藏')}
        </label>
        <button type="submit" disabled={busy} className="rounded border border-gray-300 px-3 py-2 text-xs text-gray-700 hover:bg-gray-50 disabled:opacity-50">{t('imageLibrary.refresh', '刷新')}</button>
      </form>
      <div aria-label={t('imageLibrary.globalTags', '全局标签筛选')} className="flex min-h-7 flex-wrap items-center gap-2 text-xs">
        <span className="text-gray-500">{t('imageLibrary.tags', '标签')}:</span>
        {tags.map(tag => <span key={tag.name} className={`inline-flex items-center rounded-full border ${filters.tag.includes(tag.name) ? 'border-indigo-300 bg-indigo-50 text-indigo-700' : 'border-gray-200 bg-gray-50 text-gray-600'}`}>
          <button type="button" aria-pressed={filters.tag.includes(tag.name)} aria-label={t('imageLibrary.filterTag', '筛选标签 {{tag}}', { tag: tag.name })}
            className="rounded-l-full px-3 py-1.5 hover:bg-indigo-100" onClick={() => onChange({ tag: filters.tag.includes(tag.name) ? filters.tag.filter(name => name !== tag.name) : [...filters.tag, tag.name] })}>
            {tag.name} <span className="tabular-nums text-gray-500">{tag.count}</span>
          </button>
          <button type="button" disabled={busy} aria-label={t('imageLibrary.deleteGlobalTag', '删除全局标签 {{tag}}', { tag: tag.name })}
            className="rounded-r-full border-l border-gray-200 px-2 py-1.5 text-gray-400 hover:bg-rose-50 hover:text-rose-700 disabled:opacity-50" onClick={() => onDeleteTag(tag.name)}>×</button>
        </span>)}
        {filters.tag.length > 0 && <button type="button" className="px-2 py-1 text-indigo-600" onClick={() => onChange({ tag: [] })}>{t('imageLibrary.clearTags', '清空标签筛选')}</button>}
        {tags.length === 0 && <span className="text-gray-400">{t('imageLibrary.noTags', '打开图片详情即可添加标签')}</span>}
      </div>
    </div>
  )
}
