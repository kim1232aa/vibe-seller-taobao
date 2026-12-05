import type {
  AIReviewResult,
  CandidateOut,
  Main34Item,
  SlotStateOut,
} from '../../types'
import { inferCandidateSlotIndex, resolveItemSlots } from './statusConfig'

export const MAX_SLOT_UPLOAD_BYTES = 20 * 1024 * 1024
// Platform minimum acceptable floor (keeps legacy 750x1000 / 750x750 valid);
// live-verified Qianniu recommended size is 1440x1920 (3:4) / 1440x1440 (1:1).
export const MIN_SLOT_WIDTH = 750
export const MIN_SLOT_HEIGHT = 1000
export const RECOMMENDED_SLOT_WIDTH = 1440
export const RECOMMENDED_SLOT_HEIGHT = 1920
export const RECOMMENDED_SQUARE_SIZE = 1440
export const TARGET_3_4_RATIO = 0.75
export const ASPECT_3_4_TOLERANCE = 0.04

export interface LocalPrecheckIssue {
  code: 'format' | 'size' | 'aspect' | 'dimensions' | 'decode'
  params: Record<string, string | number>
}

export interface LocalPrecheckResult {
  ok: boolean
  width: number | null
  height: number | null
  sizeBytes: number
  issues: LocalPrecheckIssue[]
}

export function applyStatusDeltaToCounts(
  counts: Record<string, number>,
  prevStatus: string | undefined,
  nextStatus: string,
): Record<string, number> {
  if (!prevStatus || prevStatus === nextStatus) return counts
  return {
    ...counts,
    [prevStatus]: Math.max(0, (counts[prevStatus] ?? 0) - 1),
    [nextStatus]: (counts[nextStatus] ?? 0) + 1,
  }
}

export function formatUploadBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)}MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)}KB`
  return `${bytes}B`
}

export function toInlinePreviewUrl(url: string | null | undefined): string {
  if (!url) return ''
  if (/\/candidates\/[^/]+\/download(?:\?|$)/.test(url) && !/[?&]attachment=/.test(url)) {
    return `${url}${url.includes('?') ? '&' : '?'}attachment=false`
  }
  return url
}

export function applyUploadedCandidateToItem(
  item: Main34Item,
  slotIndex: number,
  candidate: CandidateOut,
): Main34Item {
  const normalizedCand: CandidateOut = {
    ...candidate,
    slot_index: candidate.slot_index ?? slotIndex,
    generation_method: candidate.generation_method ?? 'upload',
  }
  const targetAspect = normalizedCand.target_aspect === '1:1' ? '1:1' : '3:4'
  const existingCands = Array.isArray(item.candidates)
    ? item.candidates.filter((c, idx) =>
        inferCandidateSlotIndex(c, idx) !== slotIndex ||
        (c.target_aspect === '1:1' ? '1:1' : '3:4') !== targetAspect)
    : []
  const nextCandidates = [...existingCands, normalizedCand].sort(
    (a, b) => inferCandidateSlotIndex(a, 0) - inferCandidateSlotIndex(b, 0),
  )

  const baseSlots = resolveItemSlots(item)
  const nextSlotStates: SlotStateOut[] = baseSlots.map(s => {
    if (s.slotIndex === slotIndex) {
      if (targetAspect === '1:1') {
        return {
          slot_index: slotIndex,
          qianniu_image_url: s.qianniuImageUrl,
          candidate: s.candidate,
          square_candidate: normalizedCand,
          state: s.state === 'unverified' ? 'filled_on_qianniu' : s.state,
          source_image_url: s.sourceUrl,
          retry_count: s.candidate?.retry_count ?? 0,
          verified: s.state === 'unverified' ? false : s.state === 'filled_on_qianniu' ? true : undefined,
        }
      }
      return {
        slot_index: slotIndex,
        qianniu_image_url: null,
        candidate: normalizedCand,
        square_candidate: s.squareCandidate,
        state: 'candidate',
        source_image_url: s.sourceUrl,
        retry_count: normalizedCand.retry_count ?? 0,
      }
    }
    return {
      slot_index: s.slotIndex,
      qianniu_image_url: s.qianniuImageUrl,
      candidate: s.candidate,
      square_candidate: s.squareCandidate,
      state: s.state === 'unverified' ? 'filled_on_qianniu' : s.state,
      source_image_url: s.referenceUrl,
      retry_count: s.candidate?.retry_count ?? 0,
      verified: s.state === 'unverified' ? false : s.state === 'filled_on_qianniu' ? true : undefined,
    }
  })

  const aiVerdict = (normalizedCand.ai_review as AIReviewResult | null)?.verdict
  const nextStatus = aiVerdict === 'reject' ? 'ai_rejected' : 'pending_human_review'

  return {
    ...item,
    status: nextStatus,
    last_error: null,
    latest_candidate: normalizedCand,
    candidates: nextCandidates,
    slot_states: nextSlotStates,
    updated_at: normalizedCand.created_at || new Date().toISOString(),
  }
}

async function readImageDimensions(file: File): Promise<{ width: number; height: number } | null> {
  if (typeof globalThis.createImageBitmap === 'function') {
    try {
      const bitmap = await globalThis.createImageBitmap(file)
      const dims = { width: bitmap.width, height: bitmap.height }
      if (typeof bitmap.close === 'function') bitmap.close()
      if (dims.width > 0 && dims.height > 0) return dims
    } catch {
      // Fall through to HTMLImageElement fallback
    }
  }
  if (typeof Image === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
    return null
  }
  const objectUrl = URL.createObjectURL(file)
  try {
    return await new Promise<{ width: number; height: number } | null>(resolve => {
      const img = new Image()
      let settled = false
      const finish = (dims: { width: number; height: number } | null) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        resolve(dims)
      }
      const timer = setTimeout(() => finish(null), 2500)
      img.onload = () => {
        if (img.naturalWidth > 0 && img.naturalHeight > 0) {
          finish({ width: img.naturalWidth, height: img.naturalHeight })
        } else {
          finish(null)
        }
      }
      img.onerror = () => finish(null)
      img.src = objectUrl
    })
  } finally {
    URL.revokeObjectURL(objectUrl)
  }
}

export async function precheckImageFile(
  file: File,
  targetAspect: '1:1' | '3:4' = '3:4',
): Promise<LocalPrecheckResult> {
  const issues: LocalPrecheckIssue[] = []
  const lowerName = (file.name || '').toLowerCase()
  const extMatch = /\.([a-z0-9]+)$/.exec(lowerName)
  const ext = extMatch ? `.${extMatch[1]}` : ''
  const mime = (file.type || '').toLowerCase()
  const mimeOk = !mime || mime === 'image/jpeg' || mime === 'image/jpg' || mime === 'image/png'
  const extOk = !ext || ext === '.jpg' || ext === '.jpeg' || ext === '.png'
  if (!mimeOk || !extOk) {
    issues.push({ code: 'format', params: { value: mime || ext || 'unknown' } })
  }

  if (file.size > MAX_SLOT_UPLOAD_BYTES) {
    issues.push({ code: 'size', params: { actual: formatUploadBytes(file.size) } })
  }

  const dims = await readImageDimensions(file)
  if (!dims) {
    issues.push({ code: 'decode', params: {} })
  } else {
    const ratio = dims.width / dims.height
    const targetRatio = targetAspect === '1:1' ? 1 : TARGET_3_4_RATIO
    if (Math.abs(ratio - targetRatio) > ASPECT_3_4_TOLERANCE) {
      issues.push({
        code: 'aspect',
        params: { width: dims.width, height: dims.height, ratio: ratio.toFixed(2) },
      })
    }
    const minHeight = targetAspect === '1:1' ? MIN_SLOT_WIDTH : MIN_SLOT_HEIGHT
    if (dims.width < MIN_SLOT_WIDTH || dims.height < minHeight) {
      issues.push({
        code: 'dimensions',
        params: { width: dims.width, height: dims.height },
      })
    }
  }

  return {
    ok: issues.length === 0,
    width: dims?.width ?? null,
    height: dims?.height ?? null,
    sizeBytes: file.size,
    issues,
  }
}
