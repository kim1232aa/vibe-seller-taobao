import { api } from '../../api'

export interface PriceWatch {
  id: string
  owner_id: string
  url: string
  label: string
  threshold_percent: string
  interval_minutes: number
  price_selector: string
  notify_bot_id: string
  paused: boolean
  status: string
  last_error: string
  last_price: string | null
  last_checked_at: string | null
}

export interface PriceAlert {
  id: string
  watch_id: string
  label: string
  url: string
  old_price: string
  new_price: string
  change_percent: string
  acknowledged: boolean
  notification_status: string
  created_at: string
}

export interface PriceSample {
  price: string
  basis: string
  observed_at: string
  screenshot_id?: string
}

export interface WatchSettings {
  label: string
  threshold_percent: string
  interval_minutes: number
  price_selector: string
  notify_bot_id: string
}

export interface NotificationBot { id: string; name: string }

const root = '/api/price-watch'
const path = (id: string) => `${root}/${encodeURIComponent(id)}`

export const priceWatchApi = {
  list: (): Promise<{ items: PriceWatch[] }> => api.get(root),
  alerts: (): Promise<{ items: PriceAlert[] }> => api.get(`${root}/alerts`),
  bots: (): Promise<{ items: NotificationBot[] }> => api.get(`${root}/bots`),
  create: (body: WatchSettings & { url: string }): Promise<PriceWatch> => api.post(root, body),
  update: (id: string, body: Partial<WatchSettings> & { paused?: boolean }): Promise<PriceWatch> => api.patch(path(id), body),
  check: (id: string): Promise<PriceWatch> => api.post(`${path(id)}/check`, undefined, { timeoutMs: 130000 }),
  humanPage: (id: string): Promise<{ shown: boolean; message: string }> => api.post(`${path(id)}/human-page`),
  history: (id: string): Promise<{ items: PriceSample[] }> => api.get(`${path(id)}/history`),
  screenshot: (id: string, screenshotId: string): string => `${path(id)}/screenshots/${encodeURIComponent(screenshotId)}`,
  acknowledge: (id: string): Promise<PriceAlert> => api.post(`${root}/alerts/${encodeURIComponent(id)}/ack`),
}
