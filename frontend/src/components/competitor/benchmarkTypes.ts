export type BenchmarkPlatform = 'taobao' | 'tmall' | 'pdd'

export type BenchmarkPeerSource =
  | 'peer_avg'
  | 'peer_excellent'
  | 'peer_median'
  | 'industry_avg'
  | 'custom_comparable'

export type BenchmarkOwnSource =
  | 'merchant_export'
  | 'merchant_manual'
  | 'sycm_ledger'

export type BenchmarkRowStatus =
  | 'comparable'
  | 'zero_denominator'
  | 'missing_own'
  | 'missing_peer'
  | 'missing_both'

export interface BenchmarkCatalogItem {
  metric_id: string
  name: string
  short_name: string
  domain: string
  measure: string | null
  time: string | null
  fields: string[]
  src: string | null
  source_name: string
  source_status: string
  status_label: string
  group: 'overview' | 'traffic' | 'custom'
  suggested_unit: string
}

export interface BenchmarkCatalogResponse {
  platform: BenchmarkPlatform
  label: string
  has_catalog: boolean
  custom_columns_only: boolean
  auto_peer_available: boolean
  catalog_count: number
  overview_count: number
  traffic_count: number
  total: number
  returned: number
  offset: number
  limit: number | null
  items: BenchmarkCatalogItem[]
  notes: string[]
}

export interface WidePairMapping {
  metric_name: string
  metric_id?: string
  own_column: string
  peer_column: string
  peer_source: BenchmarkPeerSource
  unit: string
}

export interface ColumnMappingSuggestion {
  layout: 'long' | 'wide'
  date_column: string
  metric_column?: string
  metric_id_column?: string
  own_value_column?: string
  peer_value_column?: string
  peer_source_column?: string
  unit_column?: string
  platform_column?: string
  note_column?: string
  pairs?: WidePairMapping[]
}

export interface BenchmarkInspectResult {
  encoding: string
  delimiter: string
  file_sha256: string
  headers: string[]
  row_count: number
  preview_rows: Record<string, string>[]
  suggested_mapping: ColumnMappingSuggestion
  notes: string[]
}

export interface BenchmarkRecord {
  record_id: string
  platform: BenchmarkPlatform
  biz_date: string
  metric_key: string
  metric_id: string
  metric_name: string
  catalog_matched: boolean
  catalog_src: string
  catalog_group: string
  own_value: number | null
  peer_value: number | null
  own_raw: string
  peer_raw: string
  own_source: string
  own_source_label: string
  peer_source: string
  peer_source_label: string
  unit: string
  caliber_note: string
  abs_diff: number | null
  pct_diff: number | null
  pct_formula: string
  status: BenchmarkRowStatus
  status_label: string
  batch_id: string
  imported_at: string
}

export interface BenchmarkSummary {
  total_rows: number
  comparable_count: number
  zero_denominator_count: number
  missing_own_count: number
  missing_peer_count: number
  missing_both_count: number
  above_peer_count: number
  below_peer_count: number
  equal_peer_count: number
  catalog_matched_count: number
  custom_metric_count: number
  date_range: { start: string; end: string } | null
  peer_sources: Array<{ source: string; label: string; count: number }>
  units: string[]
  unit_warnings: string[]
}

export interface BenchmarkBatch {
  batch_id: string
  imported_at: string
  imported_by: string
  store_id: string
  platform: BenchmarkPlatform
  layout: string
  source_name: string
  file_sha256: string
  on_duplicate: 'skip' | 'overwrite'
  reimport_detected: boolean
  imported: number
  updated: number
  unchanged_duplicates: number
  conflicts: number
  rejected: number
  missing_count: number
  zero_denominator_count: number
}

export interface BenchmarkRecordsResponse {
  store_id: string
  store_name: string
  platform: BenchmarkPlatform
  platform_info: {
    platform: BenchmarkPlatform
    label: string
    has_catalog: boolean
    custom_columns_only: boolean
    auto_peer_available: boolean
    catalog_count: number
    overview_count: number
    traffic_count: number
    notes: string[]
  }
  summary: BenchmarkSummary
  total: number
  returned: number
  truncated: boolean
  records: BenchmarkRecord[]
  batches: BenchmarkBatch[]
}

export interface BenchmarkImportConflict {
  index: number
  kind: string
  biz_date: string
  metric_name: string
  peer_source: string
  existing_own?: number | null
  existing_peer?: number | null
  new_own?: number | null
  new_peer?: number | null
  reason: string
}

export interface BenchmarkImportResult {
  ok: boolean
  batch_id: string
  store_id: string
  store_name: string
  platform: BenchmarkPlatform
  reimport_detected: boolean
  on_duplicate: 'skip' | 'overwrite'
  imported: number
  updated: number
  unchanged_duplicates: number
  conflicts: BenchmarkImportConflict[]
  rejected: Array<{ index: number; metric?: string; reason: string }>
  warnings: string[]
  missing_count: number
  zero_denominator_count: number
}
