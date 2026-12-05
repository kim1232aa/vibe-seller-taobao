export interface AIProfileOption {
  id: string
  name: string
  host: string
  api_format: string
  usable: boolean
  reason: string
}

export interface SentimentSourceMeta {
  id: string
  label: string
  tier: 'merchant_owned' | 'public_allowed' | 'restricted_unverified'
  authorized: boolean
  supports_import: boolean
  supports_auto_fetch: boolean
  reason: string
}

export interface GrowthCapabilities {
  title_cdp_adapter_verified: boolean
  guanghe_publish_adapter_verified: boolean
  comment_reply_adapter_verified: boolean
  pillow_available: boolean
  ai_profiles: AIProfileOption[]
  sentiment_search_provider: string | null
  sentiment_sources: SentimentSourceMeta[]
  notices: string[]
}

export interface TitleOptionCheck {
  key: string
  title: string
  is_baseline: boolean
  ok: boolean
  byte_len: number
  max_bytes: number
  remaining_bytes: number
  mobile_preview: string
  core_in_mobile: boolean | null
  errors: string[]
  warnings: string[]
}

export interface TitlePreparedEntry {
  item: {
    item_id: string
    current_title: string
    guide_title: string
    total_sales: number | null
    sales_30d: number | null
    attributes: string
    core_keyword: string
  }
  current_bytes: number
  sales_label: string
  options: TitleOptionCheck[]
  notes: string[]
}

export interface TitlePrepareResponse {
  queue: TitlePreparedEntry[]
  skipped: { item_id: string; title: string; reason: string }[]
  sales_leaders: { total_sales_top: string | null; sales_30d_top: string | null }
  total_input: number
  queued_count: number
  skipped_count: number
}

export interface TitleDecision {
  item_id: string
  old_title: string
  old_bytes: number
  sales_label: string
  guide_title?: string
  round1: Record<string, unknown> | null
  recheck_triggered: boolean
  recheck_top2: string[]
  round2: Record<string, unknown> | null
  chosen_key: string
  chosen_title: string
  chosen_bytes: number
  chosen_warnings?: string[]
  execute_vote: string
  final_title_confidence: number
  final_execute_confidence: number
  gate: 'approve_candidate' | 'hold'
  gate_reason: string
  model_used: string
  options: TitleOptionCheck[]
  notes: string[]
}

export interface TitlePlan {
  id: string
  store_id: string
  state: string
  confirmation: string
  approved_count: number
  hold_count: number
  skipped: { item_id: string; title: string; reason: string }[]
  sales_leaders: { total_sales_top: string | null; sales_30d_top: string | null }
  decisions: TitleDecision[]
  execution_rows: {
    item_id: string
    status: string
    message: string
    observed_before?: string | null
    observed_after?: string | null
    observed_title?: string | null
  }[]
  cdp_adapter_verified: boolean
  warnings: string[]
  expires_at: string
}

export interface TitleExportPayload {
  plan_id: string
  approved_count: number
  candidates_json: { item_id: string; title: string; guide_title: string | null }[]
  ledger_md: string
  ledger_csv: string
  excel_edits: { item_id: string; fields: Record<string, string> }[]
  cdp_adapter_verified: boolean
}

export type TopicType = 'selection' | 'science' | 'pitfall' | 'daily'

export interface CardPoint {
  label: string
  detail: string
  tone: 'good' | 'caution' | 'avoid' | 'neutral'
}

export interface GuangheDraft {
  id: string
  store_id: string
  topic_type: TopicType
  topic_label: string
  title: string
  body: string
  item_ids: string[]
  topics: string[]
  creator_declaration: string
  card_points: CardPoint[]
  rejection_reason: 'none' | 'marketing' | 'aesthetics' | 'account_abnormal'
  reedit_count: number
  lint: {
    passed: boolean
    body_chars: number
    max_body_chars: number
    errors: string[]
    warnings: string[]
    blocked_by_account: boolean
  }
  has_card: boolean
  card?: { width: number; height: number; font: string; disclaimer: string } | null
  state: string
  confirmation: string
  readback?: { url: string; found: boolean; status_text: string; account_abnormal: boolean; excerpt: string } | null
  publish_adapter_verified: boolean
  updated_at: string
}

export interface GuangheCalendarTemplate {
  week: string
  day: string
  topic_type: TopicType
  title: string
  outline: string
}

export interface GuangheDraftsResponse {
  drafts: GuangheDraft[]
  balance: {
    total: number
    breakdown: { topic_type: TopicType; label: string; count: number; actual_ratio: number; target_ratio: number }[]
  }
  publish_adapter_verified: boolean
}

export interface StoreCommentItem {
  comment_id: string
  store_id: string
  post_id: string
  post_title: string
  surface: 'guanghe_comment' | 'ask_everybody' | 'trade_review'
  author_name: string
  content: string
  is_author_self: boolean
  triage: string
  confidence: number
  reply_allowed: boolean
  manual_only: boolean
  triage_reason: string
  template_key: string
  draft_reply: string
  state: string
  confirmation: string
  readback?: { url: string; comment_id: string; found: boolean; excerpt: string } | null
}

export interface CommentsListResponse {
  items: StoreCommentItem[]
  pending_count: number
  reply_adapter_verified: boolean
  templates: Record<string, { label: string; text: string }>
}

export interface SentimentItem {
  id: string
  source_type: string
  source_label: string
  access_tier: string
  title: string
  content: string
  url: string
  item_id: string
  sentiment: 'negative' | 'neutral' | 'positive'
  sentiment_score: number
  category: string
  matched_signals?: string[]
}

export interface SentimentStats {
  total: number
  negative: number
  positive: number
  neutral: number
  negative_ratio: number
  risk_level: string
}

export interface SentimentSearchResponse {
  keyword: string
  scope: string
  results: SentimentItem[]
  local_count: number
  external_count: number
  search_provider_configured: boolean
  search_provider: string | null
  notices: string[]
  restricted_sources: { id: string; label: string; reason: string }[]
  stats: SentimentStats
  source_stats: Record<string, number>
  category_stats: Record<string, { total: number; negative: number; positive: number; neutral: number }>
  key_findings: { title: string; source: string; category: string; severity: number }[]
  growth_suggestions: string[]
}
