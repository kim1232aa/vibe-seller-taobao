// Small API wrapper for the competitor watch panel and the JD/Kuaishou
// collect card. Uses the shared `api` helper without modifying `api.ts`.
import { api } from '../../api'
import { humanPage, retryTakeover } from '../collect/humanTakeoverApi'
import type {
  CompetitorDiff,
  CompetitorPolicy,
  CompetitorScanOutcome,
  CompetitorShop,
  CompetitorSnapshot,
  CompetitorSnapshotSummary,
  CrossPlatformCollectOutcome,
  CrossPlatformSupport,
} from './competitorTypes'

const SCAN_TIMEOUT_MS = 240_000
const COLLECT_TIMEOUT_MS = 180_000

export const competitorApi = {
  getPolicy: (): Promise<{
    policy: CompetitorPolicy
    risk_notice: string
    env: Record<string, string>
  }> => api.get('/api/competitor/policy'),

  putPolicy: (body: {
    min_interval_s?: number
    max_pages?: number
    page_gap_s?: number
    challenge_cooldown_s?: number
  }): Promise<{ policy: CompetitorPolicy; notes: string[] }> =>
    api.put('/api/competitor/policy', body),

  listShops: (): Promise<{
    total: number
    risk_notice: string
    items: CompetitorShop[]
  }> => api.get('/api/competitor/shops'),

  addShop: (input: string, label = ''): Promise<{
    shop: CompetitorShop
    template_used: boolean
    notes: string[]
  }> => api.post('/api/competitor/shops', { input, label }),

  scan: (
    shopKey: string,
    body: { store_id?: string; max_pages?: number; human_takeover?: boolean } = {},
  ): Promise<CompetitorScanOutcome> =>
    api.post(
      `/api/competitor/shops/${encodeURIComponent(shopKey)}/scan`,
      body,
      { timeoutMs: SCAN_TIMEOUT_MS },
    ),

  humanPage,
  retry: (id: string) => retryTakeover<CompetitorScanOutcome>(id),

  resume: (shopKey: string): Promise<{ shop: CompetitorShop }> =>
    api.post(`/api/competitor/shops/${encodeURIComponent(shopKey)}/resume`),

  listSnapshots: (
    shopKey: string,
  ): Promise<{ total: number; items: CompetitorSnapshotSummary[] }> =>
    api.get(`/api/competitor/shops/${encodeURIComponent(shopKey)}/snapshots`),

  getSnapshot: (
    shopKey: string,
    snapshotId: string,
  ): Promise<CompetitorSnapshot> =>
    api.get(
      `/api/competitor/shops/${encodeURIComponent(shopKey)}/snapshots/` +
        encodeURIComponent(snapshotId),
    ),

  diff: (
    shopKey: string,
    base?: string,
    target?: string,
  ): Promise<CompetitorDiff> => {
    const qs = new URLSearchParams()
    if (base) qs.set('base', base)
    if (target) qs.set('target', target)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return api.get(
      `/api/competitor/shops/${encodeURIComponent(shopKey)}/diff${suffix}`,
    )
  },
}

export const crossPlatformApi = {
  support: (): Promise<CrossPlatformSupport> =>
    api.get('/api/collect/cross-platform/support'),

  collect: (body: {
    url?: string
    item_id?: string
    store_id?: string
    platform?: string
    price_unit?: string
    human_takeover?: boolean
  }): Promise<CrossPlatformCollectOutcome> =>
    api.post('/api/collect/cross-platform/item', body, {
      timeoutMs: COLLECT_TIMEOUT_MS,
    }),

  humanPage,
  retry: (id: string) => retryTakeover<CrossPlatformCollectOutcome>(id),
}