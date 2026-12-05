// Sources & recipes: what the upstream catalog lists, and whether the local
// tree actually carries a calibrated recipe for it. Truthful by construction —
// a missing upstream recipe stays visible as missing, never hidden.
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { CatalogDomain, CatalogPlatformSummary, CatalogSource } from './types'

const STATUS_CLASS: Record<string, string> = {
  verified: 'bg-emerald-100 text-emerald-800',
  unverified: 'bg-amber-100 text-amber-800',
  missing_upstream_recipe: 'bg-rose-100 text-rose-800',
  manual_only: 'bg-slate-100 text-slate-700',
  unassigned_metadata: 'bg-gray-100 text-gray-600',
}

export interface SourcesSectionProps {
  platform: string
  summary?: CatalogPlatformSummary
  domains: CatalogDomain[]
  sources: CatalogSource[]
  loading: boolean
  runningRecipe?: string
  onExecute?: (recipeId: string, productId?: string) => void
  onImport?: (domain: string) => void
}

export function SourcesSection({
  platform,
  summary,
  domains,
  sources,
  loading,
  runningRecipe,
  onExecute,
  onImport,
}: SourcesSectionProps) {
  const { t } = useTranslation()
  if (loading) {
    return (
      <p role="status" className="p-4 text-sm text-gray-500">
        {t('collectCatalog.loading', '正在读取采集目录…')}
      </p>
    )
  }

  const counts = summary?.source_status_counts || {}
  const upstream = sources.filter(s => s.origin === 'upstream_catalog')
  const localOnly = sources.filter(s => s.origin !== 'upstream_catalog')
  const manualSource = (source: CatalogSource) =>
    source.status === 'missing_upstream_recipe' || source.status === 'manual_only'

  return (
    <div className="space-y-3" aria-busy={Boolean(runningRecipe)}>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat
          label={t('collectCatalog.statMetrics', '指标总数')}
          value={summary?.metric_count ?? 0}
        />
        <Stat
          label={t('collectCatalog.statSources', '来源总数')}
          value={summary?.source_count ?? 0}
        />
        <Stat
          label={t('collectCatalog.statVerifiedRecipes', '已校准配方')}
          value={summary?.verified_recipe_count ?? 0}
        />
        <Stat
          label={t('collectCatalog.statUnverifiedRecipes', '未校准配方')}
          value={summary?.unverified_recipe_count ?? 0}
        />
      </div>

      <div className="flex flex-wrap gap-1.5 text-xs">
        <Badge status="verified" label={`${t('collectCatalog.verified', '已校准')} ${counts.verified ?? 0}`} />
        <Badge status="unverified" label={`${t('collectCatalog.unverified', '未校准')} ${counts.unverified ?? 0}`} />
        <Badge
          status="missing_upstream_recipe"
          label={`${t('collectCatalog.missingRecipe', '上游缺配方')} ${counts.missing_upstream_recipe ?? 0}`}
        />
        <Badge status="manual_only" label={`${t('collectCatalog.manualOnly', '仅人工导入')} ${counts.manual_only ?? 0}`} />
      </div>

      <div className="overflow-x-auto rounded border border-gray-200 bg-white">
        <table className="w-full text-left text-xs">
          <caption className="sr-only">
            {t('collectCatalog.domainsCaption', '采集域与配方覆盖情况')}
          </caption>
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th scope="col" className="p-2">{t('collectCatalog.colDomain', '采集域')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colMetrics', '指标数')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colVerifiedMetrics', '可校准指标')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colMissingMetrics', '缺配方指标')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colRecipes', '配方（已校准/未校准）')}</th>
            </tr>
          </thead>
          <tbody>
            {domains.map(row => (
              <tr key={row.id} className="border-t border-gray-100">
                <td className="p-2">
                  {row.label || row.id}
                  {!row.allowed_for_collection && (
                    <span className="ml-1.5 rounded bg-gray-100 px-1 text-gray-500">
                      {t('collectCatalog.excluded', '不可采集')}
                    </span>
                  )}
                </td>
                <td className="p-2">{row.metric_count}</td>
                <td className="p-2">{row.verified_metric_count}</td>
                <td className="p-2 text-amber-700">{row.missing_recipe_metric_count}</td>
                <td className="p-2">
                  {row.verified_recipe_count} / {row.unverified_recipe_count}
                  {platform === 'pdd' && row.allowed_for_collection && (
                    row.missing_recipe_metric_count > 0 || row.verified_recipe_count === 0
                  ) && (
                    <span className="ms-2 text-amber-800">{t('collectCatalog.manualCoverage')}</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {platform === 'pdd' && sources.some(manualSource) && (
        <p className="text-gray-600">{t('collectCatalog.manualSourceHint')}</p>
      )}
      <div className="overflow-x-auto rounded border border-gray-200 bg-white">
        <table className="w-full text-left text-xs">
          <caption className="sr-only">
            {t('collectCatalog.sourcesCaption', '指标来源与对应配方真实状态')}
          </caption>
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th scope="col" className="p-2">{t('collectCatalog.colSource', '来源')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colRecipe', '配方')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colMetricCount', '指标数')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colDomainList', '采集域')}</th>
              <th scope="col" className="p-2">{t('collectCatalog.colStatus', '真实状态')}</th>
            </tr>
          </thead>
          <tbody>
            {[...upstream, ...localOnly].map(row => (
              <tr key={`${row.origin}:${row.src_id}`} className="border-t border-gray-100">
                <td className="p-2">
                  <div className="font-medium text-gray-800">{row.name}</div>
                  <div className="text-gray-400">
                    {row.src_id}
                    {row.origin === 'local_only' && (
                      <span className="ml-1 rounded bg-sky-100 px-1 text-sky-800">
                        {t('collectCatalog.localOnly', '本地独有')}
                      </span>
                    )}
                  </div>
                </td>
                <td className="p-2">
                  {row.recipe_id ? (
                    <>
                      <code className="text-[11px] text-gray-700">{row.recipe_id}</code>
                      {!row.recipe_exists && (
                        <div className="text-rose-700">
                          {t('collectCatalog.recipeMissing', '配方缺失')}
                        </div>
                      )}
                      {row.needs_params && (
                        <div className="text-gray-400">
                          {t('collectCatalog.needsParams', '需商品参数')}
                        </div>
                      )}
                    </>
                  ) : (
                    <span className="text-gray-400">—</span>
                  )}
                </td>
                <td className="p-2">{row.metric_count}</td>
                <td className="p-2 text-gray-500">
                  {(row.domains || []).join(' / ') || '—'}
                </td>
                <td className="p-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge status={row.status} label={row.status_label} />
                    {onExecute && row.platform === platform && row.recipe_exists && row.recipe_id && (
                      row.verified || (platform === 'pdd' && row.status === 'unverified')
                    ) && (
                      <RecipeAction
                        recipeId={row.recipe_id}
                        trial={!row.verified}
                        needsProductId={platform === 'pdd' && row.needs_params}
                        runningRecipe={runningRecipe}
                        onExecute={onExecute}
                      />
                    )}
                    {onImport && platform === 'pdd' && row.platform === platform && manualSource(row) && (
                      <button type="button" className={actionClass} onClick={() => onImport(row.domains[0] ?? '')}>
                        {t('collectCatalog.goToImport')}
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <p className="text-xs text-gray-500">
        {t(
          'collectCatalog.sourcesFootnote',
          '平台：{{platform}}。状态取自本地配方树：上游缺配方的来源明确标为「上游缺配方（闭源）」，不会伪造校准状态。',
          { platform },
        )}
      </p>
    </div>
  )
}

const actionClass = 'rounded border border-gray-300 px-2 py-1 hover:bg-gray-50 disabled:opacity-50'

function RecipeAction({ recipeId, trial, needsProductId, runningRecipe, onExecute }: {
  recipeId: string
  trial: boolean
  needsProductId: boolean
  runningRecipe?: string
  onExecute: (recipeId: string, productId?: string) => void
}) {
  const { t } = useTranslation()
  const [productId, setProductId] = useState('')
  return (
    <form className="flex flex-wrap items-end gap-1.5" onSubmit={event => {
      event.preventDefault()
      onExecute(recipeId, needsProductId ? productId.trim() : undefined)
    }}>
      {needsProductId && (
        <label className="flex flex-col gap-0.5">
          {t('collectCatalog.colProduct', '商品ID')}
          <input
            className="w-32 rounded border border-gray-300 px-2 py-1"
            name="productId"
            value={productId}
            inputMode="numeric"
            pattern="[0-9]+"
            required
            disabled={Boolean(runningRecipe)}
            onChange={event => setProductId(event.target.value)}
          />
        </label>
      )}
      <button type="submit" className={actionClass} disabled={Boolean(runningRecipe)}>
        {t(runningRecipe === recipeId ? 'collectCatalog.executing' : trial ? 'collectCatalog.trial' : 'collectCatalog.execute')}
      </button>
    </form>
  )
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded border border-gray-200 bg-white px-2.5 py-2">
      <div className="text-[11px] text-gray-500">{label}</div>
      <div className="text-lg font-semibold text-gray-800">{value}</div>
    </div>
  )
}

function Badge({ status, label }: { status: string; label: string }) {
  const cls = STATUS_CLASS[status] || 'bg-gray-100 text-gray-600'
  return <span className={`rounded px-1.5 py-0.5 ${cls}`}>{label}</span>
}
