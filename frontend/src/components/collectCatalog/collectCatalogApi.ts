// API wrapper for the collect catalog panel. Uses the shared `api` helper
// plus a credential-carrying blob download; `frontend/src/api.ts` itself is
// owned elsewhere and stays untouched.
import { AUTH_EXPIRED_EVENT, api } from '../../api'
import { LONG_TIMEOUT_MS } from '../../lib/requestDeadline'
import { humanPage, retryTakeover, type CollectAccess } from '../collect/humanTakeoverApi'
import type {
  CatalogPayload,
  CatalogValidation,
  CoverageImportResult,
  CoveragePlan,
  CoverageRecordsPage,
  CoverageSummary,
} from './types'

const VALIDATE_TIMEOUT_MS = 60_000
const IMPORT_TIMEOUT_MS = 120_000

export interface CatalogQuery {
  platform: string
  domain?: string
  src?: string
  status?: string
  q?: string
  include_unassigned?: boolean
  include_extra_domains?: boolean
  limit?: number
  offset?: number
}

function queryString(params: Record<string, unknown>): string {
  const qs = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    if (typeof value === 'boolean') {
      if (value) qs.set(key, 'true')
      continue
    }
    qs.set(key, String(value))
  }
  const text = qs.toString()
  return text ? `?${text}` : ''
}

export interface ExportQuery {
  platform?: string
  domain?: string
  src?: string
  status?: string
  q?: string
  include_unassigned?: boolean
  format: 'csv' | 'json'
  encoding?: 'utf-8-sig' | 'gb18030'
}

export interface CoverageQuery {
  store_id: string
  platform?: string
}

export interface CoverageRecordsQuery extends CoverageQuery {
  domain?: string
  metric?: string
  metric_id?: string
  start?: string
  end?: string
  limit?: number
}

export interface CoverageExportQuery extends CoverageRecordsQuery {
  format: 'csv' | 'json'
  encoding?: 'utf-8-sig' | 'gb18030'
  layout?: 'wide' | 'long'
}

export interface RecipeRunRequest {
  recipe_id: string
  store_id: string
  start?: string
  end?: string
  params?: { productId: string }
  human_takeover?: boolean
}

export interface RecipeRunResult extends CollectAccess {
  ok: boolean
  recipe_id: string
  store_id: string
}

export const collectCatalogApi = {
  execute: (body: RecipeRunRequest): Promise<RecipeRunResult> =>
    api.post('/api/collect/recipes/run', body, { timeoutMs: LONG_TIMEOUT_MS }),

  humanPage,
  retry: (id: string) => retryTakeover<RecipeRunResult>(id),

  getCatalog: (params: CatalogQuery): Promise<CatalogPayload> =>
    api.get(`/api/collect/catalog${queryString({ ...params })}`),

  catalogExportUrl: (params: ExportQuery): string =>
    `/api/collect/catalog/export${queryString({ ...params })}`,

  validate: (body: {
    platform: string
    domain: string
    items: unknown[]
    strict_fields?: boolean
  }): Promise<CatalogValidation> =>
    api.post('/api/collect/catalog/validate', body, {
      timeoutMs: VALIDATE_TIMEOUT_MS,
    }),

  getCoverage: (params: CoverageQuery): Promise<CoverageSummary> =>
    api.get(`/api/collect/coverage${queryString({ ...params })}`),

  planCoverage: (body: {
    store_id: string
    platform?: string
    start?: string
    end?: string
    days?: number
    domains?: string[]
  }): Promise<CoveragePlan> => api.post('/api/collect/coverage/plan', body),

  importCoverage: (body: {
    store_id: string
    platform?: string
    domain: string
    items: unknown[]
    coverage_start?: string
    coverage_end?: string
    period?: string
    by?: string
    note?: string
    strict_fields?: boolean
    require_metric_id?: boolean
  }): Promise<CoverageImportResult> =>
    api.post('/api/collect/coverage/import', body, {
      timeoutMs: IMPORT_TIMEOUT_MS,
    }),

  queryCoverageRecords: (
    params: CoverageRecordsQuery,
  ): Promise<CoverageRecordsPage> =>
    api.get(`/api/collect/coverage/records${queryString({ ...params })}`),

  coverageExportUrl: (params: CoverageExportQuery): string =>
    `/api/collect/coverage/export${queryString({ ...params })}`,
}

/**
 * Download a file the server builds for us. A plain `fetch` because the
 * body is bytes, not JSON — and a 401 must still fire the app-wide
 * `auth:expired` event so the login screen takes over.
 */
export async function downloadFile(url: string, filename: string): Promise<void> {
  const res = await fetch(url, { credentials: 'include' })
  if (res.status === 401) {
    window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
    throw new Error('unauthorized')
  }
  if (!res.ok) {
    let detail = ''
    try {
      const body = (await res.json()) as { detail?: unknown }
      if (typeof body.detail === 'string') detail = body.detail
    } catch {
      detail = ''
    }
    throw new Error(detail || `下载失败（${res.status}）`)
  }
  const blob = await res.blob()
  const href = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = href
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(href)
}
