import type { TFunction } from 'i18next'
import type { ImageLibraryImage, ImageSource, PromptOrigin, RedrawHandoff, ReviewStatus } from './types'

export function sourceLabel(t: TFunction, source: ImageSource) {
  return {
    main34: t('imageLibrary.source.main34', '主图补齐'),
    material: t('imageLibrary.source.material', '素材中心'),
    buyershow: t('imageLibrary.source.buyershow', '买家秀'),
    free_studio: t('imageLibrary.source.free_studio', '自由生图'),
    imported: t('imageLibrary.source.imported', 'PSD 导入'),
  }[source]
}

export function reviewLabel(t: TFunction, review: ReviewStatus) {
  return {
    unreviewed: t('imageLibrary.review.unreviewed', '未审核'),
    pending_human: t('imageLibrary.review.pending_human', '待人工确认'),
    approved: t('imageLibrary.review.approved', '人工已通过'),
    ai_rejected: t('imageLibrary.review.ai_rejected', 'AI 未通过'),
    human_rejected: t('imageLibrary.review.human_rejected', '人工已退回'),
  }[review]
}

export function promptOriginLabel(t: TFunction, origin: PromptOrigin) {
  return {
    recorded: t('imageLibrary.promptOrigin.recorded', '原始提示词快照'),
    reconstructed: t('imageLibrary.promptOrigin.reconstructed', '按现有模板重建'),
    partial: t('imageLibrary.promptOrigin.partial', '仅保留附加提示词'),
    missing: t('imageLibrary.promptOrigin.missing', '未保存提示词'),
  }[origin]
}

export function limitationLabel(t: TFunction, limitation: string) {
  const labels: Record<string, string> = {
    prompt_missing: t('imageLibrary.limit.prompt_missing', '来源未保存提示词，无法完整还原'),
    prompt_partial: t('imageLibrary.limit.prompt_partial', '仅保留用户附加词，完整请求未保存'),
    prompt_reconstructed: t('imageLibrary.limit.prompt_reconstructed', '提示词由当前模板重建，历史模板可能不同'),
    model_missing: t('imageLibrary.limit.model_missing', '来源未记录模型'),
    ai_review_missing: t('imageLibrary.limit.ai_review_missing', '未记录成品 AI 审核'),
    human_review_missing: t('imageLibrary.limit.human_review_missing', '尚无人工审核记录'),
    references_missing: t('imageLibrary.limit.references_missing', '未记录参考图'),
    generation_time_not_recorded: t('imageLibrary.limit.generation_time_not_recorded', '未保存生成时间，优先展示文件修改时间'),
    psd_flattened: t('imageLibrary.limit.psd_flattened', '已转为 PNG 参考图，未保留原 PSD 的可编辑图层'),
    asset_unavailable: t('imageLibrary.limit.asset_unavailable', '图片文件缺失或路径不在允许范围内'),
  }
  return labels[limitation] || limitation
}

export function formatTime(value: string, language: string) {
  if (!value) return '—'
  const date = new Date(/(?:Z|[+-]\d\d:\d\d)$/i.test(value) ? value : `${value}Z`)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(language)
}

export function formatBytes(value: number) {
  return value > 1024 * 1024 ? `${(value / 1024 / 1024).toFixed(1)} MB` : `${Math.ceil(value / 1024)} KB`
}

export function parseTags(value: string) {
  return [...new Set(value.split(/[,，\n]/).map(tag => tag.trim()).filter(Boolean))]
}

export function recordLabel(item: ImageLibraryImage) { return item.title || item.name }

export const IMAGE_LIBRARY_REDRAW_KEY = 'vibe-seller:image-library-redraw:v1'

export function saveRedrawHandoff(handoff: RedrawHandoff) {
  try { window.sessionStorage.setItem(IMAGE_LIBRARY_REDRAW_KEY, JSON.stringify(handoff)) } catch { return false }
  return true
}

export function consumeRedrawHandoff(): RedrawHandoff | null {
  try {
    const raw = window.sessionStorage.getItem(IMAGE_LIBRARY_REDRAW_KEY)
    if (!raw) return null
    window.sessionStorage.removeItem(IMAGE_LIBRARY_REDRAW_KEY)
    const data: unknown = JSON.parse(raw)
    if (!data || typeof data !== 'object') return null
    const item = data as Partial<RedrawHandoff>
    if (item.version !== 1 || !['main34', 'material', 'buyershow', 'free_studio', 'imported'].includes(item.target || '')
      || typeof item.image_id !== 'string' || !item.image_id.startsWith(`${item.target}:`)
      || typeof item.candidate_id !== 'string'
      || typeof item.prompt !== 'string' || typeof item.custom_prompt !== 'string'
      || typeof item.model !== 'string' || typeof item.target_aspect !== 'string'
      || !['recorded', 'partial', 'missing', 'reconstructed'].includes(item.prompt_origin || '')
      || !Array.isArray(item.reference_images) || !item.reference_images.every(value => typeof value === 'string')
      || ![item.store_id, item.item_id, item.task_id, item.material_type].every(value => value === null || typeof value === 'string')
      || !(item.slot_index === null || (Number.isInteger(item.slot_index) && Number(item.slot_index) > 0))
      || item.reference_image_url !== `/api/image-library/images/${encodeURIComponent(item.image_id)}/file`) return null
    if (item.target === 'free_studio' && ![item.session_id, item.turn_id].every(value =>
      typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value))) return null
    return item as RedrawHandoff
  } catch { return null }
}
