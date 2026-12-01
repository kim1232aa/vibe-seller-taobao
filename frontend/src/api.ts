// ─── API helpers ─────────────────────────────────────
// Centralized fetch wrapper. On 401 we fire a single window-level
// `auth:expired` event so any view/button that hits an expired
// session redirects to the login screen — no per-caller handling
// needed (App.tsx listens once and clears auth state).
import type {
  ApiToken,
  CreatedApiToken,
  WorkbenchListResponse,
  ScanResponse,
  ScanJobOut,
  WorkbenchItemOut,
  CandidateOut,
  GenerateRequestBody,
  AIReviewRequest,
  AIReviewResponse,
  AIReviewResult,
  SlotAIReviewItem,
  RetryRequest,
  WritebackActionResponse,
  WritebackPlanResponse,
  AttachCandidateRequest,
  BatchJobOut,
  HumanReviewRequest,
  WritebackRequestBody,
  ReadbackRequestBody,
  CollectItemResponse,
  CollectRecordsListResponse,
  CollectedItemDetail,
  PublishPreviewResponse,
  PublishExecuteResponse,
  PublishRecordOut,
  WarehousePrepareRequest,
  WarehousePrepareResponse,
  WarehouseExecuteRequest,
  WarehouseExecuteResponse,
} from './types'
import {
  DEFAULT_TIMEOUT_MS,
  LONG_TIMEOUT_MS,
  RequestTimeoutError,
  type RequestOptions,
} from './lib/requestDeadline'
import { apiRouteShape, sendEvent } from './lib/telemetry'
import { FrontendEvent } from './lib/telemetryEvents'

export const AUTH_EXPIRED_EVENT = 'auth:expired'

const handleResponse = async (r: Response) => {
  if (r.status === 401) {
    window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
    throw new Error('unauthorized')
  }
  if (!r.ok) {
    const err = await r.json().catch(() => ({}))
    const detail = err.detail
    // Preserve the structured ``detail`` object so callers can branch
    // on ``err.detail.code``.
    // Stringify only when ``detail`` is already a string / missing.
    const msg = typeof detail === 'string' && detail
      ? detail
      : `Request failed (${r.status})`
    const e = new Error(msg) as Error & { detail?: unknown; status?: number }
    e.detail = detail
    e.status = r.status
    throw e
  }
  return r.json()
}

// Friendly message for a failed store-create (POST /api/stores). Shows the
// backend detail verbatim — a create 409 names the existing store whose
// folder slug collides (distinct display names can reduce to the same
// on-disk slug), which a generic "name taken" hid. Pure (no alert) so the
// UI layer decides how to surface it.
export function storeCreateError(
  e: unknown,
  t: (k: string, o?: Record<string, unknown>) => string,
): string {
  const msg = e instanceof Error ? e.message : ''
  return t('settings.createStoreFailed', { msg })
}

const jsonInit = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: body ? JSON.stringify(body) : undefined,
  credentials: 'include',
})

// Every request carries a deadline — see lib/requestDeadline.ts.
async function request(
  url: string,
  init: RequestInit,
  opts?: RequestOptions & { signal?: AbortSignal },
) {
  const ms = opts?.timeoutMs ?? DEFAULT_TIMEOUT_MS
  const ctrl = new AbortController()
  let timedOut = false
  const timer = setTimeout(() => { timedOut = true; ctrl.abort() }, ms)

  if (opts?.signal) {
    if (opts.signal.aborted) {
      ctrl.abort()
    } else {
      opts.signal.addEventListener('abort', () => ctrl.abort(), { once: true })
    }
  }

  try {
    // The deadline covers the body too: a server can send headers and
    // then stall mid-body.
    return await handleResponse(await fetch(url, { ...init, signal: ctrl.signal }))
  } catch (e) {
    const status = (e as { status?: number })?.status
    const kind = timedOut ? 'timeout'
      : e instanceof TypeError ? 'network'
        : status !== undefined && status >= 500 ? 'http_5xx' : null
    if (kind) reportFailure(url, init.method ?? 'GET', kind, ms)
    if (timedOut) throw new RequestTimeoutError(url, ms)
    throw e
  } finally {
    clearTimeout(timer)
  }
}

function reportFailure(url: string, method: string, kind: string, ms: number) {
  try {
    const path = new URL(url, window.location.origin).pathname
    if (path.startsWith('/api/telemetry')) return
    sendEvent(FrontendEvent.API_REQUEST_FAILED, {
      path: apiRouteShape(path).split('/').slice(0, 5).join('/'),
      method,
      kind,
      timeout_ms: ms,
    })
  } catch {
    // ignore
  }
}

export const api = {
  get: (url: string, opts?: RequestOptions & { signal?: AbortSignal }) =>
    request(url, { credentials: 'include' }, opts),
  post: (url: string, body?: unknown, opts?: RequestOptions & { signal?: AbortSignal }) =>
    request(url, jsonInit('POST', body), opts),
  put: (url: string, body?: unknown, opts?: RequestOptions & { signal?: AbortSignal }) =>
    request(url, jsonInit('PUT', body), opts),
  patch: (url: string, body?: unknown, opts?: RequestOptions & { signal?: AbortSignal }) =>
    request(url, jsonInit('PATCH', body), opts),
  del: (url: string, opts?: RequestOptions & { signal?: AbortSignal }) =>
    request(url, { method: 'DELETE', credentials: 'include' }, opts),
}

// ─── API tokens (external-agent access) ───────────────
// Typed wrappers over the generic `api` helper: a caller that mints
// or revokes a token should not have to re-declare the response
// shape, and the shapes live with the rest of the types.
export const apiTokens = {
  /** Tokens owned by the signed-in user. Never includes the
   *  plaintext — only the display prefix. */
  list: (): Promise<ApiToken[]> => api.get('/api/auth/tokens'),
  /** Mint a token. `expiresInDays` null = never expires. The
   *  plaintext `token` is returned by this call and by no other. */
  create: (
    name: string,
    expiresInDays: number | null,
  ): Promise<CreatedApiToken> =>
    api.post('/api/auth/tokens', {
      name,
      expires_in_days: expiresInDays,
    }),
  /** Revoke a token. */
  revoke: (id: string): Promise<void> => api.del(`/api/auth/tokens/${id}`),
}

// ─── Stored-secret reveal (admin only) ────────────────
// Every list/get returns secrets masked, for every caller; this is
// the one endpoint that hands the stored value out — admin session
// only (members and every API token are refused server-side). Used
// by SecretReveal's Show/Copy buttons next to masked fields.
export const revealSecret = (
  resource: string,
  id: string,
  field: string,
): Promise<{ resource: string; id: string; field: string; value: string }> =>
  api.post('/api/secrets/reveal', { resource, id, field })

/**
 * Upload one attachment into a task's workspace.
 *
 * Multipart, so it can't go through `api.post` (which sets a JSON
 * content-type). It still has to REJECT on a non-2xx: a raw `fetch`
 * resolves on 4xx/5xx, and an unchecked upload let the deferred launch
 * proceed with the file missing from the workspace — the agent then asks
 * for an image the user already attached.
 */
export const uploadTaskAttachment = async (taskId: string, file: File) => {
  const form = new FormData()
  form.append('file', file)
  const r = await fetch(`/api/attachments/${taskId}`, { method: 'POST', body: form, credentials: 'include' })
  if (!r.ok) throw new Error(`upload failed (${r.status})`)
}

// ─── 3:4 Main Image Workbench API (Strictly aligned with M14 Router) ───
export type Main34AiGenerationMode = NonNullable<GenerateRequestBody['ai_mode']> | 'outpaint'
type Main34GenerationBody<T> = Omit<T, 'ai_mode' | 'ai_modes'> & {
  ai_mode?: Main34AiGenerationMode
  ai_modes?: Record<string, Main34AiGenerationMode>
}

export const main34Api = {
  /** The model ids the server actually accepts, from its own catalogue. */
  getAiModels: (storeId: string): Promise<Main34AiModels> =>
    api.get(`/api/stores/${storeId}/main-3-4/ai-models`),
  openChallenge: (
    storeId: string,
  ): Promise<{ opened: boolean; url?: string | null; reason?: string | null }> =>
    api.post(`/api/stores/${storeId}/captcha/solve?mode=manual`, {}),
  challengeStatus: (
    storeId: string,
  ): Promise<{ challenged: boolean; cleared: boolean; reason?: string | null }> =>
    api.get(`/api/stores/${storeId}/captcha/status`),
  solveCaptcha: (
    storeId: string,
  ): Promise<{ cleared: boolean; reason?: string | null; x5sec_changed?: boolean }> =>
    api.post(`/api/stores/${storeId}/captcha/solve`, {}),

  getItems: (
    storeId: string,
    params?: {
      status?: string
      shelf_status?: string
      q?: string
      limit?: number
      offset?: number
      signal?: AbortSignal
    },
  ): Promise<WorkbenchListResponse> => {
    const qs = new URLSearchParams()
    if (params?.status && params.status !== 'all') qs.set('status', params.status)
    if (params?.shelf_status && params.shelf_status !== 'all') qs.set('shelf_status', params.shelf_status)
    if (params?.q) qs.set('q', params.q)
    if (params?.limit !== undefined) qs.set('limit', String(params.limit))
    if (params?.offset !== undefined) qs.set('offset', String(params.offset))
    const query = qs.toString() ? `?${qs.toString()}` : ''
    return api.get(`/api/stores/${storeId}/main-3-4/items${query}`, { signal: params?.signal })
  },
  scan: (
    storeId: string,
    items: unknown[] = [],
    options?: { mode?: 'auto' | 'mtop' | 'cdp'; start_page?: number; resume?: boolean },
  ): Promise<ScanResponse> =>
    api.post(`/api/stores/${storeId}/main-3-4/scan`, {
      items,
      mode: options?.mode ?? 'auto',
      ...(options?.start_page !== undefined ? { start_page: options.start_page } : {}),
      ...(options?.resume !== undefined ? { resume: options.resume } : {}),
    }),
  createScanJob: (
    storeId: string,
    options?: { mode?: 'auto' | 'mtop' | 'cdp'; start_page?: number; resume?: boolean },
  ): Promise<ScanJobOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/scan-jobs`, {
      mode: options?.mode ?? 'auto',
      ...(options?.start_page !== undefined ? { start_page: options.start_page } : {}),
      ...(options?.resume !== undefined ? { resume: options.resume } : {}),
    }),
  getLatestScanJob: (storeId: string): Promise<ScanJobOut | null> =>
    api.get(`/api/stores/${storeId}/main-3-4/scan-jobs/latest`),
  getScanJob: (storeId: string, jobId: string): Promise<ScanJobOut> =>
    api.get(`/api/stores/${storeId}/main-3-4/scan-jobs/${jobId}`),
  cancelScanJob: (storeId: string, jobId: string): Promise<ScanJobOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/scan-jobs/${jobId}/cancel`, {}),
  createBatchJob: (
    storeId: string,
    // Snake_case only. Pass the toolbar state through buildMain34MethodBody
    // first; a camelCase key here is a type error, not a silent no-op.
    body: {
      item_ids: string[]
    } & Main34MethodBody & {
      review_model?: string
    },
  ): Promise<BatchJobOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/batch-jobs`, body),
  getBatchJob: (storeId: string, jobId: string): Promise<BatchJobOut> =>
    api.get(`/api/stores/${storeId}/main-3-4/batch-jobs/${jobId}`),
  getLatestBatchJob: (storeId: string): Promise<BatchJobOut | null> =>
    api.get(`/api/stores/${storeId}/main-3-4/batch-jobs/latest`),
  cancelBatchJob: (storeId: string, jobId: string): Promise<BatchJobOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/batch-jobs/${jobId}/cancel`, {}),
  resumeBatchJob: (storeId: string, jobId: string): Promise<BatchJobOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/batch-jobs/${jobId}/resume`, {}),
  generate: (
    storeId: string,
    itemId: string,
    body?: Main34GenerationBody<GenerateRequestBody>,
  ): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/generate`, body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  attachCandidate: (
    storeId: string,
    itemId: string,
    body: AttachCandidateRequest,
  ): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/candidates`, body),
  aiReview: (
    storeId: string,
    itemId: string,
    body?: AIReviewRequest,
  ): Promise<AIReviewResponse> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/ai-review`, body || {}, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  retry: (
    storeId: string,
    itemId: string,
    body?: Main34GenerationBody<RetryRequest>,
  ): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/retry`, body || {}, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  // Un-parks an item stuck in generating / ai_reviewing. 409 while it is
  // still younger than the server's minimum age.
  resetStuck: (storeId: string, itemId: string): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/reset`, {}),
  uploadSlotImage: async (
    storeId: string,
    itemId: string,
    slotIndex: number,
    file: File,
    options?: {
      autoReview?: boolean
      targetAspect?: '1:1' | '3:4'
      referenceSlots?: number[]
      onProgress?: (percent: number) => void
      signal?: AbortSignal
    },
  ): Promise<CandidateOut> => {
    const params = new URLSearchParams()
    if (options?.autoReview) params.set('auto_review', 'true')
    if (options?.targetAspect) params.set('target_aspect', options.targetAspect)
    if (options?.referenceSlots?.length) {
      params.set('reference_slots', options.referenceSlots.join(','))
    }
    const qs = params.toString()
    const url = `/api/stores/${storeId}/main-3-4/items/${itemId}/slots/${slotIndex}/upload${qs ? `?${qs}` : ''}`
    const form = new FormData()
    form.append('file', file)

    const isMockedFetch = Boolean((globalThis.fetch as { mock?: unknown })?.mock)
    if (options?.onProgress && typeof XMLHttpRequest !== 'undefined' && !isMockedFetch) {
      return await new Promise<CandidateOut>((resolve, reject) => {
        const xhr = new XMLHttpRequest()
        xhr.open('POST', url, true)
        xhr.withCredentials = true
        xhr.timeout = LONG_TIMEOUT_MS

        const onAbort = () => xhr.abort()
        options.signal?.addEventListener('abort', onAbort, { once: true })

        xhr.upload.onprogress = evt => {
          if (evt.lengthComputable && evt.total > 0) {
            options.onProgress?.(Math.min(99, Math.round((evt.loaded / evt.total) * 100)))
          }
        }
        xhr.onload = () => {
          options.signal?.removeEventListener('abort', onAbort)
          if (xhr.status === 401) {
            window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
            reject(new Error('unauthorized'))
            return
          }
          let parsed: Record<string, unknown> = {}
          try {
            parsed = xhr.responseText ? (JSON.parse(xhr.responseText) as Record<string, unknown>) : {}
          } catch {
            parsed = {}
          }
          if (xhr.status < 200 || xhr.status >= 300) {
            const detail = parsed.detail
            const msg = typeof detail === 'string' && detail
              ? detail
              : `Request failed (${xhr.status})`
            const e = new Error(msg) as Error & { detail?: unknown; status?: number }
            e.detail = detail
            e.status = xhr.status
            reject(e)
            return
          }
          options.onProgress?.(100)
          resolve(parsed as unknown as CandidateOut)
        }
        xhr.onerror = () => {
          options.signal?.removeEventListener('abort', onAbort)
          reject(new TypeError('Network error during upload'))
        }
        xhr.ontimeout = () => {
          options.signal?.removeEventListener('abort', onAbort)
          reject(new RequestTimeoutError(url, LONG_TIMEOUT_MS))
        }
        xhr.onabort = () => {
          options.signal?.removeEventListener('abort', onAbort)
          reject(new DOMException('Upload aborted', 'AbortError'))
        }
        xhr.send(form)
      })
    }

    options?.onProgress?.(15)
    const res = await request(
      url,
      { method: 'POST', body: form, credentials: 'include' },
      { timeoutMs: LONG_TIMEOUT_MS, signal: options?.signal },
    )
    options?.onProgress?.(100)
    return res as CandidateOut
  },
  withdrawSlotCandidate: (
    storeId: string,
    itemId: string,
    slotIndex: number,
    targetAspect?: '1:1' | '3:4',
  ): Promise<WorkbenchItemOut> =>
    api.del(`/api/stores/${storeId}/main-3-4/items/${itemId}/slots/${slotIndex}/candidate${
      targetAspect ? `?${new URLSearchParams({ target_aspect: targetAspect })}` : ''
    }`),
  clearItemCandidates: (storeId: string, itemId: string): Promise<WorkbenchItemOut> =>
    api.del(`/api/stores/${storeId}/main-3-4/items/${itemId}/candidates`),
  skip: (storeId: string, itemId: string): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/skip`),
  submitHumanReview: (
    storeId: string,
    itemId: string,
    payload: HumanReviewRequest,
  ): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/human-review`, payload),
  getWritebackPlan: (
    storeId: string,
    itemId: string,
  ): Promise<WritebackPlanResponse> =>
    api.get(`/api/stores/${storeId}/main-3-4/items/${itemId}/writeback-plan`),
  getArchiveUrl: (storeId: string, itemId: string): string =>
    `/api/stores/${storeId}/main-3-4/items/${itemId}/candidates/archive`,
  writeback: (
    storeId: string,
    itemId: string,
    body?: WritebackRequestBody,
  ): Promise<WritebackActionResponse> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/writeback`, body || {}, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  readback: (
    storeId: string,
    itemId: string,
    body?: ReadbackRequestBody,
  ): Promise<WritebackActionResponse> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/readback`, body || {}, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  unlockReadback: (storeId: string, itemId: string): Promise<{ item: WorkbenchItemOut }> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/readback-unlock`, {}),
}

export const collectApi = {
  collectItem: (body: {
    url?: string
    item_id?: string
    store_id?: string
    use_mtop?: boolean
    fetch_desc?: boolean
  }): Promise<CollectItemResponse> =>
    api.post('/api/collect/item', body, { timeoutMs: LONG_TIMEOUT_MS }),
  listRecords: (params?: {
    q?: string
    platform?: string
    store_id?: string
    limit?: number
    offset?: number
  }): Promise<CollectRecordsListResponse> => {
    const qs = new URLSearchParams()
    if (params?.q) qs.set('q', params.q)
    if (params?.platform && params.platform !== 'all') qs.set('platform', params.platform)
    if (params?.store_id) qs.set('store_id', params.store_id)
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.offset) qs.set('offset', String(params.offset))
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return api.get(`/api/collect/records${suffix}`)
  },
  getRecord: (recordId: string): Promise<CollectedItemDetail> =>
    api.get(`/api/collect/records/${encodeURIComponent(recordId)}`),
  lookupByUrl: (url: string): Promise<CollectedItemDetail> =>
    api.get(`/api/collect/by-url?url=${encodeURIComponent(url)}`),
}

export interface PublishPreviewBody {
  collected_item_id: string
  store_id: string
  target_platform?: string
  endpoint_mode?: string
  filter_config?: Record<string, unknown>
  fix_config?: Record<string, unknown>
  overrides?: Record<string, unknown>
  shelf_status?: PublishShelfStatusChoice
  category_parent_id?: string
}

export type PublishShelfStatusChoice = 'instock' | 'onsale'
export type PublishListingField = 'freight_template' | 'delivery' | 'ship_from'
  | 'shelf_time' | 'shelf_status' | 'shop_category' | 'dispatch_time' | 'stock_rule'
export type PublishListingSelection = Partial<Record<PublishListingField, string | string[]>>
export type PublishSkuMapping = Record<string, Record<string, string>>
export interface PublishListingOptions {
  category_id: string
  category_options: { id: string; name: string; leaf: boolean | null }[]
  listing: Partial<Record<PublishListingField, {
    required?: boolean
    current: string | string[] | null
    options: { value: string; label: string }[]
  }>>
  sku: {
    groups: {
      pid: string
      name: string | null
      dst_pid: string | null
      values: { vid: string; name: string | null; dst_vid: string | null }[]
    }[]
    prop_options: { id: string; name: string }[]
    values_by_pid: Record<string, { id: string; name: string }[]>
  }
}

export interface XwbStatusResponse {
  base_url: string
  vendor_store_name: string
  is_tmall: boolean
  ok: boolean
  publish_count: number | null
  count_result: { ok: boolean; code: number | null; status: number; message: string }
  cookie_check: { ok: boolean; code: number | null; status: number; message: string } | null
}

export interface CloudRefreshHostsResponse {
  server_info_url: string
  reachable_host: string | null
  candidates: string[]
}

export const publishApi = {
  getCategoryProps: (
    storeId: string,
    categoryId: string,
  ): Promise<{ store_id: string; category_id: string; props: Record<string, string | string[]> }> =>
    api.get(`/api/stores/${storeId}/category-props/${encodeURIComponent(categoryId)}`),
  saveCategoryProps: (
    storeId: string,
    categoryId: string,
    props: Record<string, string | string[] | null>,
    options?: { merge: boolean },
  ): Promise<{ store_id: string; category_id: string; props: Record<string, string | string[]> }> =>
    api.put(`/api/stores/${storeId}/category-props/${encodeURIComponent(categoryId)}`, { props, ...options }),
  preview: (body: PublishPreviewBody): Promise<PublishPreviewResponse> =>
    api.post('/api/publish/preview', body, { timeoutMs: LONG_TIMEOUT_MS }),
  listingOptions: (body: PublishPreviewBody): Promise<PublishListingOptions> =>
    api.post('/api/publish/listing-options', body, { timeoutMs: LONG_TIMEOUT_MS }),
  xwbStatus: (body: {
    store_id: string
    target_platform?: string
    xwb_base?: string
    xwb_store_name?: string
    check_cookie?: boolean
  }): Promise<XwbStatusResponse> =>
    api.post('/api/publish/xwb/status', body, { timeoutMs: LONG_TIMEOUT_MS }),
  refreshCloudHosts: (body?: { server_info_url?: string }): Promise<CloudRefreshHostsResponse> =>
    api.post('/api/publish/cloud/refresh-hosts', body || {}, { timeoutMs: LONG_TIMEOUT_MS }),
  execute: (body: {
    collected_item_id: string
    store_ids: string[]
    target_platform?: string
    endpoint_mode?: string
    channel?: 'local' | 'duotao' | 'cloud' | 'xwb' | 'legacy'
    relay_provider?: string
    relay_base?: string
    relay_session?: string
    xwb_base?: string
    xwb_store_name?: string
    filter_config?: Record<string, unknown>
    fix_config?: Record<string, unknown>
    overrides?: Record<string, unknown>
    listing_by_store?: Record<string, PublishListingSelection>
    sku_mapping_by_store?: Record<string, PublishSkuMapping>
    cat_prop_by_store?: Record<string, Record<string, string | string[]>>
    auto_solve_slider?: boolean
    dry_run?: boolean
    resume_description?: boolean
  }): Promise<PublishExecuteResponse> =>
    api.post('/api/publish/execute', body, { timeoutMs: LONG_TIMEOUT_MS }),
  confirmNotCreated: (recordId: string, itemId?: string): Promise<PublishRecordOut> =>
    api.post(`/api/publish/records/${encodeURIComponent(recordId)}/confirm-not-created`, itemId ? { target_item_id: itemId } : {}),
  confirmCreated: (recordId: string, itemId: string): Promise<PublishRecordOut> =>
    api.post(`/api/publish/records/${encodeURIComponent(recordId)}/confirm-created`, { target_item_id: itemId }),
  listRecords: (params?: {
    collected_item_id?: string
    store_id?: string
    source_url?: string
    source_item_id?: string
    status?: string
    limit?: number
  }): Promise<PublishRecordOut[]> => {
    const qs = new URLSearchParams()
    if (params?.collected_item_id) qs.set('collected_item_id', params.collected_item_id)
    if (params?.store_id) qs.set('store_id', params.store_id)
    if (params?.source_url) qs.set('source_url', params.source_url)
    if (params?.source_item_id) qs.set('source_item_id', params.source_item_id)
    if (params?.status) qs.set('status', params.status)
    if (params?.limit) qs.set('limit', String(params.limit))
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return api.get(`/api/publish/records${suffix}`)
  },
  prepareWarehouse: (
    body: WarehousePrepareRequest,
  ): Promise<WarehousePrepareResponse | WarehouseExecuteResponse> =>
    api.post('/api/publish/warehouse/prepare', body, { timeoutMs: LONG_TIMEOUT_MS }),
  confirmWarehouse: (body: WarehousePrepareRequest & {
    outcome: 'warehoused' | 'not_created'; target_item_id?: string; expected_updated_at?: string
  }): Promise<WarehouseExecuteResponse> => api.post('/api/publish/warehouse/confirm', body),
  executeWarehouse: (
    body: WarehouseExecuteRequest,
  ): Promise<WarehouseExecuteResponse> =>
    api.post('/api/publish/warehouse/execute', body, { timeoutMs: LONG_TIMEOUT_MS }),
}

export interface Main34ReviewLoopEntry {
  itemId: string
  itemCode: string
  title: string
  phase: 'reviewing' | 'auto_retrying'
  retryCount: number
  maxRetries: number
  reason?: string
  slotCount?: number
  slotReviews?: SlotAIReviewItem[]
}

export interface Main34BannerNotice {
  type: 'info' | 'error' | 'success'
  text: string
}

function countDispatchedSlots(item: WorkbenchItemOut, explicitSlots?: number[]): number {
  if (explicitSlots && explicitSlots.length > 0) return explicitSlots.length
  if (Array.isArray(item.candidates) && item.candidates.length > 0) return item.candidates.length
  if (Array.isArray(item.slot_states) && item.slot_states.length > 0) {
    const active = item.slot_states.filter(s => s.state === 'candidate' || s.state === 'empty').length
    if (active > 0) return active
  }
  const srcLen = Array.isArray(item.source_images) ? item.source_images.length : 0
  return Math.max(1, Math.min(5, srcLen))
}

function mergeSlotReviewOnCandidate<T extends NonNullable<WorkbenchItemOut['latest_candidate']>>(
  cand: T,
  reviewMapBySlot: Map<number, SlotAIReviewItem>,
  reviewMapByCandId: Map<string, SlotAIReviewItem>,
): T {
  const matched =
    reviewMapByCandId.get(cand.candidate_id) ??
    (typeof cand.slot_index === 'number' ? reviewMapBySlot.get(cand.slot_index) : undefined)
  if (!matched) return cand
  const prevAi = (cand.ai_review && typeof cand.ai_review === 'object' ? cand.ai_review : {}) as Partial<AIReviewResult>
  const mergedAi: AIReviewResult = {
    ...prevAi,
    verdict: matched.verdict,
    reasons: matched.reasons ?? prevAi.reasons ?? [],
    deterministic: matched.deterministic ?? prevAi.deterministic,
    vision: matched.vision ?? {
      verdict: matched.verdict,
      reasons: matched.reasons ?? [],
      checks: matched.checks ?? [],
    },
  }
  return { ...cand, ai_review: mergedAi }
}

function mergeReviewResponseIntoItem(res: AIReviewResponse): WorkbenchItemOut {
  const reviews = Array.isArray(res.reviews) ? res.reviews : []
  if (reviews.length === 0) return res.item

  const bySlot = new Map<number, SlotAIReviewItem>()
  const byCandId = new Map<string, SlotAIReviewItem>()
  for (const r of reviews) {
    if (typeof r.slot_index === 'number') bySlot.set(r.slot_index, r)
    if (r.candidate_id) byCandId.set(r.candidate_id, r)
  }

  const nextItem: WorkbenchItemOut = { ...res.item }
  if (Array.isArray(res.item.candidates)) {
    nextItem.candidates = res.item.candidates.map(c =>
      mergeSlotReviewOnCandidate(c, bySlot, byCandId),
    )
  }
  if (Array.isArray(res.item.slot_states)) {
    nextItem.slot_states = res.item.slot_states.map(s => ({
      ...s,
      ...(s.candidate
        ? { candidate: mergeSlotReviewOnCandidate(s.candidate, bySlot, byCandId) }
        : {}),
      ...(s.square_candidate
        ? { square_candidate: mergeSlotReviewOnCandidate(s.square_candidate, bySlot, byCandId) }
        : {}),
    }))
  }
  if (res.item.latest_candidate) {
    nextItem.latest_candidate = mergeSlotReviewOnCandidate(res.item.latest_candidate, bySlot, byCandId)
  }
  return nextItem
}

function formatMain34ReviewReasons(res: AIReviewResponse): string {
  const reviews = Array.isArray(res.reviews) ? res.reviews : []
  if (reviews.length > 0) {
    const slotReasons: string[] = []
    for (const r of reviews) {
      if (r.verdict === 'pass') continue
      const texts = (r.reasons ?? []).filter(Boolean)
      const checkTexts = texts.length > 0
        ? texts
        : (r.checks ?? [])
            .filter(c => c.passed === false)
            .map(c => c.reason || c.key)
            .filter(Boolean)
      if (checkTexts.length > 0) {
        const prefix = typeof r.slot_index === 'number' ? `#${r.slot_index}: ` : ''
        slotReasons.push(`${prefix}${checkTexts.join(', ')}`)
      }
    }
    if (slotReasons.length > 0) return slotReasons.join('; ')
  }
  const reasons = res.review?.reasons?.filter(Boolean) ?? []
  return reasons.length > 0 ? reasons.join('; ') : res.item.last_error || ''
}

/** What the server offers for the workbench pickers. */
export interface Main34AiModels {
  generation_models: string[]
  default_generation_model: string
  review_models: string[]
  default_review_model: string
}

/** What the seller picked in the workbench toolbar (camelCase, UI-side). */
export interface Main34MethodOptions {
  generationMethod?: GenerateRequestBody['generation_method']
  aiMode?: Main34AiGenerationMode
  promptStyle?: 'extend' | 'white' | 'scene' | 'auto'
  aiModel?: string
}

/** The same choices in the snake_case keys the server's models declare. */
export interface Main34MethodBody {
  generation_method?: GenerateRequestBody['generation_method']
  ai_mode?: Main34AiGenerationMode
  prompt_style?: 'extend' | 'white' | 'scene' | 'auto'
  ai_model?: string
}

// One translation from toolbar state to request body. Every workbench call
// that carries these choices goes through here: the server reads
// snake_case only and drops an unknown key without a word, so a caller that
// spreads the camelCase object would run with every choice lost.
//
// `generation_method` is ALWAYS sent, including for extend. The server
// treats an omitted method as "keep each slot's previous method", so
// leaving it out would make the visible 智能扩边 choice a no-op after a
// slot had ever run as AI.
export function buildMain34MethodBody(
  options?: Main34MethodOptions,
): Main34MethodBody | undefined {
  const method = options?.generationMethod
  if (!method) return undefined
  const body: Main34MethodBody = { generation_method: method }
  if (method !== 'ai') return body
  return {
    ...body,
    ...(options?.aiMode ? { ai_mode: options.aiMode } : {}),
    ...(options?.promptStyle ? { prompt_style: options.promptStyle } : {}),
    ...(options?.aiModel ? { ai_model: options.aiModel } : {}),
  }
}

export interface Main34SlotGenerateOptions {
  borrowSourceSlot?: number
  referenceSlots?: number[]
  targetAspect?: '3:4' | '1:1'
}

export async function runMain34GenerateAndReview(
  storeId: string,
  item: WorkbenchItemOut,
  callbacks: {
    isActive: () => boolean
    onItemUpdate: (updated: WorkbenchItemOut) => void
    onDispatched?: (slotCount?: number) => void
    onReviewLoopChange: (itemId: string, entry: Main34ReviewLoopEntry | null) => void
  },
  options?: Main34MethodOptions & Main34SlotGenerateOptions & {
    slotIndices?: number[]
    // Reviewer id from REVIEW_MODEL_OPTIONS; the server validates it.
    reviewModel?: string
  },
): Promise<{ item: WorkbenchItemOut; notice: Main34BannerNotice | null } | null> {
  const slotIndices = options?.slotIndices
  const isSlotRetry = Boolean(slotIndices && slotIndices.length > 0)
  const effectiveMethodOpts: Main34MethodOptions | undefined =
    options?.targetAspect === '1:1' && options?.generationMethod !== 'ai'
      ? { ...options, generationMethod: 'ai' }
      : options
  const methodBody = buildMain34MethodBody(effectiveMethodOpts)
  const extraRefFields = {
    ...(options?.borrowSourceSlot ? { borrow_source_slot: options.borrowSourceSlot } : {}),
    ...(options?.referenceSlots && options.referenceSlots.length > 0
      ? { reference_slots: options.referenceSlots }
      : {}),
    ...(options?.targetAspect ? { target_aspect: options.targetAspect } : {}),
  }
  const canGenerateDirectly =
    item.status === 'missing_3_4' ||
    item.status === 'unscanned' ||
    ((options?.targetAspect === '1:1' || Boolean(options?.referenceSlots?.length)) &&
      (item.status === 'ai_reviewing' ||
        item.status === 'pending_human_review' ||
        item.status === 'pending_writeback' ||
        item.status === 'done'))
  const isInitial = !isSlotRetry && (item.status === 'missing_3_4' || item.status === 'unscanned')

  let generated: WorkbenchItemOut
  if (isInitial || (isSlotRetry && canGenerateDirectly)) {
    const genBody: Main34GenerationBody<GenerateRequestBody> | undefined =
      isSlotRetry || methodBody || Object.keys(extraRefFields).length > 0
        ? {
            ...(isSlotRetry ? { slot_indices: slotIndices } : {}),
            ...extraRefFields,
            ...(methodBody || {}),
          }
        : undefined
    generated = genBody
      ? await main34Api.generate(storeId, item.item_id, genBody)
      : await main34Api.generate(storeId, item.item_id)
  } else {
    const retryBody: Main34GenerationBody<RetryRequest> | undefined =
      isSlotRetry || methodBody || Object.keys(extraRefFields).length > 0
        ? {
            ...(isSlotRetry ? { slot_indices: slotIndices } : {}),
            ...extraRefFields,
            ...(methodBody || {}),
          }
        : undefined
    generated = retryBody
      ? await main34Api.retry(storeId, item.item_id, retryBody)
      : await main34Api.retry(storeId, item.item_id)
  }

  if (!callbacks.isActive() || !generated) return null
  callbacks.onItemUpdate(generated)

  const dispatchedSlots = countDispatchedSlots(generated, slotIndices)

  if (generated.status === 'generating') {
    callbacks.onDispatched?.(dispatchedSlots)
    return { item: generated, notice: null }
  }
  if (generated.status !== 'ai_reviewing') {
    const detail = generated.last_error || (
      isInitial ? '生成失败，请检查原图或网络后重试' : '重新生成失败，请检查原图或网络后重试'
    )
    return {
      item: generated,
      notice: {
        type: 'error',
        text: isInitial ? `生成失败：${detail}` : `重新生成失败：${detail}`,
      },
    }
  }

  callbacks.onDispatched?.(dispatchedSlots)
  let current = generated
  const maxSteps = (generated.max_auto_retries ?? 2) + 2
  let notice: Main34BannerNotice | null = null

  try {
    callbacks.onReviewLoopChange(generated.id, {
      itemId: generated.id,
      itemCode: generated.item_id,
      title: generated.title,
      phase: 'reviewing',
      retryCount: generated.auto_retry_count,
      maxRetries: generated.max_auto_retries ?? 2,
      slotCount: dispatchedSlots,
    })

    for (let step = 0; step < maxSteps; step++) {
      if (!callbacks.isActive()) break
      const targetSquareCandidateId =
        options?.targetAspect === '1:1' && slotIndices?.length === 1
          ? current.slot_states?.find(s => s.slot_index === slotIndices[0])?.square_candidate
              ?.candidate_id
          : undefined
      const reviewPayload: AIReviewRequest = {
        auto_retry: true,
        ...(targetSquareCandidateId
          ? { candidate_id: targetSquareCandidateId }
          : isSlotRetry
            ? { slot_indices: slotIndices }
            : {}),
        ...(options?.reviewModel ? { review_model: options.reviewModel } : {}),
      }
      const res = await main34Api.aiReview(storeId, current.item_id, reviewPayload)
      if (!callbacks.isActive()) break

      current = mergeReviewResponseIntoItem(res)
      callbacks.onItemUpdate(current)
      const reasonText = formatMain34ReviewReasons(res)

      if (res.auto_retried && current.status === 'ai_reviewing') {
        callbacks.onReviewLoopChange(generated.id, {
          itemId: generated.id,
          itemCode: current.item_id,
          title: current.title,
          phase: 'auto_retrying',
          retryCount: current.auto_retry_count,
          maxRetries: current.max_auto_retries ?? 2,
          reason: reasonText || undefined,
          slotCount: res.reviews?.length ?? dispatchedSlots,
          slotReviews: res.reviews,
        })
        continue
      }

      const hasNeedsHuman = res.reviews?.some(r => r.verdict === 'needs_human') ||
        res.review?.verdict === 'needs_human'

      if (current.status === 'pending_human_review') {
        notice = hasNeedsHuman
          ? {
              type: 'info',
              text: reasonText
                ? `AI 审核暂不可用（${reasonText}），已转为待人工看图`
                : 'AI 审核暂不可用，已转为待人工看图',
            }
          : { type: 'success', text: 'AI 审核通过，请点击「去看图」进行人工确认' }
      } else if (current.status === 'ai_rejected') {
        const maxR = current.max_auto_retries ?? 2
        const detail = current.last_error || reasonText
        notice = {
          type: 'error',
          text: res.parked
            ? `AI 驳回，已自动重试 ${current.auto_retry_count}/${maxR} 次仍未通过，已停在「AI 驳回」等待人工处理${detail ? `：${detail}` : ''}`
            : `AI 驳回${detail ? `：${detail}` : ''}`,
        }
      } else if (current.last_error) {
        notice = { type: 'error', text: current.last_error }
      }
      break
    }
  } finally {
    callbacks.onReviewLoopChange(generated.id, null)
  }

  return { item: current, notice }
}
