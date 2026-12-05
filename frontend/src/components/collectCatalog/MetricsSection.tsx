// Metrics: browse the catalog definitions for one platform, filter by domain
// and truthful source status, and export exactly what is on screen.
import { useTranslation } from 'react-i18next'
import type { CatalogDomain, CatalogMetric, CatalogPayload } from './types'

const fieldClass =
  'w-full rounded border border-gray-300 bg-white px-2 py-1 text-xs'
const buttonClass =
  'rounded border border-gray-300 bg-white px-2.5 py-1 text-xs hover:bg-gray-50 disabled:opacity-50'

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'verified', label: '已校准可用' },
  { value: 'unverified', label: '未校准（可试跑）' },
  { value: 'missing_upstream_recipe', label: '上游缺配方（闭源）' },
  { value: 'manual_only', label: '仅人工导入' },
  { value: 'unassigned_metadata', label: '未分域/无来源元数据' },
]

export interface MetricsSectionProps {
  payload: CatalogPayload
  domains: CatalogDomain[]
  loading: boolean
  filters: {
    domain: string
    status: string
    q: string
    includeUnassigned: boolean
  }
  page: { limit: number; offset: number }
  onFiltersChange: (next: Partial<MetricsSectionProps['filters']>) => void
  onPageChange: (offset: number) => void
  onExport: (format: 'csv' | 'json', encoding: 'utf-8-sig' | 'gb18030') => void
}

export function MetricsSection({
  payload,
  domains,
  loading,
  filters,
  page,
  onFiltersChange,
  onPageChange,
  onExport,
}: MetricsSectionProps) {
  const { t } = useTranslation()
  const total = payload.total
  const shownFrom = total === 0 ? 0 : page.offset + 1
  const shownTo = page.offset + payload.returned
  const canPrev = page.offset > 0
  const canNext = shownTo < total

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-end gap-1.5">
        <label className="flex w-40 flex-col gap-0.5">
          <span className="text-[11px] text-gray-500">
            {t('collectCatalog.filterDomain', '采集域')}
          </span>
          <select
            className={fieldClass}
            value={filters.domain}
            onChange={e => onFiltersChange({ domain: e.target.value })}
          >
            <option value="">{t('collectCatalog.allDomains', '全部采集域')}</option>
            {domains
              .filter(d => d.allowed_for_collection)
              .map(d => (
                <option key={d.id} value={d.id}>
                  {d.label || d.id}（{d.metric_count}）
                </option>
              ))}
          </select>
        </label>
        <label className="flex w-44 flex-col gap-0.5">
          <span className="text-[11px] text-gray-500">
            {t('collectCatalog.filterStatus', '真实状态')}
          </span>
          <select
            className={fieldClass}
            value={filters.status}
            onChange={e => onFiltersChange({ status: e.target.value })}
          >
            {STATUS_OPTIONS.map(opt => (
              <option key={opt.value} value={opt.value}>
                {t(`collectCatalog.status.${opt.value || 'all'}`, opt.label)}
              </option>
            ))}
          </select>
        </label>
        <label className="flex min-w-[12rem] flex-1 flex-col gap-0.5">
          <span className="text-[11px] text-gray-500">
            {t('collectCatalog.filterQuery', '搜索指标 / 来源 / 配方')}
          </span>
          <input
            className={fieldClass}
            value={filters.q}
            placeholder={t('collectCatalog.searchPlaceholder', '例如：支付金额、rpa_tb_')}
            onChange={e => onFiltersChange({ q: e.target.value })}
          />
        </label>
        <label className="flex items-center gap-1 pb-1 text-xs text-gray-600">
          <input
            type="checkbox"
            checked={filters.includeUnassigned}
            onChange={e => onFiltersChange({ includeUnassigned: e.target.checked })}
          />
          {t('collectCatalog.includeUnassigned', '含未分域指标')}
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-xs text-gray-600">
          {t('collectCatalog.pageSummary', '共 {{total}} 项，当前显示 {{from}}–{{to}}', {
            total,
            from: shownFrom,
            to: shownTo,
          })}
          {payload.truncated && (
            <span className="ml-1.5 text-amber-700">
              {t('collectCatalog.truncated', '结果已截断')}
            </span>
          )}
        </span>
        <span className="ml-auto flex flex-wrap gap-1.5">
          <button
            type="button"
            className={buttonClass}
            disabled={!canPrev || loading}
            onClick={() => onPageChange(Math.max(0, page.offset - page.limit))}
          >
            {t('collectCatalog.prevPage', '上一页')}
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={!canNext || loading}
            onClick={() => onPageChange(page.offset + page.limit)}
          >
            {t('collectCatalog.nextPage', '下一页')}
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={loading}
            onClick={() => onExport('csv', 'utf-8-sig')}
          >
            {t('collectCatalog.exportCsv', '导出 CSV（UTF-8 BOM）')}
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={loading}
            onClick={() => onExport('csv', 'gb18030')}
          >
            {t('collectCatalog.exportCsvGb', '导出 CSV（GB18030）')}
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={loading}
            onClick={() => onExport('json', 'utf-8-sig')}
          >
            {t('collectCatalog.exportJson', '导出 JSON')}
          </button>
        </span>
      </div>

      <div className="overflow-x-auto rounded border border-gray-200 bg-white">
        <table className="w-full text-left text-xs">
          <caption className="sr-only">
            {t('collectCatalog.metricsCaption', '指标目录与来源校准状态')}
          </caption>
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th scope="col" className="p-2">{t('collectCatalog.colMetricId', '指标 ID')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colMetricName', '指标名称')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colDomain', '采集域')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colMeasure', '度量')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colFields', '所需字段')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colRecipe', '配方')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colStatus', '真实状态')}</th>
            </tr>
          </thead>
          <tbody>
            {payload.metrics.map(row => (
              <MetricRow key={row.metric_id} row={row} />
            ))}
            {payload.metrics.length === 0 && (
              <tr>
                <td colSpan={7} className="p-3 text-center text-gray-500">
                  {t('collectCatalog.noMetrics', '没有匹配的指标')}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function MetricRow({ row }: { row: CatalogMetric }) {
  const { t } = useTranslation()
  return (
    <tr className="border-t border-gray-100 align-top">
      <td className="p-2">
        <code className="text-[11px] text-gray-700">{row.metric_id}</code>
      </td>
      <td className="p-2">{row.name || '—'}</td>
      <td className="p-2 text-gray-600">{row.domain || '—'}</td>
      <td className="p-2 text-gray-500">
        {row.measure || '—'}
        {row.time ? ` · ${row.time}` : ''}
      </td>
      <td className="p-2 text-gray-500">
        {row.fields.length ? row.fields.join(', ') : '—'}
      </td>
      <td className="p-2">
        {row.recipe_id ? (
          <code className="text-[11px] text-gray-700">{row.recipe_id}</code>
        ) : (
          <span className="text-gray-400">
            {t('collectCatalog.noRecipe', '无本地配方')}
          </span>
        )}
      </td>
      <td className="p-2">
        <span
          className={
            row.source_status === 'verified'
              ? 'rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800'
              : row.source_status === 'missing_upstream_recipe'
                ? 'rounded bg-rose-100 px-1.5 py-0.5 text-rose-800'
                : row.source_status === 'unverified'
                  ? 'rounded bg-amber-100 px-1.5 py-0.5 text-amber-800'
                  : 'rounded bg-gray-100 px-1.5 py-0.5 text-gray-600'
          }
        >
          {row.status_label}
        </span>
      </td>
    </tr>
  )
}
