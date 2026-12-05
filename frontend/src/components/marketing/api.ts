// 营销草稿 API 封装（本模块私有，不改全局 api.ts）。
import { api } from '../../api'

export type MarketingKind = 'activity' | 'coupon' | 'item_discount'
export type DraftStatus =
  | 'draft' | 'previewed' | 'confirmed' | 'executing'
  | 'completed' | 'failed' | 'cancelled'

export interface ItemScope {
  mode: 'all' | 'include' | 'exclude'
  item_ids: string[]
}

export interface CouponTerms {
  amount_off: string | number
  threshold?: string | number
  total_count: number
  per_user_limit?: number
}

export interface DiscountTerms {
  discount_rate: string | number
}

export interface MarketingItem {
  item_id: string
  title?: string
  price?: string | number | null
}

export interface ItemPreview {
  item_id: string
  title: string
  current_price: string | null
  new_price: string | null
  change: string
  warnings: string[]
}

export interface MarketingPreview {
  draft_hash: string
  generated_at: string
  items: ItemPreview[]
  estimated_max_cost: string | null
  warnings: string[]
  notes: string[]
}

export interface ItemResult {
  item_id: string
  ok: boolean | null
  message: string
  checked_at?: string
}

export interface MarketingDraft {
  id: string
  store_id: string
  kind: MarketingKind
  name: string
  start_at: string
  end_at: string
  scope: ItemScope
  coupon: CouponTerms | null
  discount: DiscountTerms | null
  notes: string
  status: DraftStatus
  preview: MarketingPreview | null
  results: ItemResult[]
  task_id: string | null
  created_at: string
  updated_at: string
  confirmed_at: string | null
  confirmed_by: string | null
}

export interface DraftInput {
  store_id: string
  kind: MarketingKind
  name: string
  start_at: string
  end_at: string
  scope: ItemScope
  coupon?: CouponTerms | null
  discount?: DiscountTerms | null
  notes?: string
}

export interface StoreOption {
  id: string
  name: string
}

export const marketingApi = {
  stores: () => api.get('/api/stores') as Promise<StoreOption[]>,
  list: (storeId?: string) =>
    api.get(`/api/marketing/drafts${storeId ? `?store_id=${storeId}` : ''}`) as
      Promise<{ drafts: MarketingDraft[] }>,
  create: (body: DraftInput) =>
    api.post('/api/marketing/drafts', body) as Promise<{ draft: MarketingDraft }>,
  update: (id: string, body: Partial<DraftInput>) =>
    api.put(`/api/marketing/drafts/${id}`, body) as
      Promise<{ draft: MarketingDraft }>,
  preview: (id: string, items: MarketingItem[]) =>
    api.post(`/api/marketing/drafts/${id}/preview`, { items }) as
      Promise<{ draft: MarketingDraft; preview: MarketingPreview }>,
  confirm: (id: string, previewHash: string) =>
    api.post(`/api/marketing/drafts/${id}/confirm`, { preview_hash: previewHash }) as
      Promise<{ draft: MarketingDraft }>,
  cancel: (id: string) =>
    api.post(`/api/marketing/drafts/${id}/cancel`, {}) as
      Promise<{ draft: MarketingDraft }>,
  markExecution: (id: string, taskId: string) =>
    api.post(`/api/marketing/drafts/${id}/execution`, { task_id: taskId }) as
      Promise<{ draft: MarketingDraft }>,
  recordResults: (id: string, results: ItemResult[], finished: boolean | null) =>
    api.post(`/api/marketing/drafts/${id}/results`, { results, finished }) as
      Promise<{ draft: MarketingDraft }>,
  taskPrompt: (id: string) =>
    api.get(`/api/marketing/drafts/${id}/task-prompt`) as
      Promise<{ prompt: string; skill: string }>,
}

export function errorMessage(e: unknown): string {
  if (e instanceof Error) {
    const detail = (e as Error & { detail?: unknown }).detail
    if (typeof detail === 'string' && detail) return detail
    return e.message
  }
  return String(e)
}