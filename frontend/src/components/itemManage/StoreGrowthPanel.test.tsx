import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { api } from '../../api'
import { ItemManagePanel } from './ItemManagePanel'

function renderWithZh() {
  const instance = createInstance()
  void instance.use(initReactI18next).init({
    lng: 'zh',
    fallbackLng: 'zh',
    resources: { zh: { translation: {} } },
    interpolation: { escapeValue: false },
  })
  return render(
    <I18nextProvider i18n={instance}>
      <ItemManagePanel storeId="acme" />
    </I18nextProvider>,
  )
}

function setupMocks() {
  const posts: { url: string; body: unknown }[] = []
  vi.spyOn(api, 'get').mockImplementation(async url => {
    if (url.endsWith('/item-manage/capabilities')) return { excel_available: true, steps: [], warnings: [] }
    if (url.endsWith('/growth/capabilities')) {
      return {
        title_cdp_adapter_verified: false,
        guanghe_publish_adapter_verified: false,
        comment_reply_adapter_verified: false,
        pillow_available: true,
        ai_profiles: [{ id: 'p1', name: 'Jev Judge', host: 'example.com', api_format: 'openai', usable: true, reason: '' }],
        sentiment_search_provider: null,
        sentiment_sources: [
          { id: 'qianniu_reviews', label: '千牛商品评价导出（商户自有）', tier: 'merchant_owned', authorized: true, supports_import: true, supports_auto_fetch: false, reason: '允许导入' },
          { id: 'xiaohongshu', label: '小红书', tier: 'restricted_unverified', authorized: false, supports_import: false, supports_auto_fetch: false, reason: '存在登录墙与反爬校验' },
        ],
        notices: [],
      }
    }
    if (url.endsWith('/growth/guanghe/templates')) {
      return { calendar: [{ week: 'W1', day: '周一', topic_type: 'selection', title: '常规款选型对照', outline: '列举关键口径与材质差异' }] }
    }
    if (url.endsWith('/growth/guanghe/drafts')) {
      return {
        drafts: [],
        balance: { total: 0, breakdown: [{ topic_type: 'selection', label: '选型指南', count: 0, actual_ratio: 0, target_ratio: 0.4 }] },
        publish_adapter_verified: false,
      }
    }
    if (url.endsWith('/growth/comments')) {
      return {
        items: [{
          comment_id: 'c-101',
          store_id: 'acme',
          post_id: 'p-1',
          post_title: '玻璃反应釜选型',
          surface: 'guanghe_comment',
          author_name: '买家A',
          content: '请问 DN50 卡箍通用吗？',
          is_author_self: false,
          triage: 'inquiry',
          confidence: 0.85,
          reply_allowed: true,
          manual_only: false,
          triage_reason: '参数/适配型号咨询',
          template_key: 'params',
          draft_reply: '这款规格在商品详情页「参数表」里有完整标注。',
          state: 'drafted',
          confirmation: '确认单条回复 c-101',
        }],
        pending_count: 1,
        reply_adapter_verified: false,
        templates: { params: { label: '确认参数类', text: '这款规格在商品详情页「参数表」里有完整标注。' } },
      }
    }
    if (url.endsWith('/growth/sentiment/items')) {
      return {
        items: [],
        stats: { total: 0, negative: 0, positive: 0, neutral: 0, negative_ratio: 0, risk_level: 'unknown' },
        sources: [
          { id: 'qianniu_reviews', label: '千牛商品评价导出（商户自有）', tier: 'merchant_owned', authorized: true, supports_import: true, supports_auto_fetch: false, reason: '允许导入' },
          { id: 'xiaohongshu', label: '小红书', tier: 'restricted_unverified', authorized: false, supports_import: false, supports_auto_fetch: false, reason: '存在登录墙与反爬校验' },
        ],
        growth_suggestions: [],
        search_provider_configured: false,
      }
    }
    throw new Error(`unexpected GET ${url}`)
  })

  vi.spyOn(api, 'post').mockImplementation(async (url, body) => {
    posts.push({ url, body })
    if (url.endsWith('/growth/titles/judge')) {
      return {
        id: 'tplan-1',
        store_id: 'acme',
        state: 'preview',
        confirmation: '确认标题计划 1 件',
        approved_count: 1,
        hold_count: 0,
        skipped: [],
        sales_leaders: { total_sales_top: '100000000001', sales_30d_top: '100000000001' },
        decisions: [{
          item_id: '100000000001',
          old_title: '冷凝器卡箍',
          old_bytes: 10,
          sales_label: '累计200/30日20',
          round1: {},
          recheck_triggered: true,
          recheck_top2: ['B', 'A'],
          round2: {},
          chosen_key: 'B',
          chosen_title: '冷凝器卡箍不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件',
          chosen_bytes: 56,
          execute_vote: '执行',
          final_title_confidence: 0.88,
          final_execute_confidence: 0.85,
          gate: 'approve_candidate',
          gate_reason: '两轮结构化评审通过且字节校验合格',
          model_used: 'p1:model',
          options: [],
          notes: [],
        }],
        execution_rows: [],
        cdp_adapter_verified: false,
        warnings: [],
        expires_at: '2026-12-03T12:00:00Z',
      }
    }
    if (url.endsWith('/growth/guanghe/drafts')) {
      return {
        id: 'gd-1',
        store_id: 'acme',
        topic_type: 'selection',
        topic_label: '选型指南',
        title: '常规款选型对照',
        body: '纯知识对照正文'.repeat(15),
        item_ids: ['100000000001'],
        topics: [],
        creator_declaration: '个人观点，仅供参考',
        card_points: [],
        rejection_reason: 'none',
        reedit_count: 0,
        lint: { passed: true, body_chars: 90, max_body_chars: 1000, errors: [], warnings: [], blocked_by_account: false },
        has_card: true,
        state: 'reviewed',
        confirmation: '确认光合草稿 gd',
        publish_adapter_verified: false,
        updated_at: '2026-12-03T10:00:00Z',
      }
    }
    if (url.endsWith('/growth/comments/c-101/authorize-reply')) {
      return { comment_id: 'c-101', state: 'authorized' }
    }
    if (url.endsWith('/growth/sentiment/search')) {
      return {
        keyword: '口径',
        scope: 'domestic',
        results: [{ id: 's-1', source_type: 'qianniu_reviews', source_label: '千牛商品评价导出（商户自有）', access_tier: 'merchant_owned', title: '', content: '口径需要确认', url: '', item_id: '100000000001', sentiment: 'negative', sentiment_score: -0.25, category: '参数/描述相符' }],
        local_count: 1,
        external_count: 0,
        search_provider_configured: false,
        search_provider: null,
        notices: ['未配置外部公开检索源'],
        restricted_sources: [{ id: 'xiaohongshu', label: '小红书', reason: '存在登录墙与反爬校验' }],
        stats: { total: 1, negative: 1, positive: 0, neutral: 0, negative_ratio: 100, risk_level: 'high' },
        source_stats: {},
        category_stats: {},
        key_findings: [],
        growth_suggestions: ['建议补充详情页 FAQ'],
      }
    }
    throw new Error(`unexpected POST ${url}`)
  })

  return posts
}

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})

describe('StoreGrowth entry tabs inside ItemManagePanel', () => {
  it('runs Jev 2-round title review, Guanghe review, single-comment auth, and sentiment search', async () => {
    const posts = setupMocks()
    renderWithZh()

    // 1. Jev 2-round title review
    fireEvent.click(screen.getByRole('button', { name: '标题两轮评审' }))
    fireEvent.change(screen.getByLabelText('商品 ID'), { target: { value: '100000000001' } })
    fireEvent.change(screen.getByLabelText('现标题（对照组 A）'), { target: { value: '冷凝器卡箍' } })
    fireEvent.change(screen.getByLabelText('候选标题 B'), { target: { value: '冷凝器卡箍不锈钢管夹玻璃反应釜旋蒸仪实验室快装紧固配件' } })
    fireEvent.click(screen.getByRole('button', { name: '运行两轮 Jev 评审' }))
    await screen.findByText(/已触发第 2 轮低置信定向复判/)
    expect(screen.getByText(/确认标题计划 1 件/)).toBeInTheDocument()

    // 2. Guanghe draft + PIL card + 3-element checklist
    fireEvent.click(screen.getByRole('button', { name: '光合内容草稿' }))
    fireEvent.change(await screen.findByLabelText('光合标题'), { target: { value: '常规款选型对照' } })
    fireEvent.change(screen.getByLabelText(/纯知识正文/), { target: { value: '纯知识对照正文'.repeat(15) } })
    fireEvent.click(screen.getByRole('button', { name: '保存并红线检测 / 生成图卡' }))
    await screen.findByText(/查看 1440×1440 知识图卡/)
    expect(screen.getByText(/下载光合发布包/)).toBeInTheDocument()

    // 3. Single-comment authorization (never batch)
    fireEvent.click(screen.getByRole('button', { name: '评论巡检回复' }))
    await screen.findByText(/请问 DN50 卡箍通用吗？/)
    fireEvent.change(screen.getByLabelText('确认单条回复 c-101'), { target: { value: '确认单条回复 c-101' } })
    fireEvent.click(screen.getByRole('button', { name: '人工授权此单条回复' }))
    expect(posts.some(p => p.url.endsWith('/growth/comments/c-101/authorize-reply'))).toBe(true)

    // 4. Sentiment search with restricted source disclosures
    fireEvent.click(screen.getByRole('button', { name: '舆情与反馈' }))
    fireEvent.change(await screen.findByLabelText(/检索关键词/), { target: { value: '口径' } })
    fireEvent.click(screen.getByRole('button', { name: '检索舆情与反馈' }))
    await screen.findByText(/建议补充详情页 FAQ/)
    expect(screen.getByText(/未配置外部公开检索源/)).toBeInTheDocument()
  })
})
