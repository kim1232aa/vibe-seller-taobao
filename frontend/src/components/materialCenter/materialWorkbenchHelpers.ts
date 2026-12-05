import type { MaterialCenterCandidate, MaterialCenterItem, MaterialTypeKey } from '../../materialCenterTypes'

export const EMPTY_COUNTS = {
  total: 0,
  missing_white_bg: 0,
  missing_transparent: 0,
  missing_scene: 0,
  missing_copy: 0,
  pending_human_review: 0,
  ready: 0,
  done: 0,
}

export function formatMcError(err: unknown): string {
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

const MATERIAL_ORDER: Record<MaterialTypeKey, number> = { white_bg: 0, transparent: 1, scene: 2 }

export function orderedReviewCandidates(item: MaterialCenterItem): MaterialCenterCandidate[] {
  const byType = new Map<MaterialTypeKey, MaterialCenterCandidate>()
  for (const cand of item.candidates) {
    const existing = byType.get(cand.material_type)
    if (!existing || (cand.human_review?.decision === 'approve' && existing.human_review?.decision !== 'approve')) {
      byType.set(cand.material_type, cand)
    }
  }
  return [...byType.values()].sort((a, b) => MATERIAL_ORDER[a.material_type] - MATERIAL_ORDER[b.material_type])
}
