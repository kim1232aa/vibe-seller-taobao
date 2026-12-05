import { api, AUTH_EXPIRED_EVENT } from '../../api'
import type { ImageLibraryFilters, ImageLibraryImage, LibraryPage, LibraryTag, RedrawHandoff } from './types'

const root = '/api/image-library'

function query(filters: ImageLibraryFilters) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (key === 'tag') continue
    if (value !== '') params.set(key, String(value))
  }
  for (const tag of filters.tag) params.append('tag', tag)
  params.set('timezone_offset', String(-new Date().getTimezoneOffset()))
  return params.toString()
}

export const imageLibraryApi = {
  list: (filters: ImageLibraryFilters, traces: boolean, signal?: AbortSignal): Promise<LibraryPage> =>
    api.get(`${root}/${traces ? 'traces' : 'images'}?${query(filters)}`, { signal }),
  tags: (signal?: AbortSignal): Promise<{ tags: LibraryTag[] }> => api.get(`${root}/tags`, { signal }),
  setTags: (id: string, tags: string[]): Promise<{ tags: string[] }> =>
    api.put(`${root}/images/${encodeURIComponent(id)}/tags`, { tags }),
  deletePreview: (tag: string): Promise<{ tag: string; affected_images: number }> =>
    api.post(`${root}/tags/delete-preview`, { tag }),
  deleteTag: (tag: string): Promise<{ ok: boolean; removed_from: number }> =>
    api.del(`${root}/tags`, { tag }),
  redraw: (id: string, signal?: AbortSignal): Promise<RedrawHandoff> =>
    api.get(`${root}/images/${encodeURIComponent(id)}/redraw`, { signal }),
  setFavorite: (id: string, favorite: boolean): Promise<{ favorite: boolean }> =>
    api.put(`${root}/images/${encodeURIComponent(id)}/favorite`, { favorite }),
  importPsd: async (file: File, storeId: string): Promise<ImageLibraryImage> => {
    const form = new FormData()
    form.set('file', file)
    if (storeId && storeId !== '__unassigned__') form.set('store_id', storeId)
    const response = await fetch(`${root}/import.psd`, { method: 'POST', body: form, credentials: 'include' })
    if (response.status === 401) window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
    const data = await response.json()
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${response.status}`)
    return data
  },
  downloadPsd: (id: string) => downloadBlob(`${root}/images/${encodeURIComponent(id)}/export.psd`, 'image.psd'),
  downloadSelected: (ids: string[]) => downloadBlob(`${root}/download.zip`, 'image_library.zip', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ image_ids: ids }),
  }),
  downloadImage: (id: string) => downloadBlob(`${root}/images/${encodeURIComponent(id)}/download`, 'image.png'),
  downloadTrace: (id: string) => downloadBlob(`${root}/traces/${encodeURIComponent(id)}/archive.zip`, 'image_trace.zip'),
}

async function downloadBlob(url: string, fallbackName: string, init?: RequestInit) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 60_000)
  try {
    const response = await fetch(url, { ...init, credentials: 'include', signal: controller.signal })
    if (response.status === 401) window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT))
    if (!response.ok) {
      const failure = await response.json().catch(() => ({}))
      throw new Error(typeof failure.detail === 'string' ? failure.detail : `HTTP ${response.status}`)
    }
    const blob = await response.blob()
    const disposition = response.headers?.get('Content-Disposition') || ''
    const encodedName = disposition.match(/filename\*=utf-8''([^;]+)/i)?.[1]
    const plainName = disposition.match(/filename="([^"]+)"/i)?.[1]
    let filename = plainName || fallbackName
    if (encodedName) {
      try { filename = decodeURIComponent(encodedName) } catch { /* Keep the server's plain filename. */ }
    }
    const objectUrl = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = filename.replace(/[\\/]/g, '_')
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
  } finally {
    window.clearTimeout(timeout)
  }
}
