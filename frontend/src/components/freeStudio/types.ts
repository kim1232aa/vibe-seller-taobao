import type { ReferenceImageUsage, ReferenceStrengths } from './referenceControl'

export type FreeStudioMode = 'generate' | 'edit'
export type FreeStudioTurnStatus = 'queued' | 'generating' | 'success' | 'error' | 'canceled'
export type FreeStudioImageStatus = 'loading' | 'success' | 'error' | 'canceled'

export interface ReferenceAsset {
  ref_id: string
  name: string
  usage: ReferenceImageUsage
  width: number
  height: number
  size_bytes: number
  url: string
}

export interface GeneratedImageItem {
  id: string
  index: number
  status: FreeStudioImageStatus
  image_url: string | null
  download_url: string | null
  width: number
  height: number
  size_bytes: number
  error: string | null
}

export interface ReplyContext {
  source_turn_id: string
  source_prompt: string
  ai_message: string
}

export interface FreeStudioTurn {
  id: string
  prompt: string
  effective_prompt: string
  model: string
  provider: string
  mode: FreeStudioMode
  output_size: string
  aspect_ratio: string
  resolved_aspect_ratio: string
  target_pixels: number[] | null
  count: number
  references: ReferenceAsset[]
  reference_strengths: ReferenceStrengths
  images: GeneratedImageItem[]
  status: FreeStudioTurnStatus
  error: string | null
  prompt_deleted: boolean
  results_deleted: boolean
  reply_context: ReplyContext | null
  created_at: string
  updated_at: string
}

export interface FreeStudioSessionSummary {
  id: string
  title: string
  turn_count: number
  active_count: number
  created_at: string
  updated_at: string
}

export interface FreeStudioSessionDetail {
  id: string
  title: string
  created_at: string
  updated_at: string
  turns: FreeStudioTurn[]
}

export interface ResolutionOption {
  value: string
  label: string
  aspects: string[]
}

export interface ModelCapability {
  known_profile: boolean
  is_video: boolean
  unsupported_model_tier: boolean
  resolutions: ResolutionOption[]
  default_resolution: string
  default_aspect: string
  allows_auto_aspect: boolean
}

export interface GatewayHealthKeyRow {
  identity: string
  masked: string
  health_score: number
  inflight: number
  cooldown_blocked: boolean
  status: string
}

export interface GatewayHealthRow {
  id: string
  name: string
  key_count: number
  cooled_count: number
  inflight_total: number
  keys: GatewayHealthKeyRow[]
}

export interface FreeStudioModelsResponse {
  generation_models: string[]
  default_generation_model: string
  model_labels: Record<string, string>
  provider_names: Record<string, string>
  model_capabilities: Record<string, ModelCapability>
  gateway_statuses: Array<{
    id: string
    name: string
    ok: boolean
    error: string | null
    generation_count: number
  }>
  gateway_health: GatewayHealthRow[]
  gateway_ready: boolean
  gateway_reason: string
  chatgpt_pool?: {
    available: boolean
    reason: string
    models: Array<{
      id: string
      display_name: string
      available: boolean
      unavailable_reason: string
    }>
  } | null
  fake: boolean
}

export interface TurnActionResponse {
  session: FreeStudioSessionDetail
  turn: FreeStudioTurn
}

export type CanvasNodeKind = 'reference' | 'character' | 'scene' | 'prop' | 'image'
export type CanvasEdgeUsage = 'auto' | ReferenceImageUsage

export interface CanvasViewport {
  x: number
  y: number
  zoom: number
}

export interface CanvasNode {
  id: string
  kind: CanvasNodeKind
  title: string
  x: number
  y: number
  width: number
  description: string
  prompt: string
  usage: ReferenceImageUsage
  ref_id: string | null
  source_ref_id: string | null
  width_px: number
  height_px: number
  model: string
  output_size: string
  aspect_ratio: string
  count: number
  reference_strengths: ReferenceStrengths
  turn_id: string | null
  image_id: string | null
  metadata: Record<string, unknown>
  image_url: string | null
  source_image_url: string | null
}

export interface CanvasEdge {
  id: string
  source: string
  target: string
  usage: CanvasEdgeUsage
  label: string
}

export interface CanvasSummary {
  id: string
  title: string
  session_id: string | null
  node_count: number
  edge_count: number
  created_at: string
  updated_at: string
}

export interface CanvasProject {
  id: string
  title: string
  session_id: string | null
  viewport: CanvasViewport
  nodes: CanvasNode[]
  edges: CanvasEdge[]
  session: FreeStudioSessionDetail | null
  created_at: string
  updated_at: string
}

export interface CanvasNodePreview {
  node_id: string
  mode: FreeStudioMode
  prompt: string
  effective_prompt: string
  model: string
  provider: string
  output_size: string
  aspect_ratio: string
  count: number
  references: ReferenceAsset[]
  reference_strengths: ReferenceStrengths
  gateway_ready: boolean
  gateway_reason: string
}

export interface CanvasNodeGenerateResponse {
  canvas: CanvasProject
  session: FreeStudioSessionDetail
  turn: FreeStudioTurn
}

export interface ImageSourceRefInput {
  ref_id?: string | null
  session_id?: string | null
  turn_id?: string | null
  image_id?: string | null
  usage?: ReferenceImageUsage
  name?: string | null
}

export interface ImageEditResult {
  asset: ReferenceAsset
  source_ref_id: string | null
  operation: string
  note: string
}

export interface ImageSplitResult {
  assets: ReferenceAsset[]
  source_ref_id: string | null
  operation: string
}

export interface HistoryImageItem {
  session_id: string
  session_title: string
  turn_id: string
  image_id: string
  prompt: string
  model: string
  mode: FreeStudioMode
  output_size: string
  aspect_ratio: string
  width: number
  height: number
  size_bytes: number
  references: ReferenceAsset[]
  reference_strengths: ReferenceStrengths
  image_url: string
  download_url: string
  created_at: string
}

export interface CapabilityOperation {
  id: string
  label: string
  available: boolean
  kind: string
  status: string
  note: string
}

export interface PromptTemplateItem {
  id: string
  category: string
  title: string
  prompt: string
}

export interface PromptLibraryItem extends PromptTemplateItem {
  source: 'builtin' | 'user'
  created_at: string | null
  updated_at: string | null
}

export type PromptLibraryInput = Pick<PromptLibraryItem, 'title' | 'category' | 'prompt'>

export interface FreeStudioCapabilities {
  fake: boolean
  gateway_ready: boolean
  gateway_reason: string
  assistant_ready: boolean
  assistant_model: string
  assistant_reason: string
  online_gateways: string[]
  operations: CapabilityOperation[]
  prompt_templates: PromptTemplateItem[]
}

export interface FreeStudioDraft {
  reference: ReferenceAsset
  prompt: string
  model: string
  aspect: string
  outputSize: string
  sessionId?: string | null
}

export interface AssistantDraft {
  prompt: string
  aspect_ratio: string
  output_size: string
}

export interface AssistantAskResponse {
  mode: 'ask' | 'image'
  reply: string
  model: string
  fake: boolean
  draft: AssistantDraft | null
}
