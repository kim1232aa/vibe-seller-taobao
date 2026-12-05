import { AUTH_EXPIRED_EVENT, api } from '../../api'
import type {
  BenchmarkCatalogResponse,
  BenchmarkImportResult,
  BenchmarkInspectResult,
  BenchmarkPlatform,
  BenchmarkRecordsResponse,
} from './benchmarkTypes'

function queryString(params: Record<string, unknown>): string {
  const qs = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    qs.set(key, String(value))
  }
  const text = qs.toString()
  return text ? `?${text}` : ''
}

export const benchmarkApi = {
  getCatalog: (params: {
    platform: BenchmarkPlatform
    store_id?: string
    group?: string
    q?: string
    limit?: number
    offset?: number
  }): Promise<BenchmarkCatalogResponse> =>
    api.get(`/api/competitor/benchmark/catalog${queryString(params)}`),

  sampleCsvUrl: (
    platform: BenchmarkPlatform,
    layout: 'long' | 'wide',
    encoding: 'utf-8-sig' | 'gb18030' = 'utf-8-sig',
  ): string =>
    `/api/competitor/benchmark/sample-csv${queryString({ platform, layout, encoding })}`,

  fetchSampleCsvText: async (
    platform: BenchmarkPlatform,
    layout: 'long' | 'wide',
  ): Promise<string> => {
    const res = await fetch(
      benchmarkApi.sampleCsvUrl(platform, layout, 'utf-8-sig'),
      { credentials: 'include' },
    )
    if (res.status === 401) {
      window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
      throw new Error('unauthorized')
    }
    if (!res.ok) throw new Error(`获取样例 CSV 失败（${res.status}）`)
    const text = await res.text()
    return text.replace(/^\uFEFF/, '')
  },

  inspectCsv: (body: {
    csv_text?: string
    csv_base64?: string
    platform?: BenchmarkPlatform
  }): Promise<BenchmarkInspectResult> =>
    api.post('/api/competitor/benchmark/inspect-csv', body),

  importData: (body: {
    store_id: string
    platform: BenchmarkPlatform
    layout: 'long' | 'wide' | 'rows'
    csv_text?: string
    csv_base64?: string
    rows?: Record<string, unknown>[]
    column_mapping?: Record<string, unknown>
    default_own_source?: string
    default_peer_source?: string
    default_unit?: string
    caliber_note?: string
    on_duplicate?: 'skip' | 'overwrite'
    source_name?: string
  }): Promise<BenchmarkImportResult> =>
    api.post('/api/competitor/benchmark/import', body),

  getRecords: (params: {
    store_id: string
    platform: BenchmarkPlatform
    start?: string
    end?: string
    peer_source?: string
    status?: string
    q?: string
    limit?: number
  }): Promise<BenchmarkRecordsResponse> =>
    api.get(`/api/competitor/benchmark/records${queryString(params)}`),

  exportUrl: (params: {
    store_id: string
    platform: BenchmarkPlatform
    start?: string
    end?: string
    peer_source?: string
    status?: string
    q?: string
    layout?: 'long' | 'wide'
    encoding?: 'utf-8-sig' | 'gb18030'
  }): string => `/api/competitor/benchmark/export${queryString(params)}`,
}

export async function downloadBenchmarkFile(
  url: string,
  filename: string,
): Promise<void> {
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
