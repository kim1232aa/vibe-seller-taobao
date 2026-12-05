import { api } from '../../api'
import { LONG_TIMEOUT_MS } from '../../lib/requestDeadline'
import type {
  DetailCompositionRole,
  DetailHumanDecision,
  DetailModelCapability,
  DetailProject,
  DetailStudioAiModels,
  StoreItemSummary,
} from './types'

const ROOT = '/api/detail-studio'

async function parseUploadResponse<T>(r: Response, fallbackMsg: string): Promise<T> {
  if (!r.ok) {
    const err = await r.json().catch(() => ({}))
    const detail = err?.detail
    const msg =
      typeof detail === 'string'
        ? detail
        : detail?.message || `${fallbackMsg} (${r.status})`
    const error = new Error(msg) as Error & { detail?: unknown; status?: number }
    error.detail = detail
    error.status = r.status
    throw error
  }
  return r.json()
}

export function formatDetailStudioError(err: unknown): string {
  if (err && typeof err === 'object') {
    const detail = (err as { detail?: unknown }).detail
    if (typeof detail === 'string' && detail.trim()) return detail.trim()
    if (detail && typeof detail === 'object') {
      const msg = (detail as { message?: unknown }).message
      if (typeof msg === 'string' && msg.trim()) return msg.trim()
    }
  }
  return err instanceof Error ? err.message : String(err)
}

export const detailStudioApi = {
  getAiModels: (refresh = false): Promise<DetailStudioAiModels> =>
    api.get(`${ROOT}/ai-models${refresh ? '?refresh=1' : ''}`),

  getModelCapabilities: (modelId: string): Promise<DetailModelCapability> =>
    api.get(`${ROOT}/model-capabilities?model_id=${encodeURIComponent(modelId)}`),

  listStoreItems: (storeId: string): Promise<StoreItemSummary[]> =>
    api.get(`${ROOT}/store-items?store_id=${encodeURIComponent(storeId)}`),

  listProjects: (storeId?: string): Promise<DetailProject[]> =>
    api.get(
      storeId
        ? `${ROOT}/projects?store_id=${encodeURIComponent(storeId)}`
        : `${ROOT}/projects`,
    ),

  createProject: (body: {
    store_id?: string
    item_id?: string
    title?: string
    product_name?: string
    selling_points?: string[]
    preset_style?: string
    user_hints?: string
    target_width_px?: number
    default_aspect_ratio?: string
    default_resolution?: string
    ai_model?: string
    review_model?: string
    auto_review?: boolean
  }): Promise<DetailProject> => api.post(`${ROOT}/projects`, body),

  getProject: (projectId: string): Promise<DetailProject> =>
    api.get(`${ROOT}/projects/${encodeURIComponent(projectId)}`),

  updateProject: (
    projectId: string,
    body: Partial<{
      item_id: string
      title: string
      product_name: string
      selling_points: string[]
      preset_style: string
      user_hints: string
      target_width_px: number
      default_aspect_ratio: string
      default_resolution: string
      ai_model: string
      review_model: string
      auto_review: boolean
    }>,
  ): Promise<DetailProject> =>
    api.patch(`${ROOT}/projects/${encodeURIComponent(projectId)}`, body),

  deleteProject: (projectId: string): Promise<{ ok: boolean; deleted_id: string }> =>
    api.del(`${ROOT}/projects/${encodeURIComponent(projectId)}`),

  uploadReferences: async (
    projectId: string,
    files: File[],
  ): Promise<DetailProject> => {
    const form = new FormData()
    for (const file of files) {
      form.append('files', file)
    }
    const r = await fetch(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/references/upload`,
      { method: 'POST', body: form, credentials: 'include' },
    )
    return parseUploadResponse<DetailProject>(r, '上传商品参考图失败')
  },

  importReferencesFromUrls: (
    projectId: string,
    urls: string[],
  ): Promise<DetailProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/references/from-urls`,
      { urls },
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  removeReference: (projectId: string, refId: string): Promise<DetailProject> =>
    api.del(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/references/${encodeURIComponent(refId)}`,
    ),

  planSlots: (
    projectId: string,
    body: {
      use_ai_extract?: boolean
      product_name?: string
      selling_points?: string[]
      preset_style?: string
      user_hints?: string
      review_model?: string
      preserve_edited_prompts?: boolean
    },
  ): Promise<DetailProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/plan`,
      body,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  updateSlot: (
    projectId: string,
    slotId: string,
    body: {
      prompt?: string
      aspect_ratio?: string
      resolution?: string
      ref_image_index?: number
    },
  ): Promise<DetailProject> =>
    api.put(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/slots/${encodeURIComponent(slotId)}`,
      body,
    ),

  batchUpdateSlotSizes: (
    projectId: string,
    body: {
      aspect_ratio: string
      resolution?: string
      slot_ids?: string[]
    },
  ): Promise<DetailProject> =>
    api.put(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/slots/batch-size`,
      body,
    ),

  refineSlot: (
    projectId: string,
    slotId: string,
    body: { feedback?: string; review_model?: string },
  ): Promise<DetailProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/slots/${encodeURIComponent(slotId)}/refine`,
      body,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  generateSlot: (
    projectId: string,
    slotId: string,
    body: {
      prompt?: string
      aspect_ratio?: string
      resolution?: string
      ref_image_index?: number
      target_width_px?: number
      ai_model?: string
      review_model?: string
      auto_review?: boolean
    },
  ): Promise<DetailProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/slots/${encodeURIComponent(slotId)}/generate`,
      body,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  reviewSlot: (
    projectId: string,
    slotId: string,
    reviewModel?: string,
  ): Promise<DetailProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/slots/${encodeURIComponent(slotId)}/review`,
      { review_model: reviewModel || undefined },
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  humanReviewSlot: (
    projectId: string,
    slotId: string,
    body: {
      decision: DetailHumanDecision
      note?: string
      checklist?: Record<string, boolean>
    },
  ): Promise<DetailProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/slots/${encodeURIComponent(slotId)}/human-review`,
      body,
    ),

  batchGenerate: (
    projectId: string,
    body: {
      slot_ids?: string[]
      only_pending?: boolean
      only_failed?: boolean
      concurrency?: number
      target_width_px?: number
      resolution?: string
      ai_model?: string
      review_model?: string
      auto_review?: boolean
      wait?: boolean
    },
  ): Promise<DetailProject> =>
    api.post(
      `${ROOT}/projects/${encodeURIComponent(projectId)}/generate-batch`,
      body,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  stopBatch: (projectId: string): Promise<DetailProject> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/stop`, {}),

  uploadComposition: async (projectId: string, role: DetailCompositionRole, file: File): Promise<DetailProject> => {
    const form = new FormData()
    form.append('file', file)
    const response = await fetch(`${ROOT}/projects/${encodeURIComponent(projectId)}/composition/${role}`, {
      method: 'PUT', credentials: 'include', body: form,
    })
    return parseUploadResponse(response, '上传详情组合素材失败')
  },

  removeComposition: (projectId: string, role: DetailCompositionRole): Promise<DetailProject> =>
    api.del(`${ROOT}/projects/${encodeURIComponent(projectId)}/composition/${role}`),

  exportSlicedUrl: (projectId: string, height: number, approvedOnly = false): string =>
    `${ROOT}/projects/${encodeURIComponent(projectId)}/export.zip?layout=sliced&slice_height_px=${height}&approved_only=${approvedOnly ? 1 : 0}`,

  exportZipUrl: (projectId: string, approvedOnly = false): string =>
    `${ROOT}/projects/${encodeURIComponent(projectId)}/export.zip${approvedOnly ? '?approved_only=1' : ''}`,
}
