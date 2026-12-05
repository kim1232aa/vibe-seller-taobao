import type { Main34AiModels } from '../../api'

export type DetailSlotStatus = 'idle' | 'generating' | 'succeeded' | 'failed' | 'stopped'
export type DetailReviewVerdict = 'pass' | 'reject' | 'needs_human'
export type DetailHumanDecision = 'approve' | 'reject'

export interface DetailReference {
  ref_id: string
  filename: string
  rel_path: string
  width: number
  height: number
  size_bytes: number
  source_url: string | null
  preview_url: string
  created_at: string
}

export interface DetailReviewDeterministic {
  ok: boolean
  reasons: string[]
  width: number | null
  height: number | null
  image_format: string | null
  size_bytes: number
  expected_aspect: string
  requested_resolution?: string
}

export interface DetailAIReview {
  verdict: DetailReviewVerdict
  reasons: string[]
  checks: Record<string, boolean>
  observed_subject: string
  compliance_issues: string[]
  model: string | null
  deterministic: DetailReviewDeterministic | null
}

export interface DetailHumanReview {
  decision: DetailHumanDecision
  note: string | null
  checklist: Record<string, boolean>
  reviewed_at: string
}

export interface DetailSlot {
  slot_id: string
  index: number
  stage_name: string
  title: string
  desc: string
  template: string
  default_template: string
  is_custom: boolean
  prompt: string
  aspect_ratio: string
  resolution?: string
  ref_image_index: number
  status: DetailSlotStatus
  error_code: string | null
  error_message: string | null
  image_rel_path: string | null
  image_url: string | null
  download_url: string | null
  width: number | null
  height: number | null
  raw_width: number | null
  raw_height: number | null
  size_bytes: number | null
  model_used: string | null
  ai_review: DetailAIReview | null
  human_review: DetailHumanReview | null
  updated_at: string
}

export interface DetailBatchState {
  running: boolean
  stop_requested: boolean
  total: number
  completed: number
  succeeded: number
  failed: number
  current_slot_ids: string[]
  started_at: string | null
  finished_at: string | null
}

export interface DetailProductProfile {
  category: string
  materials: string
  pain_point_test: string
  layer_structure: string
  scale_props: string[]
  primary_scene: string
  sub_scenes: string[]
  style_recommend: string
}

export type DetailCompositionRole = 'prefix' | 'long' | 'suffix'

export interface DetailCompositionImage {
  filename: string
  rel_path: string
  width: number
  height: number
  url: string
}

export interface DetailProject {
  id: string
  store_id: string
  store_slug: string
  item_id: string
  title: string
  product_name: string
  selling_points: string[]
  preset_style: string
  user_hints: string
  target_width_px: number
  default_aspect_ratio: string
  default_resolution?: string
  ai_model: string
  review_model: string
  auto_review: boolean
  profile: DetailProductProfile
  references: DetailReference[]
  composition?: Record<DetailCompositionRole, DetailCompositionImage | null>
  slots: DetailSlot[]
  batch_state: DetailBatchState
  created_at: string
  updated_at: string
}

export interface DetailWidthPreset {
  width: number
  label: string
  verified: boolean
  note: string
}

export interface DetailSpecMetadata {
  default_width_px: number
  allowed_widths: number[]
  width_presets: DetailWidthPreset[]
  default_aspect_ratio: string
  aspect_ratios: string[]
  default_resolution?: string
  allowed_resolutions?: string[]
  max_bytes: number
  min_acceptable_width_px: number
  fallback_split_height_px: number
  style_presets: Record<string, string>
  unverified_notes: string[]
}

export interface DetailModelResolutionOption {
  value: string
  label: string
  aspects: string[]
  default_aspect: string
  pixels?: Record<string, [number, number]>
}

export interface DetailModelCapability {
  known_profile: boolean
  is_video: boolean
  unsupported_model_tier: boolean
  resolutions: DetailModelResolutionOption[]
  default_resolution: string
  default_aspect: string
  allows_auto_aspect: boolean
  pixels_by_tier?: Record<string, Record<string, [number, number]>>
}

export interface DetailStudioAiModels extends Main34AiModels {
  model_capabilities?: Record<string, DetailModelCapability>
  spec: DetailSpecMetadata
  template_variables: Array<{ name: string; desc: string }>
}

export interface StoreItemSummary {
  source: 'material_center' | 'main_3_4'
  item_id: string
  title: string
  cover_url: string | null
  reference_urls: string[]
  selling_points: string[]
}

export const DETAIL_REJECT_SUGGESTIONS = [
  '商品外观或材质与参考图不一致',
  '画面文字存在乱码/错别字/虚构印章',
  '构图与当前详情卡位功能不匹配',
  '存在拼图割裂感或异常黑边/白边',
  '包含疑似广告法极限词或违禁内容',
] as const

export const DETAIL_HUMAN_CHECKLIST = [
  { key: 'same_product', label: '商品主体、颜色与细节与参考图完全一致' },
  { key: 'stage_fit', label: '构图贴合当前详情页版块功能，无严重裁切' },
  { key: 'no_bad_text', label: '无乱码伪文字、无虚构认证与极限违禁词' },
] as const
