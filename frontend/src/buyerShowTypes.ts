export type BuyerShowTaskStatus =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'skipped'
  | 'stopped'
export type BuyerShowMode = 'triptych' | 'single'
export type BuyerShowEngineMode = 'gateway' | 'chatgpt_same_conv'
export type BuyerShowDrawCount = '1' | '2' | 'random'
export type BuyerShowHumanDecision = 'approve' | 'reject'

export interface BuyerShowProductProfile {
  enabled: boolean
  category: string
  name: string
  usage: string
  image_id?: string | null
  image_url?: string | null
}

export interface BuyerShowReverseInfo {
  raw_report: string
  fields: Record<string, string>
  main_color: string
  scene_prompt_cn: string
  scene_prompt_en: string
  model_used: string
  conversation_id?: string
  message_id?: string
}

export interface BuyerShowDrawnImageRef {
  name: string
  url: string
  color_id: string
  color_name: string
}

export interface BuyerShowSplitFrame {
  index: number
  label: string
  filename: string
  url: string
  download_url: string
  width: number
  height: number
}

export interface BuyerShowHumanReview {
  decision: BuyerShowHumanDecision
  note: string
  reviewed_at: string
}

export interface BuyerShowTask {
  task_id: string
  title: string
  source_image_id: string
  source_filename: string
  source_url: string
  source_relative_path?: string | null
  enable_fission?: boolean
  mode: BuyerShowMode
  engine_mode: BuyerShowEngineMode
  aspect_ratio: string
  status: BuyerShowTaskStatus
  error_code?: string | null
  error_message?: string | null
  reverse_info?: BuyerShowReverseInfo | null
  conversation_id: string
  message_id: string
  detected_color: string
  matched_color_id: string
  matched_color_name: string
  is_fallback_color: boolean
  decision_reason: string
  drawn_images: BuyerShowDrawnImageRef[]
  panorama_url?: string | null
  panorama_download_url?: string | null
  panorama_width?: number | null
  panorama_height?: number | null
  splits: BuyerShowSplitFrame[]
  generation_model: string
  review_model: string
  custom_prompt: string
  draw_count: BuyerShowDrawCount
  product_profile?: BuyerShowProductProfile | null
  human_review?: BuyerShowHumanReview | null
  export_allowed: boolean
  elapsed_s?: number | null
  created_at: string
  updated_at: string
}

export interface BuyerShowColorImage {
  index: number
  name: string
  url: string
  exists: boolean
}

export interface BuyerShowColorQueue {
  id: string
  name: string
  folder: string
  current_index: number
  count: number
  images: BuyerShowColorImage[]
}

export interface BuyerShowColorLibrary {
  draw_count_default: number
  fallback_strategy: string
  queues: BuyerShowColorQueue[]
}

export interface BuyerShowColorMatchPreview {
  ok: boolean
  matched_color_id: string
  matched_color_name: string
  is_fallback: boolean
  decision_reason: string
  preview_images: BuyerShowDrawnImageRef[]
}

export interface BuyerShowGatewayStatus {
  vision_ready: boolean
  generation_ready: boolean
  vision_reason: string
  generation_reason: string
  same_conv_available: boolean
  same_conv_reason: string
}

export interface BuyerShowStatus {
  ok: boolean
  gateway: BuyerShowGatewayStatus
  product_profile: BuyerShowProductProfile
  color_library_error?: string | null
  task_count: number
  succeeded_count: number
  approved_count: number
  failed_count: number
}

export interface BuyerShowAiModels {
  generation_models: string[]
  default_generation_model: string
  review_models: string[]
  default_review_model: string
  provider_names: Record<string, string>
  model_labels: Record<string, string>
  gateway: BuyerShowGatewayStatus
}

export interface BuyerShowBatchGenerateResponse {
  ok: boolean
  total: number
  succeeded_count: number
  failed_count: number
  skipped_count?: number
  stopped_count?: number
  circuit_broken?: boolean
  circuit_breaker_threshold?: number
  consecutive_failures?: number
  stopped?: boolean
  tasks: BuyerShowTask[]
}

export interface BuyerShowFolderEntry {
  task_id: string
  relative_path: string
}

export interface BuyerShowFolderImport {
  task: BuyerShowTask
  relative_path: string
  reused: boolean
}
