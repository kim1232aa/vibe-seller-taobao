export type AspectRatio = '3:4' | '1:1' | '9:16'
export type VideoResolution = '480p' | '720p' | '1080p'
export type VideoComposeMode = 'auto' | 'carousel' | 'static'
export type VideoApiProtocol = 'auto' | 'seedance' | 'openai_videos'

export interface VideoModelDurationRange {
  min: number | null
  max: number | null
  step: number | null
  default: number | null
}

export interface VideoApiModelCapability {
  id: string
  aliases?: string[]
  duration_range?: VideoModelDurationRange
  aspect_ratios: string[]
  resolutions: string[]
  tasks: string[]
  protocol?: VideoApiProtocol
}

export interface VideoApiSettings {
  configured: boolean
  base_url: string
  base_url_set: boolean
  api_key_set: boolean
  api_key_masked: string
  env_override: boolean
  default_base_url: string
  protocol: VideoApiProtocol
  default_model: string
}

export interface VideoApiModelsResponse {
  models: VideoApiModelCapability[]
  count: number
  protocol: VideoApiProtocol
}
export type PromptMode =
  | 'taobao_storyboard'
  | 'stage4_unified'
  | 'muse_9image_reverse'
  | 'muse_shot_locked_dialogue'

export type ProjectStatus =
  | 'draft'
  | 'images_confirmed'
  | 'script_ready'
  | 'script_confirmed'
  | 'tts_ready'
  | 'video_ready'
  | 'draft_ready'
  | 'completed'
  | 'running'
  | 'paused_interrupted'
  | 'failed'

export interface MediaMetadata {
  duration: number
  width: number
  height: number
  fps: number | null
  aspect: string
  vcodec: string
  acodec: string
  has_audio: boolean
  size_bytes: number
}

export interface ProductAsset {
  asset_id: string
  filename: string
  rel_path: string
  preview_url: string
  source_type: 'upload' | 'local_path'
  source_name: string
  width: number
  height: number
  format: string
  size_bytes: number
  sha256: string
  created_at: string
}

export interface StoryboardShot {
  shot_id?: string
  shot_index: number
  start_sec?: number
  end_sec?: number
  duration_sec: number
  camera_move: string
  visual_prompt: string
  spoken_line: string
  subtitle_text: string
  image_asset_id: string | null
}

export interface ScriptStrategySnapshot {
  id: string
  num: number
  hook: string
  pain: string
  solution: string
  formula: string
  script_pattern: string
}

export interface ScriptPresetSnapshot {
  slot_id: string
  title: string
  style: string
  rendered_prompt: string
}

export interface Stage4ReverseResult {
  reverse_analysis: Record<string, unknown>
  rewritten_prompt: Record<string, unknown>
}

export interface MuseScriptResult {
  storyline: string
  voice_lock: string
  image_analyses: Array<Record<string, unknown>>
  segments: Array<Record<string, unknown>>
}

export interface ScriptValidationIssue {
  code: string
  path: string
  message: string
  expected?: string | null
  actual?: string | null
  rule?: string | null
}

export interface ScriptRepairAttempt {
  attempt: number
  round_index: number
  kind: 'initial' | 'generate' | 'repair'
  ok: boolean
  is_refusal: boolean
  issues: ScriptValidationIssue[]
  model_error?: string | null
  duration_ms: number
  prompt?: string | null
  raw_output?: string | null
  recorded_at: string
}

export interface ScriptDraftState {
  model_used: string | null
  prompt_mode: PromptMode
  has_spoken_line?: boolean
  summary: string
  voiceover_script: string
  strategy: ScriptStrategySnapshot | null
  preset: ScriptPresetSnapshot | null
  creative_prompt_key: string
  stage4_result?: Stage4ReverseResult | null
  muse_result?: MuseScriptResult | null
  shots: StoryboardShot[]
  repair_max_rounds?: number
  repair_rounds_used?: number
  repair_error_summary?: string
  repair_attempts?: ScriptRepairAttempt[]
  input_hash: string
  generated_at: string | null
  updated_at: string | null
}

export interface TtsState {
  voice: string
  rate: string
  mp3_rel_path: string | null
  srt_rel_path: string | null
  mp3_download_url: string | null
  srt_download_url: string | null
  size_bytes: number
  duration_sec: number | null
  srt_cues_count: number
  srt_preview: string[]
  input_hash: string
  generated_at: string | null
}

export interface VideoVersion {
  task_id: string
  created_at: string
  model: string
  status: string
  file_url?: string
  selected?: boolean
}

export interface VideoState {
  rel_path: string | null
  video_url: string | null
  download_url: string | null
  aspect_ratio: AspectRatio | '16:9'
  resolution: VideoResolution
  include_audio: boolean
  meta: MediaMetadata | null
  input_hash: string
  composed_at: string | null
}

export interface DraftState {
  draft_name: string | null
  draft_rel_dir: string | null
  zip_rel_path: string | null
  zip_download_url: string | null
  zip_size_bytes: number
  install_into_editor: boolean
  copied_targets: string[]
  skipped_targets: string[]
  summary_json?: string
  input_hash: string
  created_at: string | null
}

export interface ConfirmationsState {
  images: {
    confirmed: boolean
    confirmed_at: string | null
    note: string | null
    asset_ids: string[]
  }
  script: {
    confirmed: boolean
    confirmed_at: string | null
    note: string | null
  }
  output: {
    confirmed: boolean
    confirmed_at: string | null
    note: string | null
    confirm_video: boolean
    confirm_draft: boolean
  }
}

export interface RemoteTaskRecord {
  step: string
  task_id: string
  provider: string
  status: string
  input_hash: string
  output_path: string | null
  message: string | null
  created_at: string
  updated_at: string
  checked_at: string | null
}

export interface RecoveryInfo {
  needs_recovery: boolean
  recovered_at: string | null
  claim_action: string | null
  detail: string | null
}

export type VideoWritebackStatus =
  | 'idle'
  | 'running'
  | 'succeeded'
  | 'human_required'
  | 'failed'

export interface TaobaoVideoValidation {
  ok: boolean
  video_rel_path: string | null
  resolved_aspect: string | null
  meta: MediaMetadata | null
  errors: string[]
  warnings: string[]
  checked_at: string
}

export interface VideoWritebackState {
  status: VideoWritebackStatus
  step: string
  store_id: string | null
  item_id: string | null
  video_rel_path: string | null
  muse_group_id: string | null
  video_id: string | null
  video_url: string | null
  audit_status: string | null
  before_video_ids: string[]
  observed_video_ids: string[]
  readback_verified: boolean
  human_required: boolean
  punish_url: string | null
  error_code: string | null
  error_message: string | null
  validation: TaobaoVideoValidation | null
  started_at: string | null
  completed_at: string | null
  updated_at: string | null
}

export interface VideoWritebackStatusResponse {
  direct_available?: boolean
  project: VideoProject
  writeback: VideoWritebackState
  validation: TaobaoVideoValidation
  can_publish: boolean
  block_reason: string | null
  block_code: string | null
  edit_url: string | null
  challenge_action_url: string | null
}

export type CharacterGender = 'female' | 'male' | 'unspecified'
export type CharacterEthnicity =
  | 'asian'
  | 'european'
  | 'american'
  | 'african'
  | 'latino'
  | 'unspecified'
export type CharacterOrigin = 'none' | 'own_upload' | 'own_local' | 'synthetic_ai'
export type GridGenerationMode = 'none' | 'ai_gateway' | 'local_collage'

export interface GridReferenceState {
  requirements: string
  prompt: string
  aspect_ratio: AspectRatio
  model_used: string | null
  generation_mode: GridGenerationMode
  image_rel_path: string | null
  image_url: string | null
  download_url: string | null
  width: number
  height: number
  size_bytes: number
  shot_count: number
  source_asset_ids: string[]
  include_characters: boolean
  updated_at: string | null
  generated_at: string | null
}

export interface CharacterProfile {
  char_id: string
  name: string
  gender: CharacterGender
  ethnicity: CharacterEthnicity
  age_range: string
  role_type: string
  description: string
  prompt_preview: string
  source_origin: CharacterOrigin
  sheet_rel_path: string | null
  sheet_url: string | null
  sheet_download_url: string | null
  model_used: string | null
  width: number
  height: number
  size_bytes: number
  enabled: boolean
  updated_at: string
}

export interface CharacterSheetBoardState {
  discovery_notes: string
  discovery_model: string | null
  discovered_at: string | null
  characters: CharacterProfile[]
}

export interface CharacterFragmentOption {
  id: string
  label: string
  prompt: string
}

export interface CharacterFragmentsCatalog {
  ethnicities: CharacterFragmentOption[]
  genders: CharacterFragmentOption[]
  sheet_template_preview: string
  total_fragments: number
}

export interface Stage6ShotPromptItem {
  shot_id: string
  shot_index: number
  start_sec: number
  end_sec: number
  duration_sec: number
  prompt_en: string
  ref_order: string
  lip_sync: string
}

export interface Stage6ReferenceOrderItem {
  order: number
  group: 'grid' | 'product' | 'character' | 'reverse_frame'
  group_label: string
  label: string
  rel_path: string
  archive_path: string
  exists: boolean
}

export interface Stage6TemplateState {
  target_model: string
  render_mode_note: string
  constraints: string[]
  ten_section_prompt: string
  shot_prompts: Stage6ShotPromptItem[]
  checklist_columns: string[]
  checklist_rows: Array<Record<string, string>>
  checklist_markdown: string
  reference_order: Stage6ReferenceOrderItem[]
  markdown_rel_path: string | null
  markdown_download_url: string | null
  pack_zip_rel_path: string | null
  pack_zip_download_url: string | null
  pack_zip_size_bytes: number
  model_used: string | null
  generated_at: string | null
  updated_at: string | null
}

export interface VideoProject {
  id: string
  store_id: string | null
  item_id: string | null
  title: string
  product_name: string
  selling_points: string[]
  pain_points: string[]
  aspect_ratio: AspectRatio
  resolution: VideoResolution
  style: string
  strategy_id: string
  preset_slot_id: string
  prompt_mode: PromptMode
  creative_prompt_key: string
  has_spoken_line?: boolean
  status: ProjectStatus
  current_step: string
  completed_steps: string[]
  assets: ProductAsset[]
  confirmations: ConfirmationsState
  script: ScriptDraftState
  tts: TtsState
  video: VideoState
  draft: DraftState
  grid?: GridReferenceState
  characters?: CharacterSheetBoardState
  stage6_template?: Stage6TemplateState
  writeback?: VideoWritebackState
  remote_tasks: Record<string, RemoteTaskRecord>
  recovery_info: RecoveryInfo
  source_url?: string | null
  muse?: {
    source?: string
    group?: { id?: string; status?: string }
    merge?: {
      status?: string
      videoFile?: string
      srtFile?: string
      duration?: number
      width?: number
      height?: number
    }
  } | null
  acoustic_analysis?: AcousticAnalysisResult | null
  last_error: string | null
  created_at: string
  updated_at: string
}

export interface MarketingStrategyItem {
  id: string
  num: number
  hook: string
  pain: string
  solution: string
  formula: string
  script_pattern: string
}

export interface StylePresetItem {
  name: string
  description: string
  scene: string
}

export interface EcommercePresetSlot {
  slot_id: string
  kind: string
  index: number
  title: string
  desc: string
  template: string
}

export interface VoiceOption {
  key: string
  id: string
}

export interface RatioOption {
  value: AspectRatio
  label: string
  canvas: string
}

export interface StudioCapabilities {
  ffmpeg_available: boolean
  ffprobe_available: boolean
  edge_tts_available: boolean
  jianying_draft_available: boolean
  installed_draft_dirs: Array<{ app: string; path: string }>
}

export interface StudioCatalog {
  strategies: MarketingStrategyItem[]
  styles: StylePresetItem[]
  presets: EcommercePresetSlot[]
  prompt_modes: Array<{ id: PromptMode; label: string; contract: string }>
  creative_prompts: string[]
  voices: VoiceOption[]
  default_voice: string
  ratios: RatioOption[]
  models: {
    generation_models: string[]
    default_generation_model: string
    review_models: string[]
    default_review_model: string
    provider_names?: Record<string, string>
    model_labels?: Record<string, string>
    gateway_statuses?: Array<{
      id: string
      name: string
      ok: boolean
      error?: string | null
    }>
  }
  capabilities: StudioCapabilities
  video_api?: {
    configured: boolean
    protocol: VideoApiProtocol
    default_model: string
    models: VideoApiModelCapability[]
    fallback_models?: VideoApiModelCapability[]
  }
  character_fragments?: CharacterFragmentsCatalog
  stage6_default_constraints?: string[]
  batch_max_concurrency?: number
  render_mode_note?: string
}

export interface RecoveryScanResponse {
  scanned_count: number
  recovered_count: number
  unfinished_projects: VideoProject[]
  actions: Array<{
    project_id: string
    status: string
    claim_action: string | null
    detail: string | null
  }>
}

export interface BatchImageItem {
  file: string
  original_name: string
  mime_type: string
  size_bytes: number
  preview_url?: string
}

export interface BatchPublicItem {
  url: string
  project_id: string
  status: 'waiting' | 'running' | 'done' | 'failed' | 'stopped' | string
  step: string
  label: string
  note: string
  file: string
}

export interface BatchPublicJob {
  id: string
  status: 'waiting' | 'running' | 'done' | 'failed' | 'stopped' | string
  output_dir: string
  model: string
  stop_requested: boolean
  ratio: string
  duration: string
  concurrency: number
  stop_after_stage6?: boolean
  created_at: string
  updated_at: string
  current: number
  items: BatchPublicItem[]
}

export interface BatchStartOptions {
  output_dir: string
  model?: string
  ratio?: '9:16' | '16:9' | '1:1' | '3:4' | string
  duration?: string
  concurrency?: number
  images?: BatchImageItem[]
  female_characters?: BatchImageItem[]
  male_characters?: BatchImageItem[]
  urls?: string[]
  raw_links?: string
  store_id?: string | null
  product_name?: string
  selling_points?: string[]
  pain_points?: string[]
  style?: string
  strategy_id?: string
  preset_slot_id?: string
  prompt_mode?: PromptMode
  has_spoken_line?: boolean
  script_model?: string | null
  voice?: string
  rate?: string
  resolution?: VideoResolution
  fps?: number
  include_audio?: boolean
  export_draft?: boolean
  stop_after_stage6?: boolean
  reference_video_path?: string
  reverse_reference?: boolean
  local_asset_paths?: string[]
}

export interface BatchLastAssetsResponse {
  available: boolean
  source_job_id: string
  images: BatchImageItem[]
  female_characters: BatchImageItem[]
  male_characters: BatchImageItem[]
  missing_files: string[]
  output_dir: string
  model: string
  ratio: '9:16' | '3:4' | '1:1' | '16:9' | string
  duration: string
  concurrency: number
  product_name: string
  selling_points: string[]
  pain_points: string[]
  style: string
  strategy_id: string
  preset_slot_id: string
  prompt_mode: PromptMode
  has_spoken_line: boolean
  script_model: string | null
  voice: string
  rate: string
  resolution: VideoResolution
  fps: number
  include_audio: boolean
  export_draft: boolean
  stop_after_stage6: boolean
  reference_video_path: string
  reverse_reference?: boolean | null
}

export interface AcousticSentence {
  sentence_id: string
  start_sec: string
  end_sec: string
  duration_sec: string
  f0_hz: number
  gender: string
  speaker_source: string
  voice_id: string
  speaking_style: string
  audio_emotion: string
  emotion_intensity: string
  speech_pace: string
  continuity: string
  text: string
}

export type MuseRatio = '9:16' | '16:9' | '1:1'

export type MuseGroupStatus =
  | 'preparing'
  | 'submitting'
  | 'queued'
  | 'processing'
  | 'paused'
  | 'completed'
  | 'active'
  | 'error'

export type MuseSegmentStatus = 'idle' | 'running' | 'done' | 'error'

export type MuseWorkflowStatus =
  | 'stage6_required'
  | 'idle'
  | 'generating'
  | 'done'
  | 'error'

export interface MuseIssue {
  code: string
  message: string
}

export interface MuseSegmentState {
  segmentIndex: 1 | 2 | 3
  timeRange: string
  status: MuseSegmentStatus
  jobId: string | null
  taskId: string | null
  prompt: string
  spokenText: string
  storyboardFiles: string[]
  characterImageIds: string[]
  productImageIds: string[]
  customImageFiles: string[]
  styleTailFile: string | null
  videoFile: string | null
  srtFile: string | null
  actualDurationSec: number | null
  hasAudio: boolean | null
  whisperStatus: string | null
  transcript: string | null
  error: string | null
  errorCode: string | null
  updatedAt: string | null
}

export interface MuseGroupRun {
  id: string | null
  status: MuseGroupStatus
  createdAt: string | null
  updatedAt: string | null
}

export interface MuseMergeState {
  status: MuseSegmentStatus
  videoFile: string | null
  srtFile: string | null
  qualityReportFile: string | null
  totalDuration: number | null
  width: number | null
  height: number | null
  error: string | null
  errorCode: string | null
}

export interface MuseWorkflowState {
  projectId: string
  runId: string | null
  status: MuseWorkflowStatus
  ratio: MuseRatio
  runRatio: MuseRatio | null
  resolution: string
  segments: Record<'1' | '2' | '3', MuseSegmentState>
  manualSegments: Record<string, MuseSegmentState>
  group: MuseGroupRun | null
  merge: MuseMergeState
  fallback: MuseIssue | null
  error: string | null
  errorCode: string | null
  updatedAt: string | null
}

export interface MuseReferenceOption {
  kind: keyof MuseReferenceSelection
  slot?: number
  value: string
  label: string
  url: string
}

export interface MuseReferenceSelection {
  storyboardFiles: string[]
  characterImageIds: string[]
  productImageIds: string[]
  customImageFiles: string[]
}

export interface MuseQualityReportSegment extends MediaMetadata {
  index: number
}

export interface MuseQualityReport {
  duration: number
  width: number
  height: number
  fps: number | null
  aspect: string
  vcodec: string
  acodec: string
  has_audio: boolean
  size_bytes: number
  requested_resolution: string
  expected_duration: number
  segments: MuseQualityReportSegment[]
  warnings: string[]
}

export interface AcousticAnalysisResult {
  source_name: string
  duration_sec: number
  has_dialogue: boolean
  dialogue_type: string
  sentences: AcousticSentence[]
  summary: string
  project_id?: string | null
}
