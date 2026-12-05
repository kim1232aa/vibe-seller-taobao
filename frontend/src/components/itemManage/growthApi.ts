import { api } from '../../api'
import type {
  CommentsListResponse,
  GrowthCapabilities,
  GuangheCalendarTemplate,
  GuangheDraft,
  GuangheDraftsResponse,
  SentimentItem,
  SentimentSearchResponse,
  SentimentSourceMeta,
  SentimentStats,
  StoreCommentItem,
  TitleExportPayload,
  TitlePlan,
  TitlePrepareResponse,
  TopicType,
} from './growthTypes'

const root = (storeId: string) => `/api/stores/${encodeURIComponent(storeId)}/item-manage/growth`

export const growthApi = {
  capabilities: (storeId: string): Promise<GrowthCapabilities> =>
    api.get(`${root(storeId)}/capabilities`),

  // Titles
  prepareTitles: (storeId: string, body: unknown): Promise<TitlePrepareResponse> =>
    api.post(`${root(storeId)}/titles/prepare`, body),
  judgeTitles: (storeId: string, body: unknown): Promise<TitlePlan> =>
    api.post(`${root(storeId)}/titles/judge`, body, { timeoutMs: 120000 }),
  confirmTitlePlan: (storeId: string, planId: string, confirmation: string): Promise<TitlePlan> =>
    api.post(`${root(storeId)}/titles/plans/${encodeURIComponent(planId)}/confirm`, { confirmed: true, confirmation }),
  exportTitlePlan: (storeId: string, planId: string): Promise<TitleExportPayload> =>
    api.get(`${root(storeId)}/titles/plans/${encodeURIComponent(planId)}/export`),
  executeTitlePlan: (storeId: string, planId: string): Promise<TitlePlan> =>
    api.post(`${root(storeId)}/titles/plans/${encodeURIComponent(planId)}/execute`, {}, { timeoutMs: 120000 }),
  readbackTitlePlan: (storeId: string, planId: string): Promise<TitlePlan> =>
    api.post(`${root(storeId)}/titles/plans/${encodeURIComponent(planId)}/readback`, {}, { timeoutMs: 120000 }),

  // Guanghe content
  guangheTemplates: (storeId: string): Promise<{ calendar: GuangheCalendarTemplate[] }> =>
    api.get(`${root(storeId)}/guanghe/templates`),
  listGuangheDrafts: (storeId: string): Promise<GuangheDraftsResponse> =>
    api.get(`${root(storeId)}/guanghe/drafts`),
  saveGuangheDraft: (storeId: string, body: {
    draft_id?: string
    topic_type: TopicType
    title: string
    body: string
    item_ids: string[]
    topics: string[]
    creator_declaration: string
    card_points: { label: string; detail: string; tone: string }[]
    rejection_reason: string
    reedit_count: number
    render_card: boolean
  }): Promise<GuangheDraft> =>
    api.post(`${root(storeId)}/guanghe/drafts`, body),
  approveGuangheDraft: (storeId: string, draftId: string, body: {
    confirmed: boolean
    confirmation: string
    checked_title: boolean
    checked_body: boolean
    checked_items_and_declaration: boolean
  }): Promise<GuangheDraft> =>
    api.post(`${root(storeId)}/guanghe/drafts/${encodeURIComponent(draftId)}/approve`, body),
  submitGuangheDraft: (storeId: string, draftId: string): Promise<GuangheDraft> =>
    api.post(`${root(storeId)}/guanghe/drafts/${encodeURIComponent(draftId)}/submit`, {}, { timeoutMs: 120000 }),
  readbackGuangheDraft: (storeId: string, draftId: string): Promise<GuangheDraft> =>
    api.post(`${root(storeId)}/guanghe/drafts/${encodeURIComponent(draftId)}/readback`, {}, { timeoutMs: 120000 }),
  guangheCardUrl: (storeId: string, draftId: string) =>
    `${root(storeId)}/guanghe/drafts/${encodeURIComponent(draftId)}/card`,
  guangheBundleUrl: (storeId: string, draftId: string) =>
    `${root(storeId)}/guanghe/drafts/${encodeURIComponent(draftId)}/bundle`,

  // Comments
  listComments: (storeId: string): Promise<CommentsListResponse> =>
    api.get(`${root(storeId)}/comments`),
  ingestComments: (storeId: string, body: unknown): Promise<{ items: StoreCommentItem[]; count: number }> =>
    api.post(`${root(storeId)}/comments/ingest`, body),
  scanComments: (storeId: string): Promise<{ items: StoreCommentItem[]; count: number; note?: string }> =>
    api.post(`${root(storeId)}/comments/scan`, {}, { timeoutMs: 120000 }),
  updateCommentDraft: (storeId: string, commentId: string, replyText: string): Promise<StoreCommentItem> =>
    api.post(`${root(storeId)}/comments/${encodeURIComponent(commentId)}/draft`, { reply_text: replyText }),
  authorizeCommentReply: (storeId: string, commentId: string, replyText: string, confirmation: string): Promise<StoreCommentItem> =>
    api.post(`${root(storeId)}/comments/${encodeURIComponent(commentId)}/authorize-reply`, {
      comment_id: commentId,
      reply_text: replyText,
      confirmed: true,
      confirmation,
    }),
  submitCommentReply: (storeId: string, commentId: string): Promise<StoreCommentItem> =>
    api.post(`${root(storeId)}/comments/${encodeURIComponent(commentId)}/submit`, {}, { timeoutMs: 120000 }),
  readbackCommentReply: (storeId: string, commentId: string): Promise<StoreCommentItem> =>
    api.post(`${root(storeId)}/comments/${encodeURIComponent(commentId)}/readback`, {}, { timeoutMs: 120000 }),

  // Sentiment & public feedback
  listSentiment: (storeId: string): Promise<{
    items: SentimentItem[]
    stats: SentimentStats
    sources: SentimentSourceMeta[]
    growth_suggestions: string[]
    search_provider_configured: boolean
  }> => api.get(`${root(storeId)}/sentiment/items`),
  importSentiment: (storeId: string, body: unknown): Promise<{ imported_count: number; duplicate_count: number }> =>
    api.post(`${root(storeId)}/sentiment/import`, body),
  searchSentiment: (storeId: string, body: unknown): Promise<SentimentSearchResponse> =>
    api.post(`${root(storeId)}/sentiment/search`, body),
}

export function downloadTextFile(filename: string, content: string, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function readFileAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    if (file.size > 4 * 1024 * 1024) {
      reject(new Error('文件不能超过 4 MiB'))
      return
    }
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result ?? '').split(',')[1] ?? '')
    reader.onerror = () => reject(new Error('读取文件失败'))
    reader.readAsDataURL(file)
  })
}
