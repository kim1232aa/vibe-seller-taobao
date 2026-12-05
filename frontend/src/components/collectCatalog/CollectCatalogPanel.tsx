import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Store } from '../../types'
import { CATALOG_PLATFORMS } from './types'
import { HumanTakeover } from '../collect/HumanTakeover'
import { collectCatalogApi, downloadFile, type RecipeRunResult } from './collectCatalogApi'
import { CoverageSection } from './CoverageSection'
import { MetricsSection } from './MetricsSection'
import { SourcesSection } from './SourcesSection'
import type {
  CatalogPlatform,
  CatalogValidation,
  CoverageImportResult,
  CoveragePlan,
  CoverageRecordsPage,
  CoverageSummary,
} from './types'

const PAGE_SIZE = 50
const VALIDATE_SAMPLE = 50

type TabKey = 'sources' | 'metrics' | 'coverage'

export interface CollectCatalogPanelProps {
  /** Stores available to the report catalog. */
  stores?: Store[]
  /** Currently selected store id, or null for "no store selected". */
  storeId?: string | null
  canTakeOver?: boolean
  className?: string
}

function todayIso(offsetDays: number): string {
  const d = new Date()
  d.setDate(d.getDate() + offsetDays)
  return d.toISOString().slice(0, 10)
}

export function CollectCatalogPanel({
  stores = [],
  storeId = null,
  canTakeOver = true,
  className = '',
}: CollectCatalogPanelProps) {
  const { t } = useTranslation()
  const store = stores.find(s => s.id === storeId) ?? null
  const marketKeys = Object.keys(store?.platform_countries ?? {})
  const markets = (marketKeys.length ? marketKeys : store?.platforms ?? []).map(p => p.trim().toLowerCase())
  const storePlatforms = CATALOG_PLATFORMS.filter(p => markets.includes(p))
  const selected = storePlatforms.length ? store : null
  const selectedId = selected?.id
  const availablePlatforms = selected ? storePlatforms : CATALOG_PLATFORMS

  const [tab, setTab] = useState<TabKey>('sources')
  const [platformChoice, setPlatform] = useState<CatalogPlatform>()
  const platform = platformChoice && availablePlatforms.includes(platformChoice)
    ? platformChoice
    : availablePlatforms[0] ?? 'taobao'
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const [payload, setPayload] = useState<{
    info: Awaited<ReturnType<typeof collectCatalogApi.getCatalog>>['info'] | null
    domains: Awaited<ReturnType<typeof collectCatalogApi.getCatalog>>['domains']
    sources: Awaited<ReturnType<typeof collectCatalogApi.getCatalog>>['sources']
    total: number
    returned: number
    truncated: boolean
    metrics: Awaited<ReturnType<typeof collectCatalogApi.getCatalog>>['metrics']
  }>({
    info: null,
    domains: [],
    sources: [],
    total: 0,
    returned: 0,
    truncated: false,
    metrics: [],
  })

  const [filters, setFilters] = useState({
    domain: '',
    status: '',
    q: '',
    includeUnassigned: false,
  })
  const [offset, setOffset] = useState(0)

  const [coverage, setCoverage] = useState<CoverageSummary | null>(null)
  const [coverageRevision, setCoverageRevision] = useState(0)
  const [lastImport, setLastImport] = useState<CoverageImportResult | null>(null)
  const [importDomain, setImportDomain] = useState('')
  const [plan, setPlan] = useState<CoveragePlan | null>(null)
  const [records, setRecords] = useState<CoverageRecordsPage | null>(null)
  const [range, setRange] = useState({
    start: todayIso(-30),
    end: todayIso(-1),
  })
  const [validation, setValidation] = useState<CatalogValidation | null>(null)
  const [runningRecipe, setRunningRecipe] = useState<string>()
  const [recipeRun, setRecipeRun] = useState<{
    storeId: string
    platform: CatalogPlatform
    result: RecipeRunResult
  }>()
  const visibleRun = recipeRun?.storeId === selected?.id && recipeRun?.platform === platform
    ? recipeRun.result : null

  async function executeRecipe(recipeId: string, productId?: string) {
    if (!selected || runningRecipe) return
    setRunningRecipe(recipeId)
    setRecipeRun(undefined)
    setError('')
    try {
      const result = await collectCatalogApi.execute({
        recipe_id: recipeId,
        store_id: selected.id,
        start: range.start,
        end: range.end,
        human_takeover: canTakeOver,
        ...(productId && { params: { productId } }),
      })
      setRecipeRun({ storeId: selected.id, platform, result })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setRunningRecipe(undefined)
    }
  }

  async function retryRecipe(id: string) {
    if (!recipeRun || !visibleRun || runningRecipe) return
    setRunningRecipe(visibleRun.recipe_id)
    try {
      const result = await collectCatalogApi.retry(id)
      setRecipeRun({ ...recipeRun, result })
    } finally {
      setRunningRecipe(undefined)
    }
  }

  const loadCatalog = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true)
      setError('')
      try {
        const res = await collectCatalogApi.getCatalog({
          platform,
          domain: filters.domain || undefined,
          status: filters.status || undefined,
          q: filters.q || undefined,
          include_unassigned: filters.includeUnassigned,
          limit: PAGE_SIZE,
          offset,
        })
        if (signal?.aborted) return
        setPayload({
          info: res.info,
          domains: res.domains,
          sources: res.sources,
          total: res.total,
          returned: res.returned,
          truncated: res.truncated,
          metrics: res.metrics,
        })
      } catch (e) {
        if (!signal?.aborted) setError(e instanceof Error ? e.message : String(e))
      } finally {
        if (!signal?.aborted) setLoading(false)
      }
    },
    [platform, filters, offset],
  )

  useEffect(() => {
    const ctrl = new AbortController()
    void loadCatalog(ctrl.signal)
    return () => ctrl.abort()
  }, [loadCatalog])

  const loadCoverage = useCallback(
    async (signal?: AbortSignal) => {
      if (!selectedId) {
        setCoverage(null)
        return
      }
      setLoading(true)
      setError('')
      try {
        const res = await collectCatalogApi.getCoverage({
          store_id: selectedId,
          platform,
        })
        if (!signal?.aborted) setCoverage(res)
      } catch (e) {
        if (!signal?.aborted) {
          setCoverage(null)
          setError(e instanceof Error ? e.message : String(e))
        }
      } finally {
        if (!signal?.aborted) setLoading(false)
      }
    },
    [selectedId, platform],
  )

  useEffect(() => {
    const ctrl = new AbortController()
    void loadCoverage(ctrl.signal)
    return () => ctrl.abort()
  }, [loadCoverage, coverageRevision])

  const summary = payload.info?.platforms?.[platform]
  const currentStore = (row: CoverageSummary | CoveragePlan | CoverageRecordsPage | CoverageImportResult | null) =>
    row?.store_id === selectedId && row?.platform === platform

  async function importRecords(domain: string, items: unknown[], recordCoverage: boolean) {
    if (!selectedId || busy) return
    setBusy(true)
    setError('')
    setLastImport(null)
    try {
      const result = await collectCatalogApi.importCoverage({
        store_id: selectedId,
        platform,
        domain,
        items,
        by: 'manual-official-export',
        require_metric_id: true,
        ...(recordCoverage && { coverage_start: range.start, coverage_end: range.end }),
      })
      setLastImport({ ...result, store_id: selectedId, platform })
      if (result.ok) {
        setPlan(null)
        setRecords(null)
        setCoverageRevision(current => current + 1)
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function runPlan(domain: string) {
    if (!selected) return
    setBusy(true)
    setError('')
    try {
      const res = await collectCatalogApi.planCoverage({
        store_id: selected.id,
        platform,
        start: range.start,
        end: range.end,
        domains: domain ? [domain] : coverage?.domains.map(row => row.domain),
      })
      setPlan(res)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function loadRecords(domain: string) {
    if (!selected) return
    setBusy(true)
    setError('')
    try {
      const res = await collectCatalogApi.queryCoverageRecords({
        store_id: selected.id,
        platform,
        domain: domain || undefined,
        limit: 200,
      })
      setRecords(res)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function exportCatalog(format: 'csv' | 'json', encoding: 'utf-8-sig' | 'gb18030') {
    setBusy(true)
    setError('')
    try {
      const url = collectCatalogApi.catalogExportUrl({
        platform,
        domain: filters.domain || undefined,
        status: filters.status || undefined,
        q: filters.q || undefined,
        include_unassigned: filters.includeUnassigned,
        format,
        encoding,
      })
      const ext = format === 'json' ? 'json' : 'csv'
      const encode = format === 'json' ? '' : `-${encoding}`
      await downloadFile(url, `collect-catalog-${platform}${encode}.${ext}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function exportCoverage(format: 'csv' | 'json', encoding: 'utf-8-sig' | 'gb18030', domain: string) {
    if (!selected) return
    setBusy(true)
    setError('')
    try {
      const url = collectCatalogApi.coverageExportUrl({
        store_id: selected.id,
        platform,
        domain: domain || undefined,
        format,
        encoding,
        layout: 'wide',
      })
      const ext = format === 'json' ? 'json' : 'csv'
      const encode = format === 'json' ? '' : `-${encoding}`
      await downloadFile(url, `coverage-${selected.id}${encode}.${ext}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function validateSample() {
    setBusy(true)
    setError('')
    try {
      const items = payload.metrics.slice(0, VALIDATE_SAMPLE)
        .filter(m => m.domain)
        .map(m => ({ metricId: m.metric_id, bizDate: range.end, value: 0 }))
      const res = await collectCatalogApi.validate({
        platform,
        domain: filters.domain || catalogDefaultDomain(payload.domains),
        items,
      })
      setValidation(res)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const tabButton = (key: TabKey, label: string) => (
    <button
      key={key}
      type="button"
      className={
        tab === key
          ? 'rounded-t border border-b-0 border-gray-300 bg-white px-3 py-1 text-xs font-medium text-gray-900'
          : 'rounded-t px-3 py-1 text-xs text-gray-500 hover:text-gray-800'
      }
      onClick={() => setTab(key)}
    >
      {label}
    </button>
  )

  return (
    <section
      className={`space-y-3 text-xs ${className}`}
      aria-label={t('collectCatalog.title')}
    >
      <div className="rounded border border-sky-200 bg-sky-50 px-2.5 py-2 text-sky-900">
        <div className="font-medium">
          {t('collectCatalog.noticeTitle', '只读目录 · 授权经营')}
        </div>
        <p className="mt-0.5">
          {t('collectCatalog.noticeBody')}
        </p>
      </div>

      {!selected && (
        <div className="rounded border border-amber-300 bg-amber-50 px-2.5 py-2 text-amber-900">
          {t('collectCatalog.noAuthorizedStore')}
        </div>
      )}

      {error && (
        <div role="alert" className="rounded border border-rose-300 bg-rose-50 px-2.5 py-2 text-rose-800">
          {error}
        </div>
      )}

      <div className="flex flex-wrap items-end gap-1.5">
        <label className="flex w-32 flex-col gap-0.5">
          <span className="text-[11px] text-gray-500">
            {t('collectCatalog.platform', '平台')}
          </span>
          <select
            className="w-full rounded border border-gray-300 bg-white px-2 py-1 text-xs"
            value={platform}
            onChange={e => {
              setPlatform(e.target.value as CatalogPlatform)
              setImportDomain('')
              setFilters(current => ({ ...current, domain: '' }))
              setOffset(0)
              setValidation(null)
            }}
          >
            {availablePlatforms.map(p => (
              <option key={p} value={p}>
                {t(`collectCatalog.${p}`)}
              </option>
            ))}
          </select>
        </label>
        {selected && (
          <span className="pb-1 text-gray-600">
            {t('collectCatalog.store', '店铺')}：{selected.name}
          </span>
        )}
        <span className="ml-auto pb-1 text-gray-500">
          {summary
            ? t('collectCatalog.summaryLine', '目录 v{{version}} · 指标 {{metrics}} · 来源 {{sources}}', {
                version: payload.info?.version ?? 1,
                metrics: summary.metric_count,
                sources: summary.source_count,
              })
            : ''}
        </span>
      </div>

      <div className="flex gap-2 border-b border-gray-300">
        {tabButton('sources', t('collectCatalog.tabSources', '来源与配方'))}
        {tabButton('metrics', t('collectCatalog.tabMetrics', '指标目录'))}
        {tabButton('coverage', t('collectCatalog.tabCoverage', '店铺台账'))}
      </div>

      {tab === 'sources' && (
        <>
          {visibleRun && (
            <div className="space-y-1">
              <p className="text-gray-600">{t('collectCatalog.runResult', { recipe: visibleRun.recipe_id })}</p>
              <HumanTakeover
                key={visibleRun.takeover_id ?? visibleRun.recipe_id}
                access={visibleRun}
                canTakeOver={canTakeOver}
                disabled={Boolean(runningRecipe)}
                openPage={collectCatalogApi.humanPage}
                retry={retryRecipe}
              />
            </div>
          )}
          <SourcesSection
            key={`${selectedId}/${platform}`}
            platform={platform}
            summary={summary}
            domains={payload.domains}
            sources={payload.sources}
            loading={loading}
            runningRecipe={runningRecipe}
            onExecute={selected ? (id, productId) => void executeRecipe(id, productId) : undefined}
            onImport={selected ? domain => {
              setImportDomain(domain)
              setTab('coverage')
            } : undefined}
          />
        </>
      )}

      {tab === 'metrics' && (
        <>
          <MetricsSection
            payload={{
              platform,
              info: payload.info ?? emptyInfo(),
              domains: payload.domains,
              sources: payload.sources,
              total: payload.total,
              returned: payload.returned,
              offset,
              limit: PAGE_SIZE,
              truncated: payload.truncated,
              metrics: payload.metrics,
            }}
            domains={payload.domains}
            loading={loading}
            filters={filters}
            page={{ limit: PAGE_SIZE, offset }}
            onFiltersChange={next => {
              setFilters(cur => ({ ...cur, ...next }))
              setOffset(0)
            }}
            onPageChange={setOffset}
            onExport={(format, encoding) => void exportCatalog(format, encoding)}
          />
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              className="rounded border border-gray-300 bg-white px-2.5 py-1 text-xs hover:bg-gray-50 disabled:opacity-50"
              disabled={busy}
              onClick={() => void validateSample()}
            >
              {t('collectCatalog.validateSample', '抽样校验前 50 项指标')}
            </button>
            {validation && (
              <span
                role="status"
                className={
                  validation.ok
                    ? 'rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800'
                    : 'rounded bg-amber-100 px-1.5 py-0.5 text-amber-800'
                }
              >
                {t('collectCatalog.validateResult', '校验：{{valid}}/{{total}} 通过，未知指标 {{unknown}} 项', {
                  valid: validation.valid_count,
                  total: validation.total,
                  unknown: validation.unknown_metric_ids.length,
                })}
              </span>
            )}
          </div>
        </>
      )}

      {tab === 'coverage' && (
        <CoverageSection
          key={`${selectedId}/${platform}`}
          summary={currentStore(coverage) ? coverage : null}
          plan={currentStore(plan) ? plan : null}
          records={currentStore(records) ? records : null}
          lastImport={currentStore(lastImport) ? lastImport : null}
          initialImportDomain={importDomain}
          onImport={platform === 'pdd' ? (domain, items, recordCoverage) => void importRecords(domain, items, recordCoverage) : undefined}
          busy={busy}
          loading={loading}
          range={range}
          onRangeChange={next => setRange(cur => ({ ...cur, ...next }))}
          onPlan={domain => void runPlan(domain)}
          onLoadRecords={domain => void loadRecords(domain)}
          onExport={(format, encoding, domain) => void exportCoverage(format, encoding, domain)}
        />
      )}

    </section>
  )
}

function catalogDefaultDomain(
  domains: Array<{ id: string; allowed_for_collection: boolean }>,
): string {
  const hit = domains.find(d => d.allowed_for_collection)
  return hit ? hit.id : '经营总览'
}

function emptyInfo() {
  return {
    ready: false,
    version: 1,
    note: '',
    total_metrics: 0,
    platforms: {},
  }
}
