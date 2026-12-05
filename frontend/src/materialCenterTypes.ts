export type MaterialTypeKey = 'white_bg' | 'transparent' | 'scene'

export interface MaterialCenterRefImage {
  slot: number
  url: string
  kind?: string | null
  recommended?: boolean
  is_text_heavy?: boolean
}

export interface MaterialCenterCopyDraft {
  sell_point_1: string
  sell_point_2: string
  short_title: string
  item_title_8: string
  recommend_reason: string
}

export interface QianniuAssetSlot {
  url?: string | null
  status?: string | null
  issue?: string | null
  count?: number | null
}

export interface MaterialCenterQianniuAssets {
  main_count?: number | null
  white_bg?: QianniuAssetSlot
  transparent?: QianniuAssetSlot
  scene?: QianniuAssetSlot
  video?: { count?: number; status?: string | null }
  activity?: { count?: number; status?: string | null }
  copy_fields?: Partial<MaterialCenterCopyDraft>
  quality_issues?: string[]
}

export interface MaterialCenterCandidate {
  candidate_id: string
  item_id: string
  material_type: MaterialTypeKey
  image_url: string
  download_url: string
  image_format: string
  width: number
  height: number
  size_bytes: number
  has_alpha: boolean
  target_aspect: '1:1' | '3:4'
  model: string
  generation_method: string
  custom_prompt?: string | null
  generation_note?: string | null
  reference_images: string[]
  ai_review?: {
    verdict?: 'pass' | 'reject' | 'needs_human'
    reasons?: string[]
    checks?: Record<string, boolean>
    model?: string | null
  } | null
  human_review?: {
    decision?: 'approve' | 'reject'
    note?: string | null
    checklist?: Record<string, boolean>
    reviewed_at?: string
    written_url?: string | null
    written_at?: string | null
  } | null
  created_at: string
}

export interface MaterialCenterItem {
  id: string
  store_id: string
  item_id: string
  title: string
  price?: string | null
  shelf_status?: string | null
  cover_url?: string | null
  reference_images: MaterialCenterRefImage[]
  qianniu_assets: MaterialCenterQianniuAssets
  copy_draft: MaterialCenterCopyDraft
  status: string
  last_error?: string | null
  last_synced_at?: string | null
  candidates: MaterialCenterCandidate[]
  updated_at: string
}

export interface MaterialCenterCounts {
  total: number
  missing_white_bg: number
  missing_transparent: number
  missing_scene: number
  missing_copy: number
  pending_human_review: number
  ready: number
  done: number
}

export interface MaterialCenterListResponse {
  items: MaterialCenterItem[]
  total: number
  counts: MaterialCenterCounts
  last_synced_at?: string | null
}

export interface MaterialCenterSyncResponse {
  synced_count: number
  total_remote: number
  items: MaterialCenterItem[]
}

export interface MaterialWritebackResponse {
  ok: boolean
  readback_verified: boolean
  written_images: MaterialTypeKey[]
  written_copy_fields: string[]
  platform_auditing: MaterialTypeKey[]
  message: string
  item: MaterialCenterItem
}

export type MaterialBatchSlotType = MaterialTypeKey | 'copy'

export type MaterialBatchSlotStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'skipped'
  | 'stopped'
  | 'interrupted'

export type MaterialBatchJobStatus =
  | 'queued'
  | 'running'
  | 'stopping'
  | 'stopped'
  | 'completed'
  | 'interrupted'
  | 'failed'

export interface MaterialBatchSlotOut {
  slot_key: string
  center_item_id: string
  item_id: string
  item_title: string
  slot_type: MaterialBatchSlotType
  status: MaterialBatchSlotStatus
  candidate_id?: string | null
  skipped_reason?: string | null
  error?: string | null
  started_at?: string | null
  finished_at?: string | null
}

export interface MaterialBatchJobOut {
  job_id: string
  store_id: string
  status: MaterialBatchJobStatus
  only_pending: boolean
  stop_requested: boolean
  current_slot_key?: string | null
  slot_types: MaterialBatchSlotType[]
  total: number
  completed: number
  succeeded: number
  failed: number
  skipped: number
  stopped: number
  interrupted: number
  queued: number
  running: number
  error?: string | null
  slots: MaterialBatchSlotOut[]
  created_at: string
  updated_at: string
  finished_at?: string | null
}

export const COPY_LIMITS: Record<keyof MaterialCenterCopyDraft, number> = {
  sell_point_1: 12,
  sell_point_2: 12,
  short_title: 10,
  item_title_8: 8,
  recommend_reason: 10,
}

export const COPY_LABELS: Record<keyof MaterialCenterCopyDraft, string> = {
  sell_point_1: '卖点1',
  sell_point_2: '卖点2',
  short_title: '短标题',
  item_title_8: '宝贝名称',
  recommend_reason: '推荐理由',
}

function normUrlPath(url: string | null | undefined): string {
  const s = (url || '').trim()
  if (!s) return ''
  return s.replace(/^https?:/i, '').split('?')[0].replace(/_\d+x\d+[^.]*/, '')
}

export function isMaterialCandidateWritten(
  item: MaterialCenterItem,
  cand: MaterialCenterCandidate | null | undefined,
): boolean {
  if (!cand || cand.human_review?.decision !== 'approve') return false
  const writtenUrl = cand.human_review?.written_url
  if (!writtenUrl) return false
  const slot = item.qianniu_assets?.[cand.material_type]
  if (!slot?.url || slot.issue) return false
  return normUrlPath(writtenUrl) === normUrlPath(slot.url)
}

export function hasMaterialPendingWriteback(item: MaterialCenterItem): boolean {
  const types: MaterialTypeKey[] = ['white_bg', 'transparent', 'scene']
  for (const mt of types) {
    const cands = item.candidates.filter(c => c.material_type === mt)
    const approved = cands.find(c => c.human_review?.decision === 'approve')
    if (approved && !isMaterialCandidateWritten(item, approved)) {
      return true
    }
  }
  const remoteCopy = item.qianniu_assets?.copy_fields ?? {}
  return (Object.keys(COPY_LIMITS) as Array<keyof MaterialCenterCopyDraft>).some(k => {
    const draftVal = (item.copy_draft?.[k] || '').trim()
    const remoteVal = (remoteCopy[k] || '').trim()
    return draftVal.length > 0 && draftVal !== remoteVal
  })
}
