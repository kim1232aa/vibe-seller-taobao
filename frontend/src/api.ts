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
  WorkbenchItemOut,
  AIReviewRequest,
  AIReviewResponse,
  WritebackActionResponse,
  AttachCandidateRequest,
  HumanReviewRequest,
  WritebackRequestBody,
  ReadbackRequestBody,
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
export const main34Api = {
  getItems: (
    storeId: string,
    params?: { status?: string; q?: string; limit?: number; offset?: number; signal?: AbortSignal },
  ): Promise<WorkbenchListResponse> => {
    const qs = new URLSearchParams()
    if (params?.status && params.status !== 'all') qs.set('status', params.status)
    if (params?.q) qs.set('q', params.q)
    if (params?.limit !== undefined) qs.set('limit', String(params.limit))
    if (params?.offset !== undefined) qs.set('offset', String(params.offset))
    const query = qs.toString() ? `?${qs.toString()}` : ''
    return api.get(`/api/stores/${storeId}/main-3-4/items${query}`, { signal: params?.signal })
  },
  scan: (storeId: string, items: unknown[] = []): Promise<ScanResponse> =>
    api.post(`/api/stores/${storeId}/main-3-4/scan`, { items }),
  generate: (
    storeId: string,
    itemId: string,
  ): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/generate`, undefined, {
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
    body?: { automatic?: boolean },
  ): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/retry`, body || {}, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  skip: (storeId: string, itemId: string): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/skip`),
  submitHumanReview: (
    storeId: string,
    itemId: string,
    payload: HumanReviewRequest,
  ): Promise<WorkbenchItemOut> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/human-review`, payload),
  writeback: (
    storeId: string,
    itemId: string,
    body?: WritebackRequestBody,
  ): Promise<WritebackActionResponse> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/writeback`, body || {}),
  readback: (
    storeId: string,
    itemId: string,
    body?: ReadbackRequestBody,
  ): Promise<WritebackActionResponse> =>
    api.post(`/api/stores/${storeId}/main-3-4/items/${itemId}/readback`, body || {}),
}

export interface Main34ReviewLoopEntry {
  itemId: string
  itemCode: string
  title: string
  phase: 'reviewing' | 'auto_retrying'
  retryCount: number
  maxRetries: number
  reason?: string
}

export interface Main34BannerNotice {
  type: 'info' | 'error' | 'success'
  text: string
}

function formatMain34ReviewReasons(res: AIReviewResponse): string {
  const reasons = res.review?.reasons?.filter(Boolean) ?? []
  return reasons.length > 0 ? reasons.join('; ') : res.item.last_error || ''
}

export async function runMain34GenerateAndReview(
  storeId: string,
  item: WorkbenchItemOut,
  callbacks: {
    isActive: () => boolean
    onItemUpdate: (updated: WorkbenchItemOut) => void
    onDispatched?: () => void
    onReviewLoopChange: (itemId: string, entry: Main34ReviewLoopEntry | null) => void
  },
): Promise<{ item: WorkbenchItemOut; notice: Main34BannerNotice | null } | null> {
  const isInitial = item.status === 'missing_3_4' || item.status === 'unscanned'
  const generated = isInitial
    ? await main34Api.generate(storeId, item.item_id)
    : await main34Api.retry(storeId, item.item_id)

  if (!callbacks.isActive() || !generated) return null
  callbacks.onItemUpdate(generated)

  if (generated.status === 'generating') {
    callbacks.onDispatched?.()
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

  callbacks.onDispatched?.()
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
    })

    for (let step = 0; step < maxSteps; step++) {
      if (!callbacks.isActive()) break
      const res = await main34Api.aiReview(storeId, current.item_id, { auto_retry: true })
      if (!callbacks.isActive()) break

      current = res.item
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
        })
        continue
      }

      if (current.status === 'pending_human_review') {
        notice = res.review?.verdict === 'needs_human'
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
