import { api } from '../../api'
import { LONG_TIMEOUT_MS } from '../../lib/requestDeadline'
import type { CollectItemResponse } from '../../types'

export type CollectAccessStatus =
  | 'login_required'
  | 'protected_data'
  | 'verification_required'
  | 'permission_denied'
  | 'ok'
  | 'error'

export interface CollectAccess {
  human_required: boolean
  access_status: CollectAccessStatus
  human_action_hint: string
  verification_url?: string | null
  takeover_id?: string | null
  error?: string | null
}

export interface CollectTakeoverBlock extends CollectAccess {
  ok: false
  human_required: true
}

export function collectItemWithTakeover(body: {
  url: string
  item_id?: string
  store_id?: string
}): Promise<CollectItemResponse | CollectTakeoverBlock> {
  return api.post('/api/collect/item', { ...body, human_takeover: true }, {
    timeoutMs: LONG_TIMEOUT_MS,
  })
}

export function humanPage(id: string): Promise<{ focused: boolean }> {
  return api.post(`/api/collect/takeovers/${encodeURIComponent(id)}/human-page`)
}

export function retryTakeover<T>(id: string): Promise<T> {
  return api.post(`/api/collect/takeovers/${encodeURIComponent(id)}/retry`, undefined, {
    timeoutMs: LONG_TIMEOUT_MS,
  })
}
