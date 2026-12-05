import type {
  AIReviewResult,
  AIReviewVerdict,
  CandidateOut,
  Main34Item,
  ManualFallbackSlot,
  SlotStateKind,
  WorkbenchItemStatus,
  WritebackPlanSlot,
} from '../../types'

export const DEFAULT_MANUAL_UPLOAD_URL =
  'https://myseller.taobao.com/home.htm/SellManage/all_sucai?current=1&pageSize=20'

export function manualGateKind(code?: string | null) {
  switch (code?.toLowerCase()) {
    case 'slider_captcha':
    case 'security_check_required': return 'verification'
    case 'login_required':
    case 'session_unavailable': return 'login'
    case 'publish_confirmation_required': return 'publish'
    default: return 'manual'
  }
}

export const MAX_MAIN_SLOTS = 5

export type SlotVisualState = 'empty' | 'filled' | 'unverified'

export interface SlotResolution {
  state: SlotVisualState
  count: number
}

/**
 * Align the 3:4 slot badge strictly with backend confirmation:
 * - empty: no images in Qianniu 3:4 slot
 * - filled: slot has images AND backend confirmed item.status === 'done'
 * - unverified: slot has images, but backend has not confirmed 3:4 compliance
 */
export function resolveSlotState(item: Main34Item): SlotResolution {
  const images = Array.isArray(item.current_3_4_images) ? item.current_3_4_images : []
  const count = images.length
  if (count === 0) {
    return { state: 'empty', count: 0 }
  }
  if (item.status === 'done') {
    return { state: 'filled', count }
  }
  return { state: 'unverified', count }
}

export interface ExtractedImageMeta {
  url: string
  width: number | null
  height: number | null
  sizeBytes: number | null
}

export function extractImageMeta(entry: unknown): ExtractedImageMeta {
  if (typeof entry === 'string') {
    return { url: entry, width: null, height: null, sizeBytes: null }
  }
  if (entry && typeof entry === 'object') {
    const obj = entry as Record<string, unknown>
    const url = String(obj.url || obj.src || obj.picture_path || obj.image_url || '')
    const width = typeof obj.width === 'number' ? obj.width : null
    const height = typeof obj.height === 'number' ? obj.height : null
    const sizeBytes = typeof obj.size_bytes === 'number' ? obj.size_bytes : null
    return { url, width, height, sizeBytes }
  }
  return { url: '', width: null, height: null, sizeBytes: null }
}

export function extractImageUrl(entry: unknown): string {
  return extractImageMeta(entry).url
}

export function getCandidateImageUrl(cand?: CandidateOut | null): string {
  if (!cand) return ''
  return cand.download_url || cand.image_url || cand.image_path || ''
}

export function hasCandidateRisk(risk?: string | null): boolean {
  if (!risk) return false
  const normalized = risk.trim().toLowerCase()
  return Boolean(normalized && normalized !== 'none')
}

export function formatCandidateFilename(
  itemId: string,
  slotIndex: number,
  ext = 'jpg',
  generationMethod?: string | null,
): string {
  const safeItem = itemId.trim().replace(/[^A-Za-z0-9_-]/g, '_') || 'item'
  const cleanExt = ext.replace(/^\.+/, '').toLowerCase() || 'jpg'
  const suffix = generationMethod === 'ai' ? '_ai' : ''
  return `1_${safeItem}_${slotIndex}${suffix}.${cleanExt}`
}

export function formatBytes(bytes?: number | null): string | null {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return null
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

export type ResolvedSlotVisualKind = SlotStateKind | 'unverified'

export interface ResolvedSlot {
  slotIndex: number
  sourceUrl: string | null
  referenceUrl: string | null
  referenceSlotIndex: number | null
  sourceWidth: number | null
  sourceHeight: number | null
  sourceSizeBytes: number | null
  state: ResolvedSlotVisualKind
  qianniuImageUrl: string | null
  candidate: CandidateOut | null
  squareCandidate: CandidateOut | null
  squareDisplayUrl: string | null
  displayUrl: string | null
  aiReview: AIReviewResult | null
  aiVerdict: AIReviewVerdict | null
  aiReasons: string[]
  humanDecision: 'approve' | 'reject' | null
  humanNote: string | null
  isApproved: boolean
  isRejected: boolean
  width: number | null
  height: number | null
  sizeBytes: number | null
}

export function hasValidOverride(candidate: CandidateOut) {
  const review = candidate.human_review
  return review?.decision === 'approve' && review.override_ai_reject === true &&
    parseCandidateAiReview(candidate)?.deterministic?.ok !== false
}

function parseCandidateAiReview(cand: CandidateOut | null): AIReviewResult | null {
  if (!cand || !cand.ai_review || typeof cand.ai_review !== 'object') return null
  return cand.ai_review as AIReviewResult
}

function extractCandidateReasons(cand: CandidateOut | null, aiReview: AIReviewResult | null): string[] {
  if (!aiReview) return []
  const raw = aiReview.reasons?.length ? aiReview.reasons : aiReview.vision?.reasons ?? []
  const list = raw.map(r => String(r).trim()).filter(Boolean)
  if (list.length > 0) return list
  const checks = aiReview.vision?.checks ?? []
  const checkReasons = checks
    .filter(c => c.passed === false)
    .map(c => c.reason || c.key)
    .filter(Boolean)
  if (checkReasons.length > 0) return checkReasons
  const legacyReject = (cand?.ai_review as Record<string, unknown> | null)?.reject_reason
  return typeof legacyReject === 'string' && legacyReject.trim() ? [legacyReject.trim()] : []
}

export function extractCandidateRejectReason(cand: CandidateOut | null): string {
  if (!cand) return ''
  const humanNote = typeof cand.human_review?.note === 'string' ? cand.human_review.note.trim() : ''
  if (humanNote) return humanNote
  const aiReview = parseCandidateAiReview(cand)
  return extractCandidateReasons(cand, aiReview).join('；')
}

const SLOT_FILENAME_RE = /^1_.+_([1-5])(?:_[A-Za-z0-9_]+)?\.(?:jpg|jpeg|png|webp)$/i

export function inferCandidateSlotIndex(cand: CandidateOut, fallbackPos: number): number {
  if (typeof cand.slot_index === 'number' && cand.slot_index >= 1 && cand.slot_index <= MAX_MAIN_SLOTS) {
    return cand.slot_index
  }
  if (typeof cand.source_index === 'number' && cand.source_index >= 1 && cand.source_index <= MAX_MAIN_SLOTS) {
    return cand.source_index
  }
  // Legacy backends without slot_states: Qianniu naming rule 1_<itemId>_<n>.<ext>.
  if (cand.image_path) {
    const base = cand.image_path.replace(/\\/g, '/').split('/').pop() || ''
    const m = SLOT_FILENAME_RE.exec(base)
    if (m) return Number(m[1])
  }
  return Math.min(MAX_MAIN_SLOTS, Math.max(1, fallbackPos + 1))
}

export function resolveItemSlots(item: Main34Item): ResolvedSlot[] {
  const sources = Array.isArray(item.source_images) ? item.source_images : []
  const current34 = Array.isArray(item.current_3_4_images) ? item.current_3_4_images : []
  const legacyCandidates = Array.isArray(item.candidates) && item.candidates.length > 0
    ? item.candidates
    : (item.latest_candidate || item.current_candidate)
      ? [item.latest_candidate || item.current_candidate!]
      : []

  const candidateBySlot = new Map<number, CandidateOut>()
  const squareCandidateBySlot = new Map<number, CandidateOut>()
  legacyCandidates.forEach((cand, idx) => {
    const slotIdx = inferCandidateSlotIndex(cand, idx)
    if (cand.target_aspect === '1:1') {
      if (!squareCandidateBySlot.has(slotIdx)) {
        squareCandidateBySlot.set(slotIdx, cand)
      }
      return
    }
    if (!candidateBySlot.has(slotIdx)) {
      candidateBySlot.set(slotIdx, cand)
    }
  })

  const slotStateByIdx = new Map(
    (Array.isArray(item.slot_states) ? item.slot_states : []).map(s => [s.slot_index, s]),
  )

  const slots: ResolvedSlot[] = []
  for (let slotIndex = 1; slotIndex <= MAX_MAIN_SLOTS; slotIndex++) {
    const srcMeta = extractImageMeta(sources[slotIndex - 1])
    const explicit = slotStateByIdx.get(slotIndex)
    const sourceUrl = srcMeta.url.trim() || null

    const currentMeta = extractImageMeta(current34[slotIndex - 1])
    const cand = explicit?.candidate ?? candidateBySlot.get(slotIndex) ?? null
    const sqCand = explicit?.square_candidate ?? squareCandidateBySlot.get(slotIndex) ?? null
    const savedRef = cand?.reference_images?.map(extractImageUrl).find(url => url.trim())?.trim()
    const refKey = savedRef?.replace(/^https?:/, '')
    const matchedIndex = refKey ? sources.slice(0, MAX_MAIN_SLOTS).findIndex(
      entry => extractImageUrl(entry).trim().replace(/^https?:/, '') === refKey,
    ) : -1
    const referenceSlotIndex = matchedIndex >= 0 ? matchedIndex + 1 : null
    const referenceUrl = savedRef || explicit?.source_image_url || sourceUrl
    const refMeta = matchedIndex >= 0 ? extractImageMeta(sources[matchedIndex])
      : referenceUrl === sourceUrl ? srcMeta : extractImageMeta(null)
    const aiReview = parseCandidateAiReview(cand)
    const aiVerdict: AIReviewVerdict | null = aiReview?.verdict ?? null
    const aiReasons = extractCandidateReasons(cand, aiReview)

    const rawDecision = cand?.human_review?.decision
    const humanDecision: 'approve' | 'reject' | null =
      rawDecision === 'approve' ? 'approve' : rawDecision === 'reject' ? 'reject' : null
    const humanNote = typeof cand?.human_review?.note === 'string' && cand.human_review.note.trim()
      ? cand.human_review.note.trim()
      : null

    let state: ResolvedSlotVisualKind
    let qianniuImageUrl: string | null = explicit?.qianniu_image_url ?? (currentMeta.url || null)

    if (explicit) {
      if (explicit.state === 'filled_on_qianniu' && explicit.verified === false) {
        state = 'unverified'
      } else {
        state = explicit.state
      }
    } else if (cand && getCandidateImageUrl(cand)) {
      state = 'candidate'
    } else if (currentMeta.url) {
      state = item.status === 'done' ? 'filled_on_qianniu' : 'unverified'
      qianniuImageUrl = currentMeta.url
    } else if (!sourceUrl && sources.length > 0) {
      state = 'no_source'
    } else {
      state = 'empty'
    }

    const candUrl = getCandidateImageUrl(cand) || null
    const displayUrl = state === 'candidate'
      ? candUrl
      : (state === 'filled_on_qianniu' || state === 'unverified')
        ? qianniuImageUrl
        : null

    const det = aiReview?.deterministic
    const width = cand?.width ?? det?.width ?? (state !== 'candidate' ? currentMeta.width : null) ?? null
    const height = cand?.height ?? det?.height ?? (state !== 'candidate' ? currentMeta.height : null) ?? null
    const sizeBytes = cand?.size_bytes ?? det?.size_bytes ?? (state !== 'candidate' ? currentMeta.sizeBytes : null) ?? null

    slots.push({
      slotIndex,
      sourceUrl,
      referenceUrl,
      referenceSlotIndex,
      sourceWidth: refMeta.width,
      sourceHeight: refMeta.height,
      sourceSizeBytes: refMeta.sizeBytes,
      state,
      qianniuImageUrl,
      candidate: cand,
      squareCandidate: sqCand,
      squareDisplayUrl: getCandidateImageUrl(sqCand) || null,
      displayUrl,
      aiReview,
      aiVerdict,
      aiReasons,
      humanDecision,
      humanNote,
      isApproved: humanDecision === 'approve',
      isRejected: humanDecision === 'reject' || (aiVerdict === 'reject' && Boolean(cand && !hasValidOverride(cand))),
      width,
      height,
      sizeBytes,
    })
  }
  return slots
}

export interface SlotSummary {
  total: number
  covered: number
  filledOnQianniu: number
  candidateCount: number
  approvedCount: number
  aiPassedCount: number
  aiNeedsHumanCount: number
  aiRejectedCount: number
  humanRejectedCount: number
  unverifiedCount: number
  emptyCount: number
  noSourceCount: number
  slots: ResolvedSlot[]
}

export function computeSlotSummary(item: Main34Item): SlotSummary {
  const slots = resolveItemSlots(item)
  let filledOnQianniu = 0
  let candidateCount = 0
  let approvedCount = 0
  let aiPassedCount = 0
  let aiNeedsHumanCount = 0
  let aiRejectedCount = 0
  let humanRejectedCount = 0
  let unverifiedCount = 0
  let emptyCount = 0
  let noSourceCount = 0

  for (const s of slots) {
    if (s.state === 'filled_on_qianniu') filledOnQianniu++
    else if (s.state === 'unverified') unverifiedCount++
    else if (s.state === 'empty') emptyCount++
    else if (s.state === 'no_source') noSourceCount++
    else if (s.state === 'candidate') {
      candidateCount++
      if (s.humanDecision === 'approve') approvedCount++
      else if (s.humanDecision === 'reject') humanRejectedCount++
      if (s.aiVerdict === 'pass') aiPassedCount++
      else if (s.aiVerdict === 'needs_human') aiNeedsHumanCount++
      else if (s.aiVerdict === 'reject' && s.isRejected) aiRejectedCount++
    }
  }

  const activeCandidates = slots.filter(s => s.state === 'candidate' && !s.isRejected).length
  const covered = filledOnQianniu + activeCandidates

  return {
    total: MAX_MAIN_SLOTS,
    covered,
    filledOnQianniu,
    candidateCount,
    approvedCount,
    aiPassedCount,
    aiNeedsHumanCount,
    aiRejectedCount,
    humanRejectedCount,
    unverifiedCount,
    emptyCount,
    noSourceCount,
    slots,
  }
}

export function countItemTargetSlots(item: Main34Item): number {
  if (Array.isArray(item.slot_states) && item.slot_states.length > 0) {
    if (item.status === 'ai_rejected') {
      const rej = item.slot_states.filter(
        s => (s.candidate?.ai_review as AIReviewResult | null)?.verdict === 'reject',
      ).length
      if (rej > 0) return rej
    }
    if (item.status === 'human_rejected') {
      const rej = item.slot_states.filter(
        s => s.candidate?.human_review?.decision === 'reject',
      ).length
      if (rej > 0) return rej
    }
    const emptyOrCand = item.slot_states.filter(
      s => s.state === 'empty' || s.state === 'candidate',
    ).length
    if (emptyOrCand > 0) return emptyOrCand
  }
  if (Array.isArray(item.candidates) && item.candidates.length > 0) {
    return item.candidates.length
  }
  if (Array.isArray(item.source_images) && item.source_images.length > 0) {
    return Math.min(MAX_MAIN_SLOTS, item.source_images.length)
  }
  return 1
}

export function getCheckCategoryMeta(key: string): { i18nKey: string; defaultLabel: string } | null {
  if (key === 'no_extra_items' || key === 'no_prohibited_overlay') {
    return {
      i18nKey: 'mainImageWorkbench.checkCategory.addedElements',
      defaultLabel: '新增文字/元素',
    }
  }
  if (key === 'text_matches_original') {
    return {
      i18nKey: 'mainImageWorkbench.checkCategory.originalTextDamaged',
      defaultLabel: '原有文字被改坏',
    }
  }
  if (key === 'same_product') {
    return {
      i18nKey: 'mainImageWorkbench.checkCategory.sameProduct',
      defaultLabel: '货对版',
    }
  }
  if (key === 'subject_intact' || key === 'no_artifacts' || key === 'appearance_consistent') {
    return {
      i18nKey: 'mainImageWorkbench.checkCategory.noDistortion',
      defaultLabel: '无变形',
    }
  }
  if (key === 'ad_law_compliant') {
    return {
      i18nKey: 'mainImageWorkbench.checkCategory.adLaw',
      defaultLabel: '广告法合规',
    }
  }
  if (key === 'platform_rule_compliant') {
    return {
      i18nKey: 'mainImageWorkbench.checkCategory.platformRule',
      defaultLabel: '平台规则',
    }
  }
  if (key === 'no_prohibited_hazardous') {
    return {
      i18nKey: 'mainImageWorkbench.checkCategory.safety',
      defaultLabel: '违禁/危险品',
    }
  }
  return null
}

export function resolveItemManualSlots(
  item: Main34Item,
  planSlots?: WritebackPlanSlot[],
): ManualFallbackSlot[] {
  const wb = item.latest_writeback
  if (Array.isArray(wb?.manual_slots) && wb.manual_slots.length > 0) {
    return wb.manual_slots
  }
  if (Array.isArray(wb?.manual_fallback?.slots) && wb.manual_fallback.slots.length > 0) {
    return wb.manual_fallback.slots
  }
  if (Array.isArray(planSlots) && planSlots.length > 0) {
    return planSlots.map(s => ({
      ...s,
      filename: s.filename || formatCandidateFilename(item.item_id, s.slot_index),
      source_index: s.source_index ?? s.slot_index,
    }))
  }
  return resolveItemSlots(item)
    .filter(s => s.state === 'candidate' && s.candidate)
    .map(s => ({
      slot_index: s.slotIndex,
      candidate_id: s.candidate!.candidate_id,
      filename: formatCandidateFilename(
        item.item_id,
        s.slotIndex,
        'jpg',
        s.candidate!.generation_method,
      ),
      source_index: s.candidate!.source_index ?? s.slotIndex,
      download_url: getCandidateImageUrl(s.candidate!),
      source_image_url: s.referenceUrl,
    }))
}

export interface StatusDescriptionMeta {
  i18nKey: string
  defaultDesc: string
}

export const STATUS_DESCRIPTIONS: Record<WorkbenchItemStatus, StatusDescriptionMeta> = {
  unscanned: {
    i18nKey: 'mainImageWorkbench.statusDesc.unscanned',
    defaultDesc: '尚未扫描千牛后台 3:4 主图位，可点击重新盘点或直接生成',
  },
  missing_3_4: {
    i18nKey: 'mainImageWorkbench.statusDesc.missing_3_4',
    defaultDesc: '这件商品还没有符合 3:4 比例的主图',
  },
  generating: {
    i18nKey: 'mainImageWorkbench.statusDesc.generating',
    defaultDesc: '正在根据原图制作 3:4 主图，完成后会自动检查',
  },
  ai_reviewing: {
    i18nKey: 'mainImageWorkbench.statusDesc.ai_reviewing',
    defaultDesc: '正在自动检查商品外观、文字和画面质量',
  },
  ai_rejected: {
    i18nKey: 'mainImageWorkbench.statusDesc.ai_rejected',
    defaultDesc: '自动质检发现画面问题，可查看原因后重新生成',
  },
  pending_human_review: {
    i18nKey: 'mainImageWorkbench.statusDesc.pending_human_review',
    defaultDesc: '候选图已做好，需要你确认效果后再补到千牛',
  },
  human_rejected: {
    i18nKey: 'mainImageWorkbench.statusDesc.human_rejected',
    defaultDesc: '已退回这张图，可按修改意见重新生成',
  },
  pending_writeback: {
    i18nKey: 'mainImageWorkbench.statusDesc.pending_writeback',
    defaultDesc: '你已确认可用，点击按钮即可放到千牛 3:4 素材位',
  },
  writing: {
    i18nKey: 'mainImageWorkbench.statusDesc.writing',
    defaultDesc: '正在把已确认的 3:4 主图填进千牛商品位',
  },
  pending_publish: {
    i18nKey: 'mainImageWorkbench.statusDesc.pending_publish',
    defaultDesc: '图已放进千牛草稿位，需在千牛点「发布」才会真正生效',
  },
  readback_checking: {
    i18nKey: 'mainImageWorkbench.statusDesc.readback_checking',
    defaultDesc: '正在重新打开千牛页面核对图片是否已生效',
  },
  done: {
    i18nKey: 'mainImageWorkbench.statusDesc.done',
    defaultDesc: '千牛商品已生效合规的 3:4 主图，无需再处理',
  },
  readback_failed: {
    i18nKey: 'mainImageWorkbench.statusDesc.readback_failed',
    defaultDesc: '千牛页面显示的图与候选图不一致，已暂停自动重传',
  },
  skipped: {
    i18nKey: 'mainImageWorkbench.statusDesc.skipped',
    defaultDesc: '已暂时跳过这件商品，需要时可随时重新生成',
  },
}

export function getStatusDescriptionMeta(status: string): StatusDescriptionMeta | null {
  return (STATUS_DESCRIPTIONS as Record<string, StatusDescriptionMeta | undefined>)[status] ?? null
}

/**
 * Format ``candidate.generation_note`` JSON into concise, readable Chinese
 * instead of showing raw ``block_densities`` arrays inside tooltips/modals.
 */
export function formatGenerationNoteSummary(note?: string | null): string | null {
  const raw = (note || '').trim()
  if (!raw) return null
  if (!raw.startsWith('{')) return raw
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (!parsed || typeof parsed !== 'object') return raw
    const parts: string[] = []
    if (typeof parsed.model === 'string' && parsed.model.trim()) {
      parts.push(`模型：${parsed.model.trim()}`)
    }
    if (typeof parsed.aspect_ratio === 'string' && parsed.aspect_ratio.trim()) {
      parts.push(`比例：${parsed.aspect_ratio.trim()}`)
    }
    if (Array.isArray(parsed.output_size) && parsed.output_size.length === 2) {
      parts.push(`输出：${parsed.output_size[0]}×${parsed.output_size[1]}`)
    }
    if (typeof parsed.revision_feedback === 'string' && parsed.revision_feedback.trim()) {
      parts.push(`按意见修改：${parsed.revision_feedback.trim()}`)
    }
    if (typeof parsed.prompt === 'string' && parsed.prompt.trim()) {
      parts.push(`提示词：${parsed.prompt.trim()}`)
    }
    const risk = typeof parsed.risk === 'string' ? parsed.risk : ''
    if (risk.includes('text_heavy')) {
      parts.push('原图文字较多，AI 已尽量保留原有文字')
    }
    return parts.length > 0 ? parts.join(' · ') : raw
  } catch {
    return raw
  }
}
