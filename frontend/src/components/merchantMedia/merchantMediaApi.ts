import { api, AUTH_EXPIRED_EVENT } from '../../api'
import { LONG_TIMEOUT_MS, RequestTimeoutError } from '../../lib/requestDeadline'

export interface Capabilities {
  quota: { store_bound: boolean; default_warn_at: number }
  crop: { available: boolean; max_bytes: number; max_output_width: number }
  video_reuse: { adapter_configured: boolean; max_bytes: number }
}

export interface Quota {
  used: string
  total: string
  remaining: string
  usage_percent: number | null
  warn_at: number
  status: 'ok' | 'warning' | 'full'
}

export interface VideoReuse {
  status: 'unconfigured' | 'miss' | 'reused' | 'unconfirmed' | 'index_unavailable'
  video_id: string | null
}

export interface Crop {
  image: Blob
  width: string
  height: string
}

function base(storeId: string) {
  return `/api/stores/${encodeURIComponent(storeId)}/merchant-media`
}

async function fileRequest<T>(
  url: string, file: File, signal: AbortSignal, parse: (res: Response) => Promise<T>,
  fields: Record<string, string> = {},
): Promise<T> {
  const body = new FormData()
  body.set('file', file)
  for (const [name, value] of Object.entries(fields)) body.set(name, value)
  const controller = new AbortController()
  const abort = () => controller.abort()
  let timedOut = false
  const timer = setTimeout(() => { timedOut = true; abort() }, LONG_TIMEOUT_MS)
  if (signal.aborted) abort()
  else signal.addEventListener('abort', abort, { once: true })
  try {
    const res = await fetch(url, { method: 'POST', body, credentials: 'include', signal: controller.signal })
    if (res.status === 401) window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
    if (!res.ok) {
      const { detail } = await res.json().catch(() => ({}))
      throw new Error(typeof detail === 'object' && typeof detail?.message === 'string'
        ? detail.message : `请求失败（HTTP ${res.status}）`)
    }
    return await parse(res)
  } catch (error) {
    if (timedOut) throw new RequestTimeoutError(url, LONG_TIMEOUT_MS)
    throw error
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', abort)
  }
}

export const merchantMediaApi = {
  capabilities: (storeId: string, signal: AbortSignal): Promise<Capabilities> =>
    api.get(`${base(storeId)}/capabilities`, { signal }),
  quota: (storeId: string, threshold: string, signal: AbortSignal): Promise<Quota> =>
    api.get(`${base(storeId)}/quota?${new URLSearchParams({ warn_at: threshold })}`, { signal, timeoutMs: 35_000 }),
  crop: (storeId: string, file: File, width: string, signal: AbortSignal): Promise<Crop> =>
    fileRequest(`${base(storeId)}/crop`, file, signal, async res => ({
      image: await res.blob(), width: res.headers.get('x-image-width') ?? '', height: res.headers.get('x-image-height') ?? '',
    }), width ? { output_width: width } : {}),
  videoReuse: (storeId: string, file: File, signal: AbortSignal): Promise<VideoReuse> =>
    fileRequest(`${base(storeId)}/video/reuse-check`, file, signal, res => res.json()),
}

export function mediaErrorMessage(error: unknown): string {
  if (error && typeof error === 'object' && 'detail' in error) {
    const detail = error.detail
    if (detail && typeof detail === 'object' && 'message' in detail) return String(detail.message)
  }
  return error instanceof Error ? error.message : String(error)
}
