import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'

export interface GatewayStatus {
  id: string
  name: string
  ok: boolean
  error?: string | null
  generation_count: number
  review_count: number
}

export interface WorkbenchModels {
  generation_models: string[]
  default_generation_model: string
  review_models: string[]
  default_review_model: string
  available_generation_models?: string[]
  available_review_models?: string[]
  model_labels?: Record<string, string>
  provider_names?: Record<string, string>
  gateway_statuses?: GatewayStatus[]
  customized: { generation: boolean; review: boolean }
}

type Kind = 'generation' | 'review'

// A settings page must not crash on an old server or an odd reply: keep
// only a well-formed payload, otherwise show nothing.
function asModels(raw: unknown): WorkbenchModels | null {
  const r = raw as Partial<WorkbenchModels> | null
  if (!r || !Array.isArray(r.generation_models) || !Array.isArray(r.review_models)) return null
  return {
    generation_models: r.generation_models,
    review_models: r.review_models,
    default_generation_model: r.default_generation_model ?? '',
    default_review_model: r.default_review_model ?? '',
    available_generation_models: Array.isArray(r.available_generation_models)
      ? r.available_generation_models
      : [],
    available_review_models: Array.isArray(r.available_review_models)
      ? r.available_review_models
      : [],
    model_labels: r.model_labels ?? {},
    provider_names: r.provider_names ?? {},
    gateway_statuses: Array.isArray(r.gateway_statuses) ? r.gateway_statuses : [],
    customized: {
      generation: Boolean(r.customized?.generation),
      review: Boolean(r.customized?.review),
    },
  }
}

/** Settings → AI → the 3:4 workbench's model lists. Every picker in the
 *  workbench and the server's own allow-list read these lists, so what is
 *  edited here is exactly what the workbench can send. */
export function WorkbenchModelsPanel({ isAdmin }: { isAdmin: boolean }) {
  const { t } = useTranslation()
  const [data, setData] = useState<WorkbenchModels | null>(null)
  const [drafts, setDrafts] = useState<Record<Kind, string>>({ generation: '', review: '' })
  const [searches, setSearches] = useState<Record<Kind, string>>({ generation: '', review: '' })
  const [refreshing, setRefreshing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async (forceRefresh = false) => {
    if (forceRefresh) setRefreshing(true)
    try {
      const url = forceRefresh
        ? '/api/vision/workbench-models?refresh=1'
        : '/api/vision/workbench-models'
      setData(asModels(await api.get(url)))
      setError('')
    } catch { /* no access */ } finally {
      if (forceRefresh) setRefreshing(false)
    }
  }, [])
  useEffect(() => { void load(false) }, [load])

  // The workbench's "Manage models" button links here.
  useEffect(() => {
    if (data && window.location.hash === '#workbench-models') {
      document.getElementById('workbench-models')?.scrollIntoView({ block: 'start' })
    }
  }, [data])

  const send = async (payload: Record<string, unknown>) => {
    setBusy(true)
    setError('')
    try {
      setData(asModels(await api.put('/api/vision/workbench-models', payload)))
      return true
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      return false
    } finally {
      setBusy(false)
    }
  }

  const listOf = (kind: Kind) =>
    (kind === 'generation' ? data?.generation_models : data?.review_models) ?? []
  const defaultOf = (kind: Kind) =>
    kind === 'generation' ? data?.default_generation_model : data?.default_review_model
  const availableOf = (kind: Kind) =>
    (kind === 'generation'
      ? data?.available_generation_models
      : data?.available_review_models) ?? []

  const addId = async (kind: Kind, rawId: string) => {
    const id = rawId.trim()
    if (!id) return false
    if (listOf(kind).includes(id)) {
      setError(t('settings.wbModelsDuplicate', { id }))
      return false
    }
    return send({ [`${kind}_models`]: [...listOf(kind), id] })
  }

  const add = async (kind: Kind) => {
    if (await addId(kind, drafts[kind])) {
      setDrafts(d => ({ ...d, [kind]: '' }))
    }
  }

  const remove = (kind: Kind, id: string) => {
    const next = listOf(kind).filter(m => m !== id)
    if (next.length === 0) {
      setError(t('settings.wbModelsKeepOne'))
      return
    }
    void send({ [`${kind}_models`]: next })
  }

  const move = (kind: Kind, index: number, delta: number) => {
    const list = [...listOf(kind)]
    const target = index + delta
    if (target < 0 || target >= list.length) return
    ;[list[index], list[target]] = [list[target], list[index]]
    void send({ [`${kind}_models`]: list })
  }

  const reset = (kind: Kind) => {
    if (!confirm(t('settings.wbModelsResetConfirm'))) return
    void send({ [`reset_${kind}`]: true })
  }

  const section = (kind: Kind) => {
    const list = listOf(kind)
    const def = defaultOf(kind)
    const labels = data?.model_labels ?? {}
    const discoveredAll = availableOf(kind).filter(id => !list.includes(id))
    const query = searches[kind].trim().toLowerCase()
    const discoveredFiltered = query
      ? discoveredAll.filter(id => {
          const label = (labels[id] ?? '').toLowerCase()
          return id.toLowerCase().includes(query) || label.includes(query)
        })
      : discoveredAll

    return (
      <section
        key={kind}
        data-testid={`wb-models-${kind}`}
        className="space-y-2 pt-2 border-t border-gray-100"
      >
        <div className="flex items-center justify-between gap-2">
          <div>
            <p className="text-sm font-medium">{t(`settings.wbModels_${kind}`)}</p>
            <p className="text-[11px] text-gray-500">{t(`settings.wbModels_${kind}Hint`)}</p>
          </div>
          <span className="text-[11px] text-gray-400">
            {data?.customized[kind] ? t('settings.wbModelsCustom') : t('settings.wbModelsBuiltin')}
          </span>
        </div>
        <ul className="divide-y divide-gray-100 border border-gray-200 rounded-md">
          {list.map((id, i) => {
            const friendly = labels[id]
            return (
              <li
                key={id}
                data-testid={`wb-model-row-${kind}`}
                className="flex items-center justify-between gap-2 px-2.5 py-1.5"
              >
                <span className="min-w-0">
                  {friendly && friendly !== id && (
                    <span className="block text-xs text-gray-800">{friendly}</span>
                  )}
                  <span className="font-mono text-xs break-all text-gray-700">
                    {id}
                    {id === def && (
                      <span className="ml-2 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 text-[10px] font-sans">
                        {t('settings.wbModelsDefault')}
                      </span>
                    )}
                  </span>
                </span>
                {isAdmin && (
                  <span className="flex items-center gap-1 shrink-0">
                    <button type="button" disabled={busy || i === 0} onClick={() => move(kind, i, -1)}
                      aria-label={t('settings.wbModelsUp')}
                      className="px-1.5 py-0.5 text-[11px] rounded border border-gray-200 disabled:opacity-30">↑</button>
                    <button type="button" disabled={busy || i === list.length - 1} onClick={() => move(kind, i, 1)}
                      aria-label={t('settings.wbModelsDown')}
                      className="px-1.5 py-0.5 text-[11px] rounded border border-gray-200 disabled:opacity-30">↓</button>
                    {id !== def && (
                      <button
                        type="button"
                        data-testid={`wb-model-default-${kind}`}
                        disabled={busy}
                        onClick={() => void send({ [`default_${kind}_model`]: id })}
                        className="px-2 py-0.5 text-[11px] rounded border border-indigo-200 text-indigo-700 hover:bg-indigo-50 disabled:opacity-40"
                      >
                        {t('settings.wbModelsSetDefault')}
                      </button>
                    )}
                    <button
                      type="button"
                      data-testid={`wb-model-remove-${kind}`}
                      disabled={busy}
                      onClick={() => remove(kind, id)}
                      className="px-2 py-0.5 text-[11px] rounded border border-red-200 text-red-600 hover:bg-red-50 disabled:opacity-40"
                    >
                      {t('common.delete')}
                    </button>
                  </span>
                )}
              </li>
            )
          })}
        </ul>
        {isAdmin && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <input
                data-testid={`wb-model-input-${kind}`}
                value={drafts[kind]}
                onChange={e => { setDrafts(d => ({ ...d, [kind]: e.target.value })); setError('') }}
                onKeyDown={e => { if (e.key === 'Enter') void add(kind) }}
                placeholder={t(`settings.wbModels_${kind}Placeholder`)}
                className="flex-1 min-w-[14rem] px-3 py-1.5 border border-gray-300 rounded-lg text-xs font-mono focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
              <button
                type="button"
                data-testid={`wb-model-add-${kind}`}
                disabled={busy || !drafts[kind].trim()}
                onClick={() => void add(kind)}
                className="px-3 py-1.5 text-xs bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-40"
              >
                {t('settings.wbModelsAdd')}
              </button>
              {data?.customized[kind] && (
                <button
                  type="button"
                  data-testid={`wb-model-reset-${kind}`}
                  disabled={busy}
                  onClick={() => reset(kind)}
                  className="px-3 py-1.5 text-xs border border-gray-300 rounded-lg hover:bg-gray-50 disabled:opacity-40"
                >
                  {t('settings.wbModelsReset')}
                </button>
              )}
            </div>

            {discoveredAll.length > 0 && (
              <div
                data-testid={`wb-model-discovered-${kind}`}
                className="rounded-md border border-dashed border-gray-200 bg-gray-50/70 p-2 space-y-1.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11px] font-medium text-gray-600">
                    {t('settings.wbModelsDiscovered')} ({discoveredAll.length})
                  </span>
                  <input
                    data-testid={`wb-model-search-${kind}`}
                    value={searches[kind]}
                    onChange={e => setSearches(s => ({ ...s, [kind]: e.target.value }))}
                    placeholder={t('settings.wbModelsDiscoveredSearch')}
                    className="px-2 py-0.5 text-[11px] border border-gray-300 rounded bg-white focus:outline-none focus:ring-1 focus:ring-indigo-500"
                  />
                </div>
                {discoveredFiltered.length === 0 ? (
                  <p className="text-[11px] text-gray-400">{t('settings.wbModelsDiscoveredEmpty')}</p>
                ) : (
                  <div className="flex flex-wrap gap-1 max-h-28 overflow-y-auto">
                    {discoveredFiltered.slice(0, 40).map(id => (
                      <button
                        key={id}
                        type="button"
                        data-testid={`wb-model-pick-${kind}`}
                        disabled={busy}
                        onClick={() => void addId(kind, id)}
                        title={id}
                        className="px-2 py-0.5 text-[11px] rounded border border-indigo-200 bg-white text-indigo-700 hover:bg-indigo-50 disabled:opacity-40"
                      >
                        + {labels[id] || id}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </section>
    )
  }

  if (!data) return null

  const statuses = data.gateway_statuses ?? []

  return (
    <div
      id="workbench-models"
      data-testid="workbench-models-panel"
      className="bg-white rounded-lg border border-gray-200 p-4 space-y-3"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="font-semibold text-sm">{t('settings.wbModelsTitle')}</h3>
          <p className="text-xs text-gray-500 mt-1">{t('settings.wbModelsHint')}</p>
        </div>
        <button
          type="button"
          data-testid="wb-models-refresh"
          disabled={refreshing || busy}
          onClick={() => void load(true)}
          className="px-2.5 py-1 text-xs rounded border border-gray-300 bg-white hover:bg-gray-50 disabled:opacity-50 shrink-0"
        >
          {refreshing ? t('settings.wbModelsRefreshing') : t('settings.wbModelsRefresh')}
        </button>
      </div>
      {statuses.length > 0 && (
        <div data-testid="wb-models-gateway-statuses" className="flex flex-wrap gap-1.5">
          {statuses.map(st => (
            <span
              key={st.id}
              className={`px-2 py-0.5 rounded text-[11px] border ${
                st.ok
                  ? 'bg-emerald-50 border-emerald-200 text-emerald-700'
                  : 'bg-amber-50 border-amber-200 text-amber-800'
              }`}
            >
              {st.ok
                ? t('settings.wbModelsGatewayOk', {
                    name: st.name,
                    gen: st.generation_count,
                    rev: st.review_count,
                  })
                : t('settings.wbModelsGatewayErr', {
                    name: st.name,
                    error: st.error || '',
                  })}
            </span>
          ))}
        </div>
      )}
      {section('generation')}
      {section('review')}
      {!isAdmin && <p className="text-xs text-gray-400">{t('settings.wbModelsAdminOnly')}</p>}
      {error && (
        <p
          role="alert"
          data-testid="wb-models-error"
          className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-md px-2.5 py-1.5"
        >
          {error}
        </p>
      )}
    </div>
  )
}
