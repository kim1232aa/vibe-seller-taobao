import { api } from '../../api'
import { LONG_TIMEOUT_MS } from '../../lib/requestDeadline'
import type { ReferenceImageUsage, ReferenceStrengths } from './referenceControl'
import type {
  AssistantAskResponse,
  CanvasEdge,
  CanvasNode,
  CanvasNodeGenerateResponse,
  CanvasNodePreview,
  CanvasProject,
  CanvasSummary,
  CanvasViewport,
  FreeStudioCapabilities,
  FreeStudioMode,
  FreeStudioModelsResponse,
  FreeStudioSessionDetail,
  FreeStudioSessionSummary,
  HistoryImageItem,
  ImageEditResult,
  ImageSourceRefInput,
  ImageSplitResult,
  PromptLibraryInput,
  PromptLibraryItem,
  ReferenceAsset,
  ReplyContext,
  TurnActionResponse,
} from './types'

const ROOT = '/api/free-studio'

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

export function formatFreeStudioError(err: unknown): string {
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

export const freeStudioApi = {
  getModels: (refresh = false): Promise<FreeStudioModelsResponse> =>
    api.get(`${ROOT}/models${refresh ? '?refresh=1' : ''}`),

  listPrompts: (signal?: AbortSignal): Promise<PromptLibraryItem[]> =>
    api.get(`${ROOT}/prompts`, { signal }),

  savePrompt: (body: PromptLibraryInput, id?: string): Promise<PromptLibraryItem> =>
    id ? api.put(`${ROOT}/prompts/${encodeURIComponent(id)}`, body) : api.post(`${ROOT}/prompts`, body),

  deletePrompt: (id: string): Promise<{ ok: boolean }> =>
    api.del(`${ROOT}/prompts/${encodeURIComponent(id)}`),

  listSessions: (): Promise<FreeStudioSessionSummary[]> => api.get(`${ROOT}/sessions`),

  getSession: (sessionId: string): Promise<FreeStudioSessionDetail> =>
    api.get(`${ROOT}/sessions/${encodeURIComponent(sessionId)}`),

  renameSession: (sessionId: string, title: string): Promise<FreeStudioSessionDetail> =>
    api.patch(`${ROOT}/sessions/${encodeURIComponent(sessionId)}`, { title }),

  deleteSession: (sessionId: string): Promise<{ ok: boolean }> =>
    api.del(`${ROOT}/sessions/${encodeURIComponent(sessionId)}`),

  clearSessions: (): Promise<{ ok: boolean; removed: number }> =>
    api.del(`${ROOT}/sessions`),

  uploadReferences: async (
    files: File[],
    usage: ReferenceImageUsage = 'general',
  ): Promise<ReferenceAsset[]> => {
    const form = new FormData()
    for (const file of files) {
      form.append('files', file)
    }
    form.append('usage', usage)
    const r = await fetch(`${ROOT}/references`, {
      method: 'POST',
      body: form,
      credentials: 'include',
    })
    return parseUploadResponse<ReferenceAsset[]>(r, '上传参考图失败')
  },

  createReferenceFromImage: (body: {
    session_id: string
    turn_id: string
    image_id: string
    usage?: ReferenceImageUsage
  }): Promise<ReferenceAsset> => api.post(`${ROOT}/references/from-image`, body),

  createTurn: (body: {
    session_id?: string | null
    title?: string
    prompt?: string
    prompt_template_id?: string
    model?: string
    mode?: FreeStudioMode
    output_size: string
    aspect_ratio: string
    count: number
    references?: Array<{ ref_id: string; usage: ReferenceImageUsage; name?: string }>
    reference_strengths?: ReferenceStrengths
    reply_context?: ReplyContext | null
  }): Promise<TurnActionResponse> =>
    api.post(`${ROOT}/turns`, body, { timeoutMs: LONG_TIMEOUT_MS }),

  deleteTurn: (
    sessionId: string,
    turnId: string,
    part: 'all' | 'prompt' | 'results' = 'all',
  ): Promise<FreeStudioSessionDetail> =>
    api.del(
      `${ROOT}/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}?part=${part}`,
    ),

  regenerateTurn: (sessionId: string, turnId: string): Promise<TurnActionResponse> =>
    api.post(
      `${ROOT}/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/regenerate`,
      {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  cancelTurn: (sessionId: string, turnId: string): Promise<FreeStudioSessionDetail> =>
    api.post(
      `${ROOT}/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/cancel`,
      {},
    ),

  retryImage: (
    sessionId: string,
    turnId: string,
    imageId: string,
  ): Promise<TurnActionResponse> =>
    api.post(
      `${ROOT}/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/images/${encodeURIComponent(imageId)}/retry`,
      {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  getCapabilities: (): Promise<FreeStudioCapabilities> => api.get(`${ROOT}/capabilities`),

  listReferences: (): Promise<ReferenceAsset[]> => api.get(`${ROOT}/references`),

  listHistoryImages: (sessionId?: string | null, limit = 80): Promise<HistoryImageItem[]> => {
    const qs = new URLSearchParams({ limit: String(limit) })
    if (sessionId) qs.set('session_id', sessionId)
    return api.get(`${ROOT}/history-images?${qs.toString()}`)
  },

  listCanvases: (): Promise<CanvasSummary[]> => api.get(`${ROOT}/canvases`),

  createCanvas: (body: {
    title?: string
    session_id?: string | null
    viewport?: CanvasViewport
    nodes?: CanvasNode[]
    edges?: CanvasEdge[]
  }): Promise<CanvasProject> => api.post(`${ROOT}/canvases`, body),

  getCanvas: (canvasId: string): Promise<CanvasProject> =>
    api.get(`${ROOT}/canvases/${encodeURIComponent(canvasId)}`),

  saveCanvas: (
    canvasId: string,
    body: {
      title?: string
      session_id?: string | null
      viewport?: CanvasViewport
      nodes: CanvasNode[]
      edges: CanvasEdge[]
    },
  ): Promise<CanvasProject> =>
    api.put(`${ROOT}/canvases/${encodeURIComponent(canvasId)}`, body),

  deleteCanvas: (canvasId: string): Promise<{ ok: boolean }> =>
    api.del(`${ROOT}/canvases/${encodeURIComponent(canvasId)}`),

  exportCanvasZipUrl: (canvasId: string): string =>
    `${ROOT}/canvases/${encodeURIComponent(canvasId)}/export.zip`,

  importCanvas: async (file: File): Promise<CanvasProject> => {
    const form = new FormData()
    form.append('file', file)
    const r = await fetch(`${ROOT}/canvases/import`, {
      method: 'POST',
      body: form,
      credentials: 'include',
    })
    return parseUploadResponse<CanvasProject>(r, '导入画布项目失败')
  },

  previewCanvasNode: (
    canvasId: string,
    nodeId: string,
    draft?: { nodes: CanvasNode[]; edges: CanvasEdge[]; viewport: CanvasViewport },
  ): Promise<CanvasNodePreview> =>
    api.post(
      `${ROOT}/canvases/${encodeURIComponent(canvasId)}/nodes/${encodeURIComponent(nodeId)}/preview`,
      draft ?? {},
    ),

  generateCanvasNode: (
    canvasId: string,
    nodeId: string,
    body: {
      nodes?: CanvasNode[]
      edges?: CanvasEdge[]
      viewport?: CanvasViewport
      confirmed: boolean
      wait?: boolean
    },
  ): Promise<CanvasNodeGenerateResponse> =>
    api.post(
      `${ROOT}/canvases/${encodeURIComponent(canvasId)}/nodes/${encodeURIComponent(nodeId)}/generate`,
      body,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),

  editCrop: (
    body: ImageSourceRefInput & {
      x: number
      y: number
      width: number
      height: number
      normalized?: boolean
    },
  ): Promise<ImageEditResult> => api.post(`${ROOT}/edits/crop`, body),

  editRotate: (
    body: ImageSourceRefInput & {
      angle: number
      flip_x?: boolean
      flip_y?: boolean
      fill_white?: boolean
    },
  ): Promise<ImageEditResult> => api.post(`${ROOT}/edits/rotate`, body),

  editResize: (
    body: ImageSourceRefInput & { width: number; height: number },
  ): Promise<ImageEditResult> => api.post(`${ROOT}/edits/resize`, body),

  editSplit: (
    body: ImageSourceRefInput & { mode: 'grid' | 'triptych'; cols?: number; rows?: number },
  ): Promise<ImageSplitResult> => api.post(`${ROOT}/edits/split`, body),

  editWhiteBg: (
    body: ImageSourceRefInput & { action: 'cutout' | 'purify'; tolerance?: number },
  ): Promise<ImageEditResult> => api.post(`${ROOT}/edits/white-bg`, body),

  editAdjust: (
    body: ImageSourceRefInput & {
      brightness?: number
      contrast?: number
      saturation?: number
      sharpness?: number
    },
  ): Promise<ImageEditResult> => api.post(`${ROOT}/edits/adjust`, body),

  editComposite: (body: {
    base: ImageSourceRefInput
    overlay_ref_id?: string | null
    overlay_data_url?: string | null
    x?: number
    y?: number
    scale?: number
    opacity?: number
    usage?: ReferenceImageUsage
    name?: string
  }): Promise<ImageEditResult> => api.post(`${ROOT}/edits/composite`, body),

  editMask: (body: {
    source: ImageSourceRefInput
    mask_data_url: string
    usage?: ReferenceImageUsage
    name?: string
  }): Promise<ImageEditResult> => api.post(`${ROOT}/edits/mask`, body),

  getReferencePsdUrl: (refId: string): string =>
    `${ROOT}/references/${encodeURIComponent(refId)}/psd`,

  getOutputPsdUrl: (sessionId: string, turnId: string, imageId: string): string =>
    `${ROOT}/images/${encodeURIComponent(sessionId)}/${encodeURIComponent(turnId)}/${encodeURIComponent(imageId)}/psd`,

  assistantAsk: (body: {
    mode: 'ask' | 'image'
    message: string
    node_context?: string
  }): Promise<AssistantAskResponse> => api.post(`${ROOT}/assistant/ask`, body),
}
