export type ImageSource = 'main34' | 'material' | 'buyershow' | 'free_studio' | 'imported'

export interface RedrawSourceOptions {
  reference_slots?: number[]
  borrow_source_slot?: number
  output_size?: string
  review_model?: string
  preset_slot_id?: string
  text_mode?: 'none' | 'overlay'
  text_blocks?: Array<{ type: 'title' | 'subtitle' | 'tags'; text: string }>
  engine_mode?: 'gateway' | 'chatgpt_same_conv'
  aspect_ratio?: string
  mode?: string
  draw_count?: '1' | '2' | 'random'
  enable_fission?: boolean
}
export type ReviewStatus = 'unreviewed' | 'pending_human' | 'approved' | 'ai_rejected' | 'human_rejected'
export type PromptOrigin = 'recorded' | 'partial' | 'reconstructed' | 'missing'

export interface ImageLibraryImage {
  id: string
  source: ImageSource
  candidate_id: string
  title: string
  name: string
  created_at: string
  store_id: string | null
  store_name: string | null
  item_id: string | null
  task_id: string | null
  session_id?: string | null
  turn_id?: string | null
  slot_index: number | null
  material_type: string | null
  model: string
  prompt: string
  custom_prompt: string
  prompt_origin: PromptOrigin
  time_origin: string
  generation_method: string
  generation_note: string
  target_aspect: string
  reference_images: string[]
  ai_review: Record<string, unknown> | null
  human_review: Record<string, unknown> | null
  review_status: ReviewStatus
  width: number
  height: number
  size_bytes: number
  tags: string[]
  limitations: string[]
  image_url: string
  thumbnail_url: string
  download_url: string
  archive_url: string
  favorite?: boolean
}

export interface ImageLibraryFilters {
  store_id: string
  source: ImageSource | ''
  review_status: ReviewStatus | ''
  start_date: string
  end_date: string
  tag: string[]
  q: string
  prompt_only?: boolean
  favorites_only?: boolean
  offset: number
  limit: number
}

export interface LibraryPage {
  items: ImageLibraryImage[]
  total: number
  limit: number
  offset: number
  stores: { id: string; name: string | null; count: number }[]
}

export interface LibraryTag { name: string; count: number }

export interface RedrawHandoff {
  version: 1
  target: ImageSource
  image_id: string
  candidate_id: string
  store_id: string | null
  item_id: string | null
  task_id: string | null
  session_id?: string | null
  turn_id?: string | null
  slot_index: number | null
  material_type: string | null
  prompt: string
  custom_prompt: string
  model: string
  target_aspect: string
  reference_image_url: string
  source_options?: RedrawSourceOptions
  reference_images: string[]
  prompt_origin: PromptOrigin
}
