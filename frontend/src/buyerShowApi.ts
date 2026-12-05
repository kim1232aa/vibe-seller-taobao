import { api } from './api'
import type {
  BuyerShowAiModels,
  BuyerShowBatchGenerateResponse,
  BuyerShowColorLibrary,
  BuyerShowColorMatchPreview,
  BuyerShowDrawCount,
  BuyerShowEngineMode,
  BuyerShowFolderEntry,
  BuyerShowFolderImport,
  BuyerShowHumanDecision,
  BuyerShowMode,
  BuyerShowProductProfile,
  BuyerShowStatus,
  BuyerShowTask,
} from './buyerShowTypes'
import { LONG_TIMEOUT_MS } from './lib/requestDeadline'

const ROOT = '/api/buyershow'

interface BuyerShowUploadOptions {
  enable_fission?: boolean
  mode?: BuyerShowMode
  engine_mode?: BuyerShowEngineMode
  aspect_ratio?: '9:16' | '16:9'
  draw_count?: BuyerShowDrawCount
  custom_prompt?: string
  ai_model?: string
  review_model?: string
}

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

export function formatBuyerShowError(err: unknown): string {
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

export const buyerShowApi = {
  getAiModels: (refresh = false): Promise<BuyerShowAiModels> =>
    api.get(`${ROOT}/ai-models${refresh ? '?refresh=1' : ''}`),

  getStatus: (): Promise<BuyerShowStatus> => api.get(`${ROOT}/status`),

  stopTasks: (): Promise<{ ok: boolean; stop_epoch: number; msg: string }> =>
    api.post(`${ROOT}/stop`, {}),

  startTasks: (): Promise<{ ok: boolean; stop_epoch: number }> =>
    api.post(`${ROOT}/start`, {}),

  getProfile: (): Promise<BuyerShowProductProfile> => api.get(`${ROOT}/profile`),

  saveProfile: (product_profile: BuyerShowProductProfile): Promise<BuyerShowProductProfile> =>
    api.put(`${ROOT}/profile`, { product_profile }),

  identifyProduct: (body: {
    source_image_id?: string
    color_id?: string
    review_model?: string
  }): Promise<BuyerShowProductProfile> =>
    api.post(`${ROOT}/identify-product`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  getColors: (): Promise<BuyerShowColorLibrary> => api.get(`${ROOT}/colors`),

  matchColorPreview: (detectedText: string, count: 1 | 2): Promise<BuyerShowColorMatchPreview> =>
    api.post(`${ROOT}/colors/match-preview`, { detected_text: detectedText, count }),

  addColorQueue: (body: {
    name: string
    color_id?: string
    folder?: string
  }): Promise<BuyerShowColorLibrary> => api.post(`${ROOT}/colors`, body),

  deleteColorQueue: (colorId: string): Promise<BuyerShowColorLibrary> =>
    api.del(`${ROOT}/colors/${encodeURIComponent(colorId)}`),

  uploadColorImages: async (
    colorId: string,
    files: File[],
  ): Promise<BuyerShowColorLibrary> => {
    const form = new FormData()
    for (const file of files) {
      form.append('files', file)
    }
    const r = await fetch(`${ROOT}/colors/${encodeURIComponent(colorId)}/images`, {
      method: 'POST',
      body: form,
      credentials: 'include',
    })
    return parseUploadResponse<BuyerShowColorLibrary>(r, '上传色系参考图失败')
  },

  deleteColorImage: (colorId: string, index: number): Promise<BuyerShowColorLibrary> =>
    api.del(`${ROOT}/colors/${encodeURIComponent(colorId)}/images?index=${index}`),

  scanColorFolder: (colorId: string, folder: string): Promise<BuyerShowColorLibrary> =>
    api.post(`${ROOT}/colors/${encodeURIComponent(colorId)}/scan`, { folder }),

  listTasks: (): Promise<BuyerShowTask[]> => api.get(`${ROOT}/tasks`),

  getTask: (taskId: string): Promise<BuyerShowTask> =>
    api.get(`${ROOT}/tasks/${encodeURIComponent(taskId)}`),

  uploadTasks: async (
    files: File[],
    opts?: BuyerShowUploadOptions,
  ): Promise<BuyerShowTask[]> => {
    const form = new FormData()
    for (const file of files) {
      form.append('files', file)
    }
    if (opts?.enable_fission) form.append('enable_fission', 'true')
    if (opts?.mode) form.append('mode', opts.mode)
    if (opts?.engine_mode) form.append('engine_mode', opts.engine_mode)
    if (opts?.aspect_ratio) form.append('aspect_ratio', opts.aspect_ratio)
    if (opts?.draw_count) form.append('draw_count', opts.draw_count)
    if (opts?.custom_prompt) form.append('custom_prompt', opts.custom_prompt)
    if (opts?.ai_model) form.append('ai_model', opts.ai_model)
    if (opts?.review_model) form.append('review_model', opts.review_model)
    const r = await fetch(`${ROOT}/tasks/upload`, {
      method: 'POST',
      body: form,
      credentials: 'include',
    })
    return parseUploadResponse<BuyerShowTask[]>(r, '上传买家秀原图失败')
  },

  importFolder: async (
    files: File[],
    options: BuyerShowUploadOptions,
  ): Promise<BuyerShowFolderImport[]> => {
    const form = new FormData()
    form.append('options', JSON.stringify(options))
    for (const file of files) {
      form.append('files', file)
      form.append('paths', file.webkitRelativePath)
    }
    const response = await fetch(`${ROOT}/tasks/folder-import`, {
      method: 'POST', body: form, credentials: 'include',
    })
    return parseUploadResponse(response, '目录导入失败')
  },

  exportFolder: async (body: {
    directory?: string; keep_structure: boolean; entries: BuyerShowFolderEntry[]
  }): Promise<Blob> => {
    const response = await fetch(`${ROOT}/tasks/folder-export.zip`, {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
    if (!response.ok) await parseUploadResponse<never>(response, '目录素材导出失败')
    return response.blob()
  },

  reverseTask: (
    taskId: string,
    opts?: { reviewModel?: string; engineMode?: BuyerShowEngineMode },
  ): Promise<BuyerShowTask> =>
    api.post(
      `${ROOT}/tasks/${encodeURIComponent(taskId)}/reverse`,
      {
        engine_mode: opts?.engineMode ?? 'gateway',
        review_model: opts?.reviewModel || undefined,
      },
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  generateTask: (
    taskId: string,
    body: {
      mode?: BuyerShowMode
      engine_mode?: BuyerShowEngineMode
      aspect_ratio?: '9:16' | '16:9'
      draw_count?: BuyerShowDrawCount
      custom_prompt?: string
      ai_model?: string
      review_model?: string
      color_id?: string
      force_reverse?: boolean
      enable_fission?: boolean
      product_profile?: BuyerShowProductProfile
    },
  ): Promise<BuyerShowTask> =>
    api.post(`${ROOT}/tasks/${encodeURIComponent(taskId)}/generate`, body, {
      timeoutMs: body.enable_fission ? 45 * 60_000 : LONG_TIMEOUT_MS,
    }),

  regenerateTask: (
    taskId: string,
    body: {
      mode?: BuyerShowMode
      engine_mode?: BuyerShowEngineMode
      aspect_ratio?: '9:16' | '16:9'
      draw_count?: BuyerShowDrawCount
      custom_prompt?: string
      ai_model?: string
      review_model?: string
      color_id?: string
      force_reverse?: boolean
      enable_fission?: boolean
      product_profile?: BuyerShowProductProfile
    },
  ): Promise<BuyerShowTask> =>
    api.post(`${ROOT}/tasks/${encodeURIComponent(taskId)}/regenerate`, body, {
      timeoutMs: body.enable_fission ? 45 * 60_000 : LONG_TIMEOUT_MS,
    }),

  trimBorders: (taskId: string): Promise<{ ok: boolean; trimmed_count: number; task: BuyerShowTask }> =>
    api.post(`${ROOT}/tasks/${encodeURIComponent(taskId)}/trim-borders`, {}),

  humanReview: (
    taskId: string,
    body: { decision: BuyerShowHumanDecision; note?: string },
  ): Promise<BuyerShowTask> =>
    api.post(`${ROOT}/tasks/${encodeURIComponent(taskId)}/human-review`, body),

  exportZipUrl: (taskId: string): string =>
    `${ROOT}/tasks/${encodeURIComponent(taskId)}/export.zip`,

  batchGenerate: (body: {
    task_ids: string[]
    concurrency?: number
    batch_limit?: number
    circuit_breaker_threshold?: number
    mode?: BuyerShowMode
    engine_mode?: BuyerShowEngineMode
    aspect_ratio?: '9:16' | '16:9'
    draw_count?: BuyerShowDrawCount
    custom_prompt?: string
    ai_model?: string
    review_model?: string
    color_id?: string
    force_reverse?: boolean
    enable_fission?: boolean
    product_profile?: BuyerShowProductProfile
  }): Promise<BuyerShowBatchGenerateResponse> =>
    api.post(`${ROOT}/tasks/batch-generate`, body, { timeoutMs: body.enable_fission ? 45 * 60_000 * Math.ceil(body.task_ids.length / (body.concurrency || 1)) : LONG_TIMEOUT_MS }),

  batchDeleteTasks: (taskIds: string[]): Promise<{ ok: boolean; deleted_ids: string[]; deleted_count: number }> =>
    api.post(`${ROOT}/tasks/batch-delete`, { task_ids: taskIds }),

  deleteTask: (taskId: string): Promise<{ ok: boolean; deleted_id: string }> =>
    api.del(`${ROOT}/tasks/${encodeURIComponent(taskId)}`),
}
