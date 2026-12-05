// Coverage: per-store ledger view — which days each domain already has, the
// missing gaps, and record export. All reads happen on the server; nothing
// here touches a store unless an authorized store id is supplied.
import { useId, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type {
  CoverageImportResult,
  CoveragePlan,
  CoverageRecordsPage,
  CoverageSummary,
} from './types'

const fieldClass =
  'w-full rounded border border-gray-300 bg-white px-2 py-1 text-xs'
const buttonClass =
  'rounded border border-gray-300 bg-white px-2.5 py-1 text-xs hover:bg-gray-50 disabled:opacity-50'
const primaryClass =
  'rounded bg-slate-800 px-2.5 py-1 text-xs text-white hover:bg-slate-700 disabled:opacity-50'

export interface CoverageSectionProps {
  summary: CoverageSummary | null
  plan: CoveragePlan | null
  records: CoverageRecordsPage | null
  lastImport: CoverageImportResult | null
  busy: boolean
  loading: boolean
  range: { start: string; end: string }
  onRangeChange: (next: Partial<{ start: string; end: string }>) => void
  onPlan: (domain: string) => void
  onLoadRecords: (domain: string) => void
  initialImportDomain: string
  onImport?: (domain: string, items: unknown[], recordCoverage: boolean) => void
  onExport: (format: 'csv' | 'json', encoding: 'utf-8-sig' | 'gb18030', domain: string) => void
}

export function CoverageSection({
  summary,
  plan,
  records,
  lastImport,
  busy,
  loading,
  range,
  onRangeChange,
  onPlan,
  onLoadRecords,
  initialImportDomain,
  onImport,
  onExport,
}: CoverageSectionProps) {
  const { t } = useTranslation()
  const [domain, setDomain] = useState('')

  if (loading && !summary) {
    return (
      <p role="status" className="p-4 text-sm text-gray-500">
        {t('collectCatalog.coverageLoading', '正在读取店铺覆盖台账…')}
      </p>
    )
  }
  if (!summary) {
    return (
      <p className="p-4 text-sm text-gray-500">
        {t('collectCatalog.coverageNoStore')}
      </p>
    )
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-1.5">
        <label className="flex w-36 flex-col gap-0.5">
          <span className="text-[11px] text-gray-500">
            {t('collectCatalog.coverageStart', '开始日期')}
          </span>
          <input
            className={fieldClass}
            type="date"
            value={range.start}
            onChange={e => onRangeChange({ start: e.target.value })}
          />
        </label>
        <label className="flex w-36 flex-col gap-0.5">
          <span className="text-[11px] text-gray-500">
            {t('collectCatalog.coverageEnd', '结束日期')}
          </span>
          <input
            className={fieldClass}
            type="date"
            value={range.end}
            onChange={e => onRangeChange({ end: e.target.value })}
          />
        </label>
        <label className="flex w-40 flex-col gap-0.5">
          <span className="text-[11px] text-gray-500">
            {t('collectCatalog.filterDomain', '采集域')}
          </span>
          <select
            className={fieldClass}
            value={domain}
            onChange={e => setDomain(e.target.value)}
          >
            <option value="">{t('collectCatalog.allDomains', '全部采集域')}</option>
            {summary.domains.map(d => (
              <option key={d.domain} value={d.domain}>
                {d.domain}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className={primaryClass}
          disabled={busy || !range.start || !range.end}
          onClick={() => onPlan(domain)}
        >
          {t('collectCatalog.planGaps', '计算缺口')}
        </button>
        <button
          type="button"
          className={buttonClass}
          disabled={busy}
          onClick={() => onLoadRecords(domain)}
        >
          {t('collectCatalog.loadRecords', '读取记录')}
        </button>
        <button
          type="button"
          className={buttonClass}
          disabled={busy}
          onClick={() => onExport('csv', 'utf-8-sig', domain)}
        >
          {t('collectCatalog.exportCsv', '导出 CSV（UTF-8 BOM）')}
        </button>
        <button
          type="button"
          className={buttonClass}
          disabled={busy}
          onClick={() => onExport('csv', 'gb18030', domain)}
        >
          {t('collectCatalog.exportCsvGb', '导出 CSV（GB18030）')}
        </button>
        <button
          type="button"
          className={buttonClass}
          disabled={busy}
          onClick={() => onExport('json', 'utf-8-sig', domain)}
        >
          {t('collectCatalog.exportJson', '导出 JSON')}
        </button>
      </div>

      <div className="rounded border border-gray-200 bg-white">
        <div className="flex flex-wrap items-center gap-2 border-b border-gray-100 px-2.5 py-1.5 text-xs text-gray-600">
          <span className="font-medium text-gray-800">
            {summary.store_name || summary.store_id}
          </span>
          <span>{summary.platform}</span>
          <span>
            {t('collectCatalog.totalRecords', '记录数')}：{summary.total_records}
          </span>
          <span className="text-gray-400">
            {t('collectCatalog.updatedAt', '最近更新')}：
            {summary.updated_at || '—'}
          </span>
        </div>
        <table className="w-full text-left text-xs">
          <caption className="sr-only">
            {t('collectCatalog.coverageCaption', '各采集域已覆盖区间与记录数')}
          </caption>
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th scope="col" className="p-2">{t('collectCatalog.colDomain', '采集域')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colCoveredDays', '已覆盖天数')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colRanges', '已覆盖区间')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colRecordCount', '记录数')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colCatalogMetrics', '目录指标数')}</th>
            </tr>
          </thead>
          <tbody>
            {summary.domains.map(row => (
              <tr key={row.domain} className="border-t border-gray-100">
                <td className="p-2">{row.domain}</td>
                <td className="p-2">{row.covered_days}</td>
                <td className="p-2 text-gray-500">
                  {row.ranges.length
                    ? row.ranges.map(r => `${r.start}~${r.end}`).join('，')
                    : t('collectCatalog.noCoverage', '未覆盖')}
                </td>
                <td className="p-2">{row.record_count}</td>
                <td className="p-2 text-gray-500">
                  {row.catalog_metric_count}
                  {row.verified_recipe_count > 0 && (
                    <span className="ml-1 text-emerald-700">
                      · {row.verified_recipe_count}
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {plan && (
        <div className="rounded border border-gray-200 bg-white p-2.5">
          <div className="mb-1 flex flex-wrap items-center gap-1.5 text-xs">
            <span className="font-medium text-gray-800">
              {t('collectCatalog.planTitle', '缺口计划')}
            </span>
            <span
              className={
                plan.status === 'COLLECTION_REQUIRED'
                  ? 'rounded bg-amber-100 px-1.5 py-0.5 text-amber-800'
                  : 'rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800'
              }
            >
              {plan.status}
            </span>
            <span className="text-gray-500">
              {plan.requested.start} ~ {plan.requested.end}（{plan.requested.days}
              {t('collectCatalog.daysUnit', ' 天')}）
            </span>
          </div>
          {plan.awaitCollect.length === 0 ? (
            <p className="text-xs text-gray-500">
              {t('collectCatalog.planEmpty', '所选区间已全部覆盖，无需再采')}
            </p>
          ) : (
            <ul className="space-y-1 text-xs">
              {plan.awaitCollect.map(gap => (
                <li key={gap.domain} className="rounded border border-amber-200 bg-amber-50 px-2 py-1">
                  <span className="font-medium text-amber-900">{gap.domain}</span>
                  <span className="ml-1.5 text-amber-800">
                    {t('collectCatalog.gapDays', '缺 {{days}} 天', {
                      days: gap.missingDays,
                    })}
                  </span>
                  <div className="text-amber-700">
                    {gap.missing.map(r => `${r.start}~${r.end}`).join('，')}
                  </div>
                  <div className="text-gray-500">
                    {t('collectCatalog.gapMeta', '目录 {{metrics}} 项指标 / {{recipes}} 个配方（已校准 {{verified}}）', {
                      metrics: gap.metricCount,
                      recipes: gap.recipeCount,
                      verified: gap.verifiedRecipeCount,
                    })}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {onImport && (
        <ManualImportForm
          domains={summary.domains}
          initialDomain={initialImportDomain}
          range={range}
          busy={busy}
          onImport={onImport}
        />
      )}

      {lastImport && (
        <div
          role="status"
          className={
            lastImport.ok
              ? 'rounded border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-xs text-emerald-900'
              : 'rounded border border-rose-200 bg-rose-50 px-2.5 py-2 text-xs text-rose-900'
          }
        >
          <div className="font-medium">
            {lastImport.ok
              ? t('collectCatalog.importOk', '导入完成')
              : t('collectCatalog.importFailed', '导入被拒绝')}
            <span className="ml-1.5 font-normal text-gray-600">
              {lastImport.batchId}
            </span>
          </div>
          <div className="mt-0.5">
            {t('collectCatalog.importCounts', '新增 {{imported}} · 重复 {{duplicates}} · 拒绝 {{rejected}}', {
              imported: lastImport.imported,
              duplicates: lastImport.duplicates,
              rejected: lastImport.rejected.length,
            })}
            {lastImport.coverageRecorded
              ? ` · ${t('collectCatalog.coverageRecorded', '已记覆盖区间')}`
              : ''}
          </div>
          {lastImport.error && <div className="mt-0.5">{lastImport.error}</div>}
          {lastImport.rejected.length > 0 && (
            <ul className="mt-1 list-disc pl-4">
              {lastImport.rejected.slice(0, 5).map(row => (
                <li key={row.index}>
                  #{row.index} {row.code ? `[${row.code}] ` : ''}
                  {row.reason}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {records && (
        <div className="rounded border border-gray-200 bg-white">
          <div className="border-b border-gray-100 px-2.5 py-1.5 text-xs text-gray-600">
            {t('collectCatalog.recordsTitle', '台账记录')}：{records.returned} /{' '}
            {records.count}
            {records.truncated && (
              <span className="ml-1.5 text-amber-700">
                {t('collectCatalog.truncated', '结果已截断')}
              </span>
            )}
          </div>
          <div className="max-h-72 overflow-auto">
            <table className="w-full text-left text-xs">
              <caption className="sr-only">
                {t('collectCatalog.recordsCaption', '店铺台账记录明细')}
              </caption>
              <thead className="bg-gray-50 text-gray-600">
                <tr>
                  <th scope="col" className="p-2">{t('collectCatalog.colDate', '日期')}</th>
                  <th scope="col" className="p-2">{t('collectCatalog.colDomain', '采集域')}</th>
                  <th scope="col" className="p-2">{t('collectCatalog.colProduct', '商品ID')}</th>
                  <th scope="col" className="p-2">{t('collectCatalog.colMetric', '指标')}</th>
                  <th scope="col" className="p-2">{t('collectCatalog.colValue', '数值')}</th>
                  <th scope="col" className="p-2">{t('collectCatalog.colMetricId', '指标 ID')}</th>
                </tr>
              </thead>
              <tbody>
                {records.rows.map(row => (
                  <tr key={`${row.metricId}-${row.bizDate}-${row.productId}-${row.metric}`} className="border-t border-gray-100">
                    <td className="p-2">{row.bizDate}</td>
                    <td className="p-2">{row.domain}</td>
                    <td className="p-2 text-gray-500">{row.productId || '—'}</td>
                    <td className="p-2">
                      {row.values
                        ? Object.keys(row.values).slice(0, 3).join(', ')
                        : row.metric}
                    </td>
                    <td className="p-2">
                      {row.values
                        ? Object.values(row.values).slice(0, 3).join(', ')
                        : row.value}
                    </td>
                    <td className="p-2 text-gray-500">{row.metricId || '—'}</td>
                  </tr>
                ))}
                {records.rows.length === 0 && (
                  <tr>
                    <td colSpan={6} className="p-3 text-center text-gray-500">
                      {t('collectCatalog.noRecords', '暂无记录')}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

const protectedText = /[\uE000-\uF8FF]|\[\?U\+/i

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isFiniteNumber(value: unknown): boolean {
  return typeof value === 'number' && Number.isFinite(value)
}

function ManualImportForm({ domains, initialDomain, range, busy, onImport }: {
  domains: CoverageSummary['domains']
  initialDomain: string
  range: CoverageSectionProps['range']
  busy: boolean
  onImport: NonNullable<CoverageSectionProps['onImport']>
}) {
  const { t } = useTranslation()
  const id = useId()
  const editor = useRef<HTMLTextAreaElement>(null)
  const [domain, setDomain] = useState(initialDomain)
  const [text, setText] = useState('')
  const [recordCoverage, setRecordCoverage] = useState(false)
  const [error, setError] = useState('')
  const target = domains.some(row => row.domain === domain) ? domain : domains[0]?.domain ?? ''

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!target || busy) return
    if (recordCoverage && (!range.start || !range.end || range.start > range.end)) {
      setError('collectCatalog.importInvalidRange')
      return
    }
    function invalid(key: string) {
      setError(key)
      editor.current?.focus()
    }
    let items: unknown
    try {
      items = text.trim() ? JSON.parse(text) : []
    } catch {
      invalid('collectCatalog.importInvalidJson')
      return
    }
    if (!Array.isArray(items) || !items.every(isRecord)) {
      invalid('collectCatalog.importInvalidJson')
      return
    }
    if (protectedText.test(JSON.stringify(items))) {
      invalid('collectCatalog.importProtected')
      return
    }
    if (items.some(({ metricId }) => typeof metricId !== 'string' || !metricId.trim())) {
      invalid('collectCatalog.importMissingMetricId')
      return
    }
    if (items.some(({ value, values }) =>
      (value != null && !isFiniteNumber(value)) ||
      (values != null && (!isRecord(values) || !Object.keys(values).length || !Object.values(values).every(isFiniteNumber))),
    )) {
      invalid('collectCatalog.importInvalidNumber')
      return
    }
    if (items.length === 0 && !recordCoverage) {
      invalid('collectCatalog.importEmpty')
      return
    }
    setError('')
    onImport(target, items, recordCoverage)
  }

  return (
    <form aria-labelledby={`${id}-heading`} onSubmit={submit} method="post" className="space-y-2 rounded border border-gray-200 bg-white p-3">
      <h3 id={`${id}-heading`} className="font-medium text-gray-800">{t('collectCatalog.manualImport')}</h3>
      <label className="flex w-full max-w-64 flex-col gap-1">
        {t('collectCatalog.importDomain')}
        <select className={fieldClass} name="domain" value={target} disabled={busy} onChange={e => setDomain(e.target.value)}>
          {domains.map(row => <option key={row.domain} value={row.domain}>{row.domain}</option>)}
        </select>
      </label>
      <p id={`${id}-hint`} className="text-gray-600">{t('collectCatalog.importHelp')}</p>
      <label htmlFor={`${id}-records`} className="block">{t('collectCatalog.importJson')}</label>
      <textarea
        id={`${id}-records`}
        ref={editor}
        name="items"
        rows={5}
        className={`${fieldClass} font-mono`}
        spellCheck={false}
        value={text}
        disabled={busy}
        aria-invalid={Boolean(error && error !== 'collectCatalog.importInvalidRange')}
        aria-describedby={`${id}-hint${error ? ` ${id}-error` : ''}`}
        onChange={event => { setText(event.target.value); setError('') }}
      />
      <label className="flex items-center gap-2">
        <input type="checkbox" name="recordCoverage" checked={recordCoverage} disabled={busy} onChange={event => {
          setRecordCoverage(event.target.checked)
          setError('')
        }} />
        {t('collectCatalog.importRecordRange', range)}
      </label>
      {error && <p id={`${id}-error`} role="alert" className="text-rose-800">{t(error)}</p>}
      <button type="submit" className={primaryClass} disabled={busy || !target}>{t('collectCatalog.importSubmit')}</button>
    </form>
  )
}
