// Types for the read-only collect catalog panel. Kept local so the shared
// `frontend/src/types.ts` stays untouched (that file is owned elsewhere).

export const CATALOG_PLATFORMS = ['taobao', 'tmall', 'pdd'] as const

export type CatalogPlatform = typeof CATALOG_PLATFORMS[number]

/** One of the five collection domains, with truthful recipe counts. */
export interface CatalogDomain {
  id: string
  label: string
  allowed_for_collection: boolean
  metric_count: number
  verified_metric_count: number
  unverified_metric_count: number
  missing_recipe_metric_count: number
  recipe_count: number
  verified_recipe_count: number
  unverified_recipe_count: number
}

/** A catalog source (upstream report/export) plus its local recipe status. */
export interface CatalogSource {
  src_id: string
  platform: string
  name: string
  type: string
  origin: 'upstream_catalog' | 'local_only'
  recipe_id: string | null
  recipe_exists: boolean
  verified: boolean
  needs_params: boolean
  has_download: boolean
  status: SourceStatus
  status_label: string
  metric_count: number
  domains: string[]
}

export type SourceStatus =
  | 'verified'
  | 'unverified'
  | 'missing_upstream_recipe'
  | 'manual_only'
  | 'unassigned_metadata'

/** One catalog metric definition, with its source's real availability. */
export interface CatalogMetric {
  metric_id: string
  platform: string
  name: string
  domain: string | null
  measure: string | null
  time: string | null
  fields: string[]
  src: string | null
  scope: string | null
  source_name: string
  recipe_id: string | null
  recipe_exists: boolean
  verified: boolean
  source_status: SourceStatus
  status_label: string
  has_metadata: boolean
}

export interface CatalogPlatformSummary {
  label: string
  metric_count: number
  assigned_metric_count: number
  unassigned_metric_count: number
  excluded_extra_domain_metrics: Record<string, number>
  source_count: number
  recipe_count: number
  verified_recipe_count: number
  unverified_recipe_count: number
  source_status_counts: Record<string, number>
  domains: CatalogDomain[]
}

export interface CatalogInfo {
  ready: boolean
  version: number
  note: string
  total_metrics: number
  platforms: Record<string, CatalogPlatformSummary>
}

export interface CatalogPayload {
  platform: string
  info: CatalogInfo
  domains: CatalogDomain[]
  sources: CatalogSource[]
  total: number
  returned: number
  offset: number
  limit: number | null
  truncated: boolean
  metrics: CatalogMetric[]
}

export interface CatalogValidationIssue {
  index: number
  reasons?: string[]
  message?: string
  metric_id?: string | null
  field?: string
}

export interface CatalogValidation {
  ok: boolean
  platform: string
  domain: string
  total: number
  valid_count: number
  invalid_count: number
  unknown_metric_ids: string[]
  domain_mismatches: CatalogValidationIssue[]
  missing_required_fields: CatalogValidationIssue[]
  errors: CatalogValidationIssue[]
  warnings: CatalogValidationIssue[]
}

export interface CoverageRange {
  start: string
  end: string
}

export interface CoverageDomainRow {
  domain: string
  ranges: CoverageRange[]
  covered_days: number
  record_count: number
  catalog_metric_count: number
  verified_recipe_count: number
}

export interface CoverageImportBatch {
  id: string
  at: string
  platform?: string
  domain: string
  imported: number
  duplicates: number
  rejected: number
  coverage: CoverageRange | null
  by?: string
  note?: string
}

export interface CoverageSummary {
  store_id: string
  store_name?: string
  platform: string
  updated_at: string | null
  total_records: number
  domains: CoverageDomainRow[]
  recent_imports: CoverageImportBatch[]
}

export interface CoverageGap {
  domain: string
  platform: string
  missing: CoverageRange[]
  missingDays: number
  metricCount: number
  recipeCount: number
  verifiedRecipeCount: number
}

export interface CoveragePlan {
  status: 'COLLECTION_REQUIRED' | 'NO_COLLECTION_REQUIRED'
  store_id: string
  store_name?: string
  platform: string
  requested: {
    start: string
    end: string
    days: number
    domains: string[]
  }
  awaitCollect: CoverageGap[]
}

export interface CoverageImportResult {
  ok: boolean
  code?: string
  error?: string
  batchId: string
  imported: number
  duplicates: number
  rejected: Array<{ index: number; code?: string; reason: string }>
  warnings: Array<{ index: number; message: string }>
  coverageRecorded: boolean
  coverage: CoverageRange[] | null
  store_id?: string
  store_name?: string
  platform?: string
}

export interface CoverageRecordRow {
  storeId: string
  platform: string
  domain: string
  metric: string
  value: number | null
  values: Record<string, number> | null
  metricId: string
  bizDate: string
  period: string
  productId: string
  importedAt: string
  batchId: string
}

export interface CoverageRecordsPage {
  store_id: string
  store_name?: string
  platform: string
  count: number
  returned: number
  truncated: boolean
  rows: CoverageRecordRow[]
}
