import { api, type Main34AiModels } from './api'
import { LONG_TIMEOUT_MS } from './lib/requestDeadline'
import type {
  MaterialBatchJobOut,
  MaterialBatchSlotType,
  MaterialCenterCandidate,
  MaterialCenterCopyDraft,
  MaterialCenterItem,
  MaterialCenterListResponse,
  MaterialCenterSyncResponse,
  MaterialTypeKey,
  MaterialWritebackResponse,
} from './materialCenterTypes'

export interface MaterialPreset {
  slot_id: string
  kind: 'main' | 'detail' | 'sku'
  index: number
  title: string
  desc: string
  template: string
  is_custom?: boolean
  default_template?: string
}
export interface MaterialPresetCatalog {
  presets: MaterialPreset[]
  style_presets: Record<string, string>
}
export type MaterialPresetEdit = Pick<MaterialPreset, 'slot_id' | 'template' | 'kind'>

export type MaterialPresetKey = 'prod_name' | 'style' | 'selling_str' | 'pain_test' | 'layers' | 'props_str' | 'primary_scene' | 'scenes_str'
export type MaterialPresetContext = Partial<Record<MaterialPresetKey, string>>

const root = (storeId: string) => `/api/stores/${encodeURIComponent(storeId)}/material-center`

export const materialCenterApi = {
  getAiModels: (storeId: string, refresh = false): Promise<Main34AiModels> =>
    api.get(`${root(storeId)}/ai-models${refresh ? '?refresh=1' : ''}`),

  getPresets: (storeId: string): Promise<MaterialPresetCatalog> => api.get(`${root(storeId)}/presets`),

  savePreset: (storeId: string, { slot_id, ...body }: MaterialPresetEdit): Promise<{ preset: MaterialPreset }> =>
    api.put(`${root(storeId)}/presets/${encodeURIComponent(slot_id)}`, body),

  savePresets: (storeId: string, presets: MaterialPresetEdit[]): Promise<{ presets: MaterialPreset[] }> =>
    api.put(`${root(storeId)}/presets`, { presets }),

  resetPresets: (storeId: string, slotId: string): Promise<{ presets: MaterialPreset[] }> =>
    api.del(`${root(storeId)}/presets/${encodeURIComponent(slotId)}`),

  getItems: (
    storeId: string,
    params?: {
      q?: string
      missing_type?: string
      shelf_status?: string
      limit?: number
      offset?: number
      signal?: AbortSignal
    },
  ): Promise<MaterialCenterListResponse> => {
    const qs = new URLSearchParams()
    if (params?.q) qs.set('q', params.q)
    if (params?.missing_type && params.missing_type !== 'all') qs.set('missing_type', params.missing_type)
    if (params?.shelf_status && params.shelf_status !== 'all') qs.set('shelf_status', params.shelf_status)
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.offset) qs.set('offset', String(params.offset))
    const suffix = qs.toString()
    return api.get(
      `${root(storeId)}/items${suffix ? `?${suffix}` : ''}`,
      params?.signal ? { signal: params.signal } : undefined,
    )
  },

  sync: (
    storeId: string,
    body: { query?: string; page?: number; page_size?: number; fetch_slots?: boolean },
  ): Promise<MaterialCenterSyncResponse> =>
    api.post(`${root(storeId)}/sync`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  generate: (
    storeId: string,
    itemId: string,
    body: {
      material_type: MaterialTypeKey
      reference_slots?: number[]
      target_aspect?: '1:1' | '3:4'
      custom_prompt?: string
      preset_slot_id?: string
      preset_context?: MaterialPresetContext
      text_mode?: 'none' | 'overlay'
      text_blocks?: Array<{ type: 'title' | 'subtitle' | 'tags'; text: string }>
      ai_model?: string
      review_model?: string
      auto_review?: boolean
    },
  ): Promise<{ candidate: MaterialCenterCandidate; item: MaterialCenterItem }> =>
    api.post(`${root(storeId)}/items/${encodeURIComponent(itemId)}/generate`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  cutoutTransparent: (
    storeId: string,
    itemId: string,
    body: { source_candidate_id?: string; review_model?: string; auto_review?: boolean },
  ): Promise<{ candidate: MaterialCenterCandidate; item: MaterialCenterItem }> =>
    api.post(`${root(storeId)}/items/${encodeURIComponent(itemId)}/cutout-transparent`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  purifyWhite: (
    storeId: string,
    itemId: string,
    body: { candidate_id?: string; review_model?: string; auto_review?: boolean },
  ): Promise<{ candidate: MaterialCenterCandidate; item: MaterialCenterItem }> =>
    api.post(`${root(storeId)}/items/${encodeURIComponent(itemId)}/purify-white`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  generateCopy: (
    storeId: string,
    itemId: string,
    body: { reference_slots?: number[]; model?: string },
  ): Promise<MaterialCenterItem> =>
    api.post(`${root(storeId)}/items/${encodeURIComponent(itemId)}/generate-copy`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  updateCopy: (
    storeId: string,
    itemId: string,
    body: MaterialCenterCopyDraft,
  ): Promise<MaterialCenterItem> =>
    api.put(`${root(storeId)}/items/${encodeURIComponent(itemId)}/copy`, body),

  uploadFile: async (
    storeId: string,
    itemId: string,
    params: {
      material_type: MaterialTypeKey
      target_aspect: '1:1' | '3:4'
      file: File
      review_model?: string
      auto_review?: boolean
    },
  ): Promise<{ candidate: MaterialCenterCandidate; item: MaterialCenterItem }> => {
    const form = new FormData()
    form.append('material_type', params.material_type)
    form.append('target_aspect', params.target_aspect)
    form.append('auto_review', String(params.auto_review ?? true))
    if (params.review_model) form.append('review_model', params.review_model)
    form.append('file', params.file)
    const r = await fetch(`${root(storeId)}/items/${encodeURIComponent(itemId)}/upload`, {
      method: 'POST',
      body: form,
      credentials: 'include',
    })
    if (!r.ok) {
      const err = await r.json().catch(() => ({}))
      const detail = err?.detail
      const msg = typeof detail === 'string' ? detail : detail?.message || `上传失败 (${r.status})`
      throw new Error(msg)
    }
    return r.json()
  },

  aiReview: (
    storeId: string,
    itemId: string,
    candidateId: string,
    reviewModel?: string,
  ): Promise<{ candidate: MaterialCenterCandidate; item: MaterialCenterItem }> =>
    api.post(`${root(storeId)}/items/${encodeURIComponent(itemId)}/candidates/${encodeURIComponent(candidateId)}/review`, {
      review_model: reviewModel || undefined,
    }, { timeoutMs: LONG_TIMEOUT_MS }),

  humanReview: (
    storeId: string,
    itemId: string,
    candidateId: string,
    body: { decision: 'approve' | 'reject'; note?: string; checklist?: Record<string, boolean> },
  ): Promise<MaterialCenterItem> =>
    api.post(`${root(storeId)}/items/${encodeURIComponent(itemId)}/candidates/${encodeURIComponent(candidateId)}/human-review`, body),

  deleteCandidate: (
    storeId: string,
    itemId: string,
    candidateId: string,
  ): Promise<MaterialCenterItem> =>
    api.del(`${root(storeId)}/items/${encodeURIComponent(itemId)}/candidates/${encodeURIComponent(candidateId)}`),

  archiveUrl: (storeId: string, itemId: string) =>
    `${root(storeId)}/items/${encodeURIComponent(itemId)}/archive.zip`,

  writeback: (
    storeId: string,
    itemId: string,
    body?: {
      material_types?: MaterialTypeKey[]
      include_copy?: boolean
      candidate_ids?: Record<string, string>
    },
  ): Promise<MaterialWritebackResponse> =>
    api.post(
      `${root(storeId)}/items/${encodeURIComponent(itemId)}/writeback`,
      body ?? { include_copy: true },
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  getReadOnly: (storeId: string, entry: 'feeds' | 'tests', page = 1) =>
    api.get(`${root(storeId)}/read-only/${entry}?page=${page}`),

  refreshReadOnly: (storeId: string, entry: 'feeds' | 'tests', page = 1) =>
    api.post(`${root(storeId)}/read-only/${entry}/refresh?page=${page}`, {}, { timeoutMs: LONG_TIMEOUT_MS }),

  createBatchJob: (
    storeId: string,
    body: {
      item_ids: string[]
      slot_types?: MaterialBatchSlotType[]
      only_pending?: boolean
      target_aspect?: '1:1' | '3:4'
      preset_slot_id?: string
      preset_context?: MaterialPresetContext
      text_mode?: 'none' | 'overlay'
      text_blocks?: Array<{ type: 'title' | 'subtitle' | 'tags'; text: string }>
      ai_model?: string
      review_model?: string
      auto_review?: boolean
    },
  ): Promise<MaterialBatchJobOut> =>
    api.post(`${root(storeId)}/batch-jobs`, body),

  getLatestBatchJob: (storeId: string): Promise<MaterialBatchJobOut | null> =>
    api.get(`${root(storeId)}/batch-jobs/latest`),

  getBatchJob: (storeId: string, jobId: string): Promise<MaterialBatchJobOut> =>
    api.get(`${root(storeId)}/batch-jobs/${encodeURIComponent(jobId)}`),

  stopBatchJob: (storeId: string, jobId: string): Promise<MaterialBatchJobOut> =>
    api.post(`${root(storeId)}/batch-jobs/${encodeURIComponent(jobId)}/stop`, {}),

  resumeBatchJob: (
    storeId: string,
    jobId: string,
    body?: { only_pending?: boolean },
  ): Promise<MaterialBatchJobOut> =>
    api.post(
      `${root(storeId)}/batch-jobs/${encodeURIComponent(jobId)}/resume`,
      body ?? { only_pending: true },
    ),
}
