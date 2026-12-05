// ─── Types ───────────────────────────────────────────
export type ServerPlatform = 'mac' | 'windows' | 'wsl' | 'linux'
export interface ServerInfo {
  platform: ServerPlatform
  version: string
  commit: string | null
}
export interface ReleaseNote {
  version: string; name: string; body: string; url: string; published_at: string | null;
}
export interface UpdateCheckResult {
  dev: boolean
  update_available?: boolean
  current_version?: string
  latest_version?: string
  channel?: 'stable' | 'nightly'
  platform?: ServerPlatform
  upgrade_command?: string | null
  download_url?: string | null
  releases_page_url?: string
  releases?: ReleaseNote[]
  /** True when this install updates in-app (background download +
   *  "重启并更新"); false → the popup shows the manual upgrade path. */
  in_app_update?: boolean
  /** Release notes of all pending versions merged by section, newest
   *  version first (app/release_notes.py). */
  highlights?: ReleaseHighlight[]
  notes?: ReleaseNoteItem[]
}
export interface ReleaseHighlight { version: string; zh: string; en: string }
export interface ReleaseNoteItem { version: string; text: string }
/** GET /api/system/release-notes?since=&until= — the merged notes for a
 *  range this server already crossed. /update-check cannot describe it:
 *  it only ever lists releases NEWER than the running version. */
export interface ReleaseNotesRange {
  since: string
  until: string
  /** Version tags, newest first — not the release objects. */
  releases: string[]
  highlights: ReleaseHighlight[]
  notes: ReleaseNoteItem[]
}
export type AutoUpdateState = 'idle' | 'downloading' | 'ready' | 'error' | 'restarting'
/** Which of the two apply paths a release is on. `pip` changes only the
 *  Python package (a few MB, applied by the server itself when idle);
 *  `installer` changes the bundled runtime, so nothing happens until an
 *  admin clicks. null = nothing is staged. */
export type UpdatePath = 'pip' | 'installer'
export type LastUpdateOutcome = 'ok' | 'rolled_back' | 'failed'
/** How the last apply was started: by the idle watcher, or by a click
 *  (the latter after the ready-but-never-idle day was up). */
export type LastUpdateTrigger = 'auto_idle' | 'manual' | 'manual_after_24h'
/** What the PREVIOUS apply did, kept by the server across restarts
 *  (`<VIBE_HOME>/updates/last.json`). Without it a rolled-back update
 *  would look like one that never happened. */
export interface LastUpdate {
  status: LastUpdateOutcome
  from: string
  to: string
  /** ISO8601 UTC. */
  at: string
  path: UpdatePath
  trigger: LastUpdateTrigger
  stage: string | null
  error: string | null
  error_class: string | null
  seconds: number | null
}
export interface UpdateStatus {
  supported: boolean
  state: AutoUpdateState
  version: string | null
  current_version: string
  downloaded_bytes: number | null
  total_bytes: number | null
  error: string | null
  running_tasks: number
  platform: ServerPlatform
  path: UpdatePath | null
  /** True exactly when the server will apply this on its own: the pip
   *  path, AND not a release it already applied and had to put back.
   *  A rolled-back release is never auto-applied a second time — an
   *  admin's click is the only thing that runs it again. */
  auto_apply: boolean
  /** The release an apply already rolled back (or failed to install),
   *  when that is the one on offer. Null for every other version: a
   *  newer release clears it and auto-apply comes back by itself. */
  refusal: { version: string; status: string; stage: string | null } | null
  /** The server's answer to "should we ask the admin?" — installer: as
   *  soon as it is ready; pip: only after a day of never being idle.
   *  The frontend reads this flag and keeps no timer of its own. */
  popup_due: boolean
  /** Epoch seconds when this version reached `ready`, or null. */
  ready_since: number | null
  last_update: LastUpdate | null
}
export type ExternalBrowserOwnership = 'mine' | 'other' | 'unknown'
export interface ExternalBrowserMeta {
  pid: number | null; user_data_dir: string | null;
  bound_at: string | null; ownership: ExternalBrowserOwnership;
}
export interface Store {
  id: string; name: string; browser_backend: string; browser_config: Record<string, unknown>;
  ziniao_account_id: string | null; browser_oauth: string | null;
  platforms: string[]; countries: string[];
  platform_countries: Record<string, string[]>;
  external_cdp_port?: number | null;
  external_cdp_meta?: ExternalBrowserMeta | null;
  created_at: string; updated_at: string;
}
export interface Task extends TaskUsage {
  id: string; store_id: string | null; parent_task_id?: string | null; title: string; description: string | null;
  status: string; plan: string | null; plan_history: string | null; result: string | null; todos: string | null;
  // Last submission, kept even when a stop gate refused it, plus that
  // refusal as a JSON string[] of unmet gaps. See app/task_outcome.py.
  submitted_result?: string | null; review_gaps?: string | null; submission_count?: number;
  wait_condition: string | null;
  error: string | null; error_category: string | null;
  plan_mode: boolean; is_plan_only?: boolean; ai_profile_id: string | null;
  ai_model?: string | null;
  schedule_id: string | null;
  batch_id: string | null;
  created_by_name: string | null;
  // `updated_at` is on every task the API returns (TaskResponse); it was
  // simply never declared here, so code sorting by last activity could
  // not be type-checked.
  created_at: string; updated_at: string; started_at: string | null; completed_at: string | null;
}
/** Live usage meter (app/task_usage.py) — on the task row and pushed
 *  during a run as the `task_usage` SSE event, with these names. */
export interface TaskUsage {
  cost_usd?: number | null
  input_tokens?: number | null
  output_tokens?: number | null
  cache_read_tokens?: number | null
  cache_write_tokens?: number | null
  context_tokens?: number | null
  context_window?: number | null
  usage_model?: string | null
  /** catalog = priced from the provider's rates · included = plan /
   *  free model · unpriced = model not in the catalog. */
  cost_basis?: 'catalog' | 'included' | 'unpriced' | null
  num_turns?: number | null
}
export const TASK_USAGE_FIELDS = [
  'cost_usd', 'input_tokens', 'output_tokens', 'cache_read_tokens',
  'cache_write_tokens', 'context_tokens', 'context_window', 'usage_model',
  'cost_basis', 'num_turns',
] as const satisfies readonly (keyof TaskUsage)[]
export interface TaskStep {
  id: string; task_id: string; step_index: number; name: string;
  action_type: string; status: string; screenshot_id: string | null; error: string | null;
}
export interface PendingFile {
  id: string;
  file: File;
  preview: string;
  name: string;
}
/** A chat attachment uploaded to staging (outside the agent's cwd) and
 *  waiting for Send. Carries a preview URL, never an absolute path. */
export interface StagedAttachment {
  id: string;
  filename: string;
  contentType: string;
  url: string;
}
export interface WsFile {
  path: string;
  name: string;
  size: number;
  has_content?: boolean;
}
export interface WsStoreProfile {
  slug: string;
  path: string;
  files: WsFile[];
  file_count: number;
  has_content: boolean;
  data_path: string;
  data_files: WsFile[];
  data_file_count: number;
}
export interface WsSkill {
  slug: string;
  path: string;
  files: WsFile[];
  file_count: number;
  description: string;
  source: 'builtin' | 'imported' | 'custom';
  origin_url?: string;
}
export interface WsStructured {
  skills: WsSkill[];
  store_profiles: WsStoreProfile[];
  project_knowledge: WsFile[];
  local_knowledge: WsFile[];
  root_files: WsFile[];
}
export interface AgentMessage {
  role: string;
  content: string;
}
export interface TodoItem {
  content: string;
  status: 'pending' | 'in_progress' | 'completed';
  activeForm: string;
}
export interface ZiniaoAccount {
  id: string; name: string; company: string; username: string;
  socket_port: number; client_path: string | null; created_at: string;
}
export interface ZiniaoBrowserProfile {
  browser_name: string;
  browser_oauth: string;
}
export interface YuehulianStore {
  name: string;
  platform: string;
  remote_env: string;
}
export type ProfileBackend = 'auto' | 'claude' | 'kimi' | 'direct'
export type ProfileApiFormat = 'auto' | 'anthropic' | 'openai'

export interface Profile {
  id: string
  name: string
  description: string
  env: Record<string, string>
  load_global_mcp?: boolean
  backend?: ProfileBackend
  api_format?: ProfileApiFormat
}
export interface AuthUser {
  id: string; username: string; email: string | null; role: string; is_active: boolean;
  avatar_url: string | null; plan_mode_default: boolean; debug_mode: boolean; default_profile_id: string; sync_profile_to_schedules: boolean; created_at: string;
}
export interface EventItem {
  id: string; channel_message_id: string | null; channel_type: string | null;
  store_id: string | null; title: string; description: string | null;
  event_date: string | null; deadline: string | null; platform: string | null;
  source_text: string | null; status: string; sync_backend: string | null;
  sync_id: string | null; sync_error: string | null;
  case_id: string | null; assignees: string | null; created_by: string | null;
  priority: number; created_at: string; updated_at: string;
}
export interface EventActivity {
  id: string; event_id: string; user_id: string | null; actor_type: string;
  action: string; content: string; extra_data: string | null; created_at: string;
}

// One selectable image model, as served by GET /api/vision/config and
// the image_request SSE event. Price is a per-image hint in both USD
// and (fixed-rate) CNY; the UI shows one based on the active language.
export interface ImageModelOption {
  id: string
  provider: string
  label: string
  usd: number
  cny: number
  default?: boolean
  aspect_ratios?: string[]
  supports_references?: boolean
  max_references?: number
}

// ─── Conversation stream types ───────────────────────
export type ConversationItemType =
  | 'plan' | 'user_message' | 'agent_message'
  | 'streaming' | 'question' | 'execution_separator'
  | 'result' | 'tool_call' | 'thinking' | 'answer'
  | 'image_request' | 'generated_image' | 'notice'

export interface PlanVersion {
  version: number
  content: string
  isCurrent: boolean
}

/** A backend-authored transcript notice (role `notice`, JSON body). */
export interface TaskNotice {
  kind: string
  model?: string | null
  files?: string[]
}

export interface ConversationItem {
  id: string
  type: ConversationItemType
  timestamp: string
  plan?: PlanVersion
  message?: { role: string; content: string }
  questions?: { request_id: string; questions: { header?: string; question: string; options?: { label: string; description?: string }[] }[] }
  // The user sent a chat follow-up instead of answering this question —
  // the card is retired as "you replied instead", not "answered".
  questionInterrupted?: boolean
  result?: string
  // A result card shown before the turn's own result arrives (the agent
  // recorded its result); that result takes its place.
  provisionalResult?: boolean
  toolCall?: { tool: string; input?: Record<string, unknown> }
  thinking?: { content: string; isStreaming: boolean }
  notice?: TaskNotice
  imageRequest?: {
    requestId: string
    prompt: string
    model: string
    models: ImageModelOption[]
    referenceImages: string[]
    aspectRatio?: string
    provider?: string
    outputName?: string
    kind?: string
    resolved?: boolean
    expired?: boolean
    // The user sent a chat message instead of confirming — the card is
    // retired (non-actionable) and the image was NOT generated.
    interrupted?: boolean
    // Confirmed and the image is actively generating (kie.ai poll,
    // ~1-2 min). Drives the "generating…" state in ImageRequestCard.
    generating?: boolean
  }
  generatedImage?: {
    requestId: string
    path: string
    url: string
    prompt?: string
    model?: string
    kind?: string
  }
}

export type AppView = 'tasks' | 'workspace' | 'settings'

export type SchedulePhaseMode = 'fanout' | 'single' | 'two_phase'

export type SchedulePlanStatus =
  | 'none' | 'planning' | 'pending_approval' | 'ready' | 'stale' | 'failed'

export interface Schedule {
  id: string
  store_id: string | null
  title: string
  description: string | null
  platform: string | null
  country: string | null
  plan: string | null
  schedule_type: 'minutes' | 'hours' | 'days' | 'weekly' | 'monthly'
  schedule_time: string
  schedule_day: number | null
  interval_value: number
  timezone: string
  is_active: boolean
  phase_mode: SchedulePhaseMode
  // true = "review the plan before it runs": the AI writes a plan and
  // nothing runs until a person approves it. false (default) = auto.
  plan_mode: boolean
  // Parent finalize/reduce step registered by the plan agent for an
  // all-stores fanout schedule (null = none). See finalize_reaper.
  finalize_description: string | null
  // Fanout children run one store at a time (Schedule.fanout_serial).
  fanout_serial?: boolean
  ai_profile_id: string | null
  created_by: string
  created_at: string
  updated_at: string
  next_run: string | null
  child_task_count: number
  last_run_status: string | null
  is_system?: boolean
  plan_status: SchedulePlanStatus
  plan_version: number
  plan_error: string | null
  current_planning_task_id: string | null
  pending_questions_count: number
  // A plan the AI wrote that waits for approval (plan_status
  // 'pending_approval'); `plan` stays the last APPROVED plan.
  proposed_plan?: string | null
  // The user's last "request changes" text, handed to the next plan.
  plan_feedback?: string | null
  // Why the plan failed, as a code (see SchedulePlanPanel).
  plan_error_code?: string | null
}

/** One schedule whose plan waits for approval (GET /api/schedules/attention). */
export interface PlanApprovalItem {
  schedule_id: string
  title: string
  store_id: string | null
  plan_version: number
  proposed_at: string
}

/** A review schedule whose AI stopped to ask the user something while
 * writing the plan (GET /api/schedules/attention). */
export interface PlannerQuestionItem {
  schedule_id: string
  title: string
  store_id: string | null
  task_id: string
}

/** A task that moves on only when a person acts (GET /api/tasks/attention):
 * a question to answer, any other wait only a reply ends, or a plan-mode
 * task's plan to review. */
export interface WaitingTaskItem {
  task_id: string
  title: string
  store_id: string | null
  kind: 'question' | 'reply' | 'plan'
  since: string | null
  deadline: string | null
}

// ─── API tokens (external-agent access) ───────────────
// A personal access token: an external agent (Claude Code, Codex,
// WorkBuddy, …) presents it as `Authorization: Bearer vst_…` and acts
// as the user who minted it. The plaintext token is returned exactly
// once, at creation — the list only ever shows the display prefix.
export interface ApiToken {
  id: string
  name: string
  prefix: string
  created_at: string
  /** null until the token has been used at least once. */
  last_used_at: string | null
  /** null = never expires. */
  expires_at: string | null
}

export interface CreatedApiToken extends ApiToken {
  /** Plaintext token — shown once, never stored server-side. */
  token: string
}

export interface EmailAccount {
  id: string
  email: string
  imap_host: string
  imap_port: number
  use_ssl: boolean
  smtp_host: string | null
  smtp_port: number | null
  smtp_use_tls: boolean
  /** Agents may send from this mailbox. Off by default. */
  allow_send: boolean
  created_at: string
  updated_at: string
}

export interface StoreEmailLink {
  id: string
  store_id: string
  email_account_id: string
  email: string
  watermark_date: string | null
  last_polled_at: string | null
}

// ─── 3:4 Main Image Workbench (M14 Domain Layer Contract) ───
export type WorkbenchItemStatus =
  | 'unscanned'
  | 'missing_3_4'
  | 'generating'
  | 'ai_reviewing'
  | 'ai_rejected'
  | 'pending_human_review'
  | 'human_rejected'
  | 'pending_writeback'
  | 'writing'
  | 'pending_publish'
  | 'readback_checking'
  | 'readback_failed'
  | 'done'
  | 'skipped'

export type Main34ItemStatus = WorkbenchItemStatus

export type AIReviewVerdict = 'pass' | 'reject' | 'needs_human'

export interface VisionCheckItem {
  key: string
  passed?: boolean | null
  reason?: string | null
}

export interface DeterministicCheckResult {
  ok: boolean
  reasons: string[]
  width?: number | null
  height?: number | null
  image_format?: string | null
  size_bytes?: number | null
  aspect?: string | null
  is_blank?: boolean | null
}

export interface VisionReviewOutcome {
  verdict: AIReviewVerdict
  reasons: string[]
  checks: VisionCheckItem[]
  compliance_issues?: string[]
  model?: string | null
  raw_output?: string | null
}

export interface AIReviewResult {
  verdict: AIReviewVerdict
  deterministic?: DeterministicCheckResult
  vision?: VisionReviewOutcome | null
  reasons?: string[]
}

export type SlotStateKind =
  | 'filled_on_qianniu'
  | 'candidate'
  | 'empty'
  | 'no_source'

export type GenerationMethod = 'ai' | 'upload'
export type AiGenerationMode = 'full_image'
export type TargetAspect = '3:4' | '1:1'

export interface CandidateOut {
  candidate_id: string
  item_id: string
  slot_index?: number | null
  source_index?: number | null
  task_id: string | null
  image_path: string
  prompt_version: string
  model: string
  generation_method?: GenerationMethod | string | null
  generation_note?: string | null
  risk?: string | null
  retry_count?: number
  target_aspect?: TargetAspect
  width?: number | null
  height?: number | null
  size_bytes?: number | null
  reference_images: unknown[]
  ai_review: AIReviewResult | Record<string, unknown> | null
  human_review: {
    decision?: string
    note?: string
    reviewer_id?: string
    reviewed_at?: string
    checklist?: Record<string, boolean>
    override_ai_reject?: boolean
  } | null
  download_url: string
  created_at: string
  // Aliases for compatibility
  id?: string
  image_url?: string
}

export type Main34Candidate = CandidateOut

export interface SlotStateOut {
  slot_index: number
  qianniu_image_url: string | null
  candidate: CandidateOut | null
  square_candidate?: CandidateOut | null
  state: SlotStateKind
  source_image_url?: string | null
  retry_count?: number
  verified?: boolean | null
}

export interface ManualFallbackSlot {
  slot_index: number
  candidate_id?: string
  target_aspect?: TargetAspect
  filename: string
  source_index: number
  download_url: string
  source_image_url?: string | null
}

export interface ManualFallbackInfo {
  slot_count?: number
  slots?: ManualFallbackSlot[]
  archive_url?: string | null
  manual_upload_url?: string | null
}

export interface PerSlotReadbackResult {
  slot_index: number
  matched: boolean
  target_aspect?: TargetAspect
  reason?: string | null
  expected_url?: string | null
  expected_image_id?: string | null
  observed_url?: string | null
  observed_image_id?: string | null
  detail?: string | null
}

export interface WritebackOut {
  writeback_id: string
  candidate_id: string
  before_snapshot: Record<string, unknown>
  after_snapshot: Record<string, unknown>
  status: string
  gate_resolution?: string | null
  gate_code?: string | null
  download_url?: string
  archive_url?: string | null
  manual_upload_url?: string
  manual_slots?: ManualFallbackSlot[]
  manual_fallback?: ManualFallbackInfo | null
  per_slot?: PerSlotReadbackResult[]
  expected_url?: string | null
  expected_image_id?: string | null
  auto_reupload_allowed: boolean
  error: string | null
  created_at: string
  updated_at: string
  // Aliases for compatibility
  id?: string
  evidence?: string | null
}

export type Main34Writeback = WritebackOut

export interface GateOut {
  code: string
  resolution: string
  detail: string
  download_path?: string | null
  download_url?: string | null
  archive_url?: string | null
  manual_upload_url?: string | null
  manual_slots?: ManualFallbackSlot[]
  manual_fallback?: ManualFallbackInfo | null
}

export type ShelfStatus = 'on_sale' | 'in_stock' | 'delisted'

export interface WorkbenchItemOut {
  id: string
  store_id: string
  item_id: string
  title: string
  source_images: unknown[]
  current_3_4_images: unknown[]
  shelf_status?: ShelfStatus | string | null
  video_status?: 'unknown' | 'missing' | 'present'
  status: WorkbenchItemStatus
  auto_retry_count: number
  max_auto_retries: number
  last_error: string | null
  last_scanned_at: string | null
  created_at: string
  updated_at: string
  latest_candidate: CandidateOut | null
  latest_writeback: WritebackOut | null
  candidates?: CandidateOut[]
  slot_states?: SlotStateOut[]
  slot_occupancy_known?: boolean
  // Compatibility getters/aliases
  current_candidate?: CandidateOut | null
  reject_reason?: string | null
  error?: string | null
  task_id?: string | null
}

export type Main34Item = WorkbenchItemOut

export type BatchJobItemStatus =
  | 'queued'
  | 'generating'
  | 'reviewing'
  | 'succeeded'
  | 'failed'
  | 'skipped'

export type BatchJobStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'cancelled'
  | 'interrupted'

export interface BatchJobItem {
  id: string
  item_id: string
  status: BatchJobItemStatus
  detail: string | null
  item_status: string | null
  review_verdict: string | null
  auto_retry_count: number
  target_slots?: number
  produced_slots?: number
  reviewed_slots?: number
}

export interface BatchJobOut {
  job_id: string
  status: BatchJobStatus
  total: number
  completed: number
  succeeded: number
  failed: number
  skipped: number
  running?: number
  queued?: number
  slots_total?: number
  slots_completed?: number
  items: BatchJobItem[]
}

export interface WorkbenchListResponse {
  store_id: string
  supported: boolean
  platforms: string[]
  batch_jobs_supported?: boolean
  scan_jobs_supported?: boolean
  last_scanned_at: string | null
  counts: Record<string, number>
  shelf_counts?: Record<string, number>
  items: WorkbenchItemOut[]
  // Pagination aliases
  total?: number
  limit?: number
  offset?: number
}

export type ScanJobStatus =
  | 'queued'
  | 'running'
  | 'completed'
  | 'human_required'
  | 'login_required'
  | 'failed'
  | 'interrupted'
  | 'cancelled'

export type ScanJobPhase =
  | 'preparing'
  | 'scanning_pages'
  | 'scanning_shelf'
  | 'reconciling'
  | 'done'

export interface ScanJobOut {
  job_id: string
  store_id: string
  status: ScanJobStatus
  phase: ScanJobPhase
  mode: 'auto' | 'mtop' | 'cdp' | string
  start_page: number
  last_completed_page: number | null
  next_page: number | null
  pages_scanned: number
  total_pages: number | null
  total_items: number | null
  page_size: number
  persisted_count: number
  gate_resolution?: string | null
  error_code?: string | null
  detail?: string | null
  resumable: boolean
  created_at: string
  updated_at: string
  completed_at?: string | null
}

export type Main34ItemsResponse = WorkbenchListResponse
export type Main34Counts = Record<string, number>

export interface ScanItemInput {
  item_id: string
  title?: string
  source_images?: unknown[]
  current_3_4_images?: unknown[]
  shelf_status?: ShelfStatus
}

export interface ScanRequest {
  items?: ScanItemInput[]
  mode?: 'auto' | 'mtop' | 'cdp'
  start_page?: number
  resume?: boolean
}

export interface ScanResponse {
  ok: boolean
  store_id: string
  scanned_count: number
  gate_resolution: string
  detail?: string | null
  last_scanned_at?: string | null
  last_completed_page?: number | null
  next_page?: number | null
  total_items?: number | null
  persisted_count?: number
  counts: Record<string, number>
  shelf_counts?: Record<string, number>
  items: WorkbenchItemOut[]
}

export type Main34ScanResponse = ScanResponse

export interface AttachCandidateRequest {
  image_path: string
  task_id?: string
  prompt_version?: string
  model?: string
  reference_images?: string[]
  automatic?: boolean
}

export interface AIReviewRequest {
  candidate_id?: string
  auto_retry?: boolean
  slot_indices?: number[]
  review_model?: string
}

export interface SlotAIReviewItem {
  slot_index: number | null
  candidate_id?: string
  verdict: AIReviewVerdict
  reasons: string[]
  checks: VisionCheckItem[]
  deterministic?: DeterministicCheckResult | null
  vision?: VisionReviewOutcome | null
}

export interface AIReviewResponse {
  item: WorkbenchItemOut
  candidate: CandidateOut
  review: AIReviewResult
  reviews?: SlotAIReviewItem[]
  auto_retry_eligible: boolean
  auto_retried: boolean
  parked: boolean
}

export interface GenerateRequestBody {
  slot_indices?: number[]
  borrow_source_slot?: number
  reference_slots?: number[]
  target_aspect?: TargetAspect
  generation_method?: 'ai'
  generation_methods?: Record<string, 'ai'>
  ai_mode?: AiGenerationMode
  ai_modes?: Record<string, AiGenerationMode>
  prompt_style?: 'auto'
  ai_model?: string
  feedback?: string
}

export interface RetryRequest {
  automatic?: boolean
  slot_indices?: number[]
  candidate_ids?: string[]
  generation_method?: 'ai'
  generation_methods?: Record<string, 'ai'>
  ai_mode?: AiGenerationMode
  ai_modes?: Record<string, AiGenerationMode>
  /** 1-based source slot to use as the reference when the target has none. */
  borrow_source_slot?: number
  reference_slots?: number[]
  target_aspect?: TargetAspect
  prompt_style?: 'auto'
  ai_model?: string
  feedback?: string
}

export interface HumanReviewRequest {
  decision: 'approve' | 'reject'
  note?: string
  candidate_id?: string
  candidate_ids?: string[]
  checklist?: Record<string, boolean>
}

export interface WritebackRequestBody {
  candidate_id?: string
  candidate_ids?: string[]
  automatic?: boolean
}

export interface ReadbackRequestBody {
  candidate_id?: string
  candidate_ids?: string[]
}

export interface WritebackPlanSlot {
  slot_index: number
  candidate_id?: string
  image_path?: string
  filename: string
  download_url: string
  source_index: number
  source_image_url?: string | null
  target_aspect?: TargetAspect
}

export interface WritebackPlanResponse {
  store_id?: string
  item_id?: string
  status?: WorkbenchItemStatus
  ready?: boolean
  missing_slots?: number[]
  slots: WritebackPlanSlot[]
  archive_url?: string | null
}

export interface WritebackActionResponse {
  gate_resolution: string
  readback_status: string
  auto_reupload_allowed: boolean
  gate?: GateOut | null
  download_path?: string | null
  download_url?: string | null
  archive_url?: string | null
  manual_upload_url: string
  manual_slots?: ManualFallbackSlot[]
  manual_fallback?: ManualFallbackInfo | null
  per_slot?: PerSlotReadbackResult[]
  writeback?: WritebackOut | null
  item: WorkbenchItemOut
}

export interface DirectWritebackSkippedSlot {
  slot_index: number
  target_aspect: TargetAspect
  candidate_id: string | null
  reasons: string[]
}

export interface DirectWritebackActionResponse extends WritebackActionResponse {
  skipped_slots: DirectWritebackSkippedSlot[]
}

export type Main34WritebackResponse = WritebackActionResponse
export type Main34ReadbackResponse = WritebackActionResponse
export type Main34CandidateResponse = WorkbenchItemOut
export type Main34HumanReviewResponse = WorkbenchItemOut

// ─── Collect & Publish Workbench Types ───────────────
export type CollectPlatform = 'taobao' | 'tmall' | '1688' | 'douyin'

export interface PublishedStoreSummary {
  record_id: string
  store_id: string
  store_name: string
  status: string
  target_platform: string
  target_item_id?: string | null
  gate_code?: string | null
  error?: string | null
  published_at?: string | null
  updated_at?: string | null
}

export interface CollectedDetailPayload {
  item_id: string
  platform?: CollectPlatform | string
  title?: string | null
  sub_title?: string | null
  price?: string | null
  origin_price?: string | null
  price_money?: string | null
  sub_price_text?: string | null
  stock?: number | null
  stock_text?: string | null
  sold?: number | null
  sold_vague?: string | null
  sales_desc?: string | null
  category_id?: string | null
  root_category_id?: string | null
  category_name?: string | null
  brand_value_id?: string | null
  shop_id?: string | null
  seller_id?: string | null
  seller_nick?: string | null
  shop_name?: string | null
  seller_type?: string | null
  credit_level?: string | null
  pc_shop_url?: string | null
  shop_icon?: string | null
  evaluates?: Array<Record<string, unknown>>
  seller_editable?: boolean | null
  video_url?: string | null
  videos?: Array<Record<string, unknown>>
  images?: string[]
  images_3_4?: string[]
  skus?: Array<Record<string, unknown>>
  sku_props?: Array<{
    pid?: string | null
    name?: string | null
    hasImage?: string | null
    values?: Array<{ vid?: string | null; name?: string | null; image?: string | null }>
  }>
  props?: Array<{ name?: string | null; values?: string[] }>
  sale_props?: Array<{ name?: string | null; values?: string[] }>
  group_props?: Array<{ name?: string | null; values?: string[] }>
  prop_path?: string | null
  service?: Record<string, unknown>
  delivery?: Record<string, unknown>
  send_city?: string | null
  destination_ids?: string[]
  pc_desc_url?: string | null
  qr_code?: string | null
  use_wireless_desc?: string | null
  spu_id?: string | null
  desc?: {
    images?: string[]
    pc_url?: string | null
    html?: string | null
    wireless_pages?: unknown[]
    source?: string | null
  }
  source?: string | null
  [key: string]: unknown
}

export interface CollectedItemSummary {
  id: string
  platform: CollectPlatform | string
  item_id: string
  source_url: string
  canonical_url: string
  collect_store_id?: string | null
  collect_store_name?: string | null
  title: string
  price?: string | null
  origin_price?: string | null
  category_id?: string | null
  shop_name?: string | null
  seller_nick?: string | null
  images: string[]
  images_3_4: string[]
  sku_count: number
  raw_source?: string | null
  collect_count: number
  collected_at: string
  updated_at: string
  published_stores: PublishedStoreSummary[]
}

export interface PublishRecordOut {
  id: string
  collected_item_id: string
  store_id: string
  store_name: string
  source_platform: string
  source_item_id: string
  source_url: string
  canonical_url: string
  target_platform: string
  endpoint_mode: string
  target_item_id?: string | null
  status: string
  payload: Record<string, unknown>
  filter_result?: {
    passed?: boolean
    reasons?: string[]
    dropped_sku_paths?: string[]
  } | null
  fix_log?: unknown
  gate_code?: string | null
  error?: string | null
  published_at?: string | null
  created_at: string
  updated_at: string
}

export interface CollectedItemDetail extends CollectedItemSummary {
  detail: CollectedDetailPayload
  publish_records?: PublishRecordOut[]
}

export interface CollectItemResponse {
  record_id: string
  platform: string
  item_id: string
  source_url: string
  canonical_url: string
  store_id?: string | null
  store_name?: string | null
  collected_at: string
  detail: CollectedDetailPayload
  published_stores: PublishedStoreSummary[]
}

export interface CollectRecordsListResponse {
  total: number
  limit: number
  offset: number
  items: CollectedItemSummary[]
}

export interface PublishPreviewResponse {
  collected_item_id: string
  store_id: string
  store_name: string
  target_platform: string
  endpoint_mode: string
  passed_filters: boolean
  filter_reasons: string[]
  dropped_sku_paths: string[]
  applied_fixes: Array<Record<string, unknown>>
  fix_warnings: string[]
  goods_state: Record<string, unknown>
  payload: Record<string, unknown>
  validation?: {
    ok?: boolean
    errors?: Array<{ code: string; path: string }>
    warnings?: Array<{ code: string; path: string }>
  } | null
}

export interface PublishExecuteResponse {
  collected_item_id: string
  results: PublishRecordOut[]
  published_stores: PublishedStoreSummary[]
}

export interface MissingCategoryProp {
  name: string
  label: string
  field: string
  reason: 'choose_required' | 'required_empty' | 'override_not_in_options' | 'override_unknown_field' | string
  options: Array<{ text: string; value: string | number }>
  multiple: boolean
}

export interface WarehousePrepareRequest {
  collected_item_id: string
  store_id: string
}

export interface WarehousePrepareResponse {
  store_id: string
  source_item_id: string
  title: string
  category_id: string
  sku_count: number
  image_count: number
  freight_template: string
  freight_options: string[]
  ship_from: string
  weight_kg: string
  dispatch_time: string
  record_id: string
}

export interface WarehouseExecuteRequest {
  collected_item_id: string
  store_id: string
  freight_template: string
}

export interface WarehouseExecuteResponse {
  status: string
  record_id: string
  updated_at?: string
  target_item_id?: string | null
  message: string
}
