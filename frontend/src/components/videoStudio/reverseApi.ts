import { api, AUTH_EXPIRED_EVENT } from '../../api'
import { LONG_TIMEOUT_MS } from '../../lib/requestDeadline'
import type { VideoProject } from '../../videoStudioTypes'

export type TranscribeMode = 'auto' | 'model' | 'local' | 'cloud'
export interface ReverseOptions {
  batch_enabled: boolean
  model?: string | null
  transcribe_mode: TranscribeMode
  cloud_model: string
  local_model: string
  language?: string | null
  repair_max_rounds: number
}
export interface Transcription {
  status: 'ok' | 'skipped' | 'failed'
  method: string
  text: string
  message: string
  segments: { start: number; end: number; text: string }[]
  attempts: { method: string; status: string; message: string }[]
}
export interface ReverseResult {
  tables: Record<string, Record<string, string>[] | string>
  markdown: string
  model_used: string
  frames: { shot_id: string; timestamp_sec: number; rel_path: string; preview_url: string }[]
  asset_ids: string[]
  repair_rounds_used: number
  attempts: { attempt: number; kind: string; ok: boolean; issues: { path: string; message: string }[] }[]
}
export interface ReverseState {
  options: ReverseOptions
  reference: { filename: string; rel_path: string; sha256: string } | null
  stage1: ReverseResult | null
  stage2: ReverseResult | null
  transcription: Transcription | null
  last_error: string
  last_issues?: { path: string; message: string }[]
  updated_at: string
}
export interface ReverseCapabilities {
  local: { available: boolean; message: string }
}
const root = (id: string) => `/api/video-studio/projects/${encodeURIComponent(id)}/reverse`
const deadline = { timeoutMs: LONG_TIMEOUT_MS }

export const reverseApi = {
  capabilities: (signal?: AbortSignal, localModel = 'base'): Promise<ReverseCapabilities> =>
    api.get(`/api/video-studio/reverse/capabilities?local_model=${encodeURIComponent(localModel)}`, { signal }),
  getState: (id: string, signal?: AbortSignal): Promise<ReverseState> =>
    api.get(root(id), { signal }),
  saveOptions: (id: string, options: ReverseOptions): Promise<ReverseState> =>
    api.put(`${root(id)}/options`, options),
  analyze: (id: string, path?: string, options?: ReverseOptions): Promise<ReverseState> =>
    api.post(`${root(id)}/analyze`, { path: path || undefined, options }, deadline),
  transcribe: (id: string): Promise<ReverseState> =>
    api.post(`${root(id)}/transcribe`, {}, deadline),
  migrate: (id: string, body: { model?: string | null; product_facts: string; asset_ids: string[]; repair_max_rounds: number }): Promise<ReverseState> =>
    api.post(`${root(id)}/migrate`, body, deadline),
  apply: (id: string, assetIds: string[]): Promise<VideoProject> =>
    api.post(`${root(id)}/apply`, { asset_ids: assetIds }),
  upload: async (id: string, file: File): Promise<ReverseState> => {
    const form = new FormData()
    form.append('file', file)
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), LONG_TIMEOUT_MS)
    try {
      const response = await fetch(`${root(id)}/reference`, {
        method: 'POST', body: form, credentials: 'include', signal: controller.signal,
      })
      if (response.status === 401) window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
      if (!response.ok) {
        const data = await response.json().catch(() => ({}))
        throw Object.assign(new Error(`HTTP ${response.status}`), { detail: data.detail })
      }
      return await response.json() as ReverseState
    } finally {
      clearTimeout(timer)
    }
  },
}
