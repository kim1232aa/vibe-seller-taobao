// Types for the read-only competitor watch panel and the JD/Kuaishou
// collect card. Kept local so the shared `types.ts` stays untouched.

import type { CollectAccess, CollectTakeoverBlock } from '../collect/humanTakeoverApi'

export interface CompetitorPolicy {
  min_interval_s: number
  max_pages: number
  page_gap_s: number
  challenge_cooldown_s: number
  min_interval_floor_s: number
  max_pages_cap: number
  page_gap_floor_s: number
}

export interface CompetitorPacing {
  paused: boolean
  pause_reason: string | null
  cooldown_remaining_s: number
  next_scan_in_s: number
  policy: CompetitorPolicy
}

export interface CompetitorShop {
  key: string
  shop_id: string | null
  host: string
  entry_url: string
  platform: string
  label: string
  raw_input: string
  template_used: boolean
  created_at: string
  last_scan_at: string | null
  paused: boolean
  pause_reason: string | null
  pacing?: CompetitorPacing
}

export interface CompetitorItem {
  item_id: string
  title: string | null
  price: string | null
  sold_text: string | null
  sold: number | null
  image: string | null
  url: string | null
  listed_at: string | null
  extra?: Record<string, unknown>
}

export interface CompetitorSnapshotSummary {
  snapshot_id: string
  scanned_at: string
  pages: number
  item_count: number
  source: string
  truncated: boolean
  challenge: { reason?: string; page?: number; url?: string } | null
  notes: string[]
}

export interface CompetitorSnapshot extends CompetitorSnapshotSummary {
  shop_key: string
  entry_url: string
  shop_id: string | null
  items: CompetitorItem[]
}

export interface CompetitorDiffRow extends CompetitorItem {
  old_price?: string | null
  new_price?: string | null
  delta?: number | null
  old_sold_text?: string | null
  new_sold_text?: string | null
}

export interface CompetitorDiff {
  shop_key: string
  base_snapshot_id: string | null
  target_snapshot_id: string
  base_scanned_at: string | null
  target_scanned_at: string
  added: CompetitorDiffRow[]
  removed: CompetitorDiffRow[]
  price_changed: CompetitorDiffRow[]
  sold_changed: CompetitorDiffRow[]
  unchanged_count: number
  counts: {
    added: number
    removed: number
    price_changed: number
    sold_changed: number
  }
  warnings: string[]
}

export interface CompetitorScanOutcome extends Partial<CollectAccess> {
  ok: boolean
  kind: 'ok' | 'paused' | 'cooldown' | 'error' | 'no_session' | 'not_found'
  shop_key: string
  snapshot: CompetitorSnapshot | null
  diff: CompetitorDiff | null
  error: string | null
  challenge: string | null
  pages: number
  item_count: number
  notes: string[]
  risk_notice?: string
}

export interface CrossPlatformSupport {
  platforms: {
    platform: string
    label: string
    route: string
    verified_fields: boolean
    notes: string
  }[]
  risk_notice: string
}

export type CrossPlatformCollectOutcome = CrossPlatformCollectResult | CollectTakeoverBlock

export interface CrossPlatformCollectResult {
  record_id: string
  platform: string
  item_id: string
  source_url: string
  canonical_url: string
  store_id: string | null
  store_name: string | null
  collected_at: string
  detail: Record<string, unknown>
  published_stores: unknown[]
  notes: string[]
}