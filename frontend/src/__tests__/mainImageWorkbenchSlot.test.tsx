import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { main34Api } from '../api'
import type {
  AIReviewResponse,
  CandidateOut,
  Main34Item,
  SlotStateOut,
  WorkbenchListResponse,
} from '../types'

function createI18n(lng: 'zh' | 'en' = 'zh') {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({
    resources: {
      zh: { translation: zhTranslation },
      en: { translation: enTranslation },
    },
    lng,
    fallbackLng: 'zh',
    interpolation: { escapeValue: false },
  })
  return inst
}

function wrap(ui: ReactElement, lng: 'zh' | 'en' = 'zh') {
  return <I18nextProvider i18n={createI18n(lng)}>{ui}</I18nextProvider>
}

function makeCandidate(
  id: string,
  slotIndex: number,
  overrides: Partial<CandidateOut> = {},
): CandidateOut {
  return {
    candidate_id: id,
    item_id: 'item-slot-901',
    task_id: null,
    image_path: `/tasks/t1/1_item-slot-901_${slotIndex}.jpg`,
    prompt_version: 'v1',
    model: '',
    reference_images: [`https://example.com/1x1_${slotIndex}.jpg`],
    ai_review: {
      verdict: 'pass',
      reasons: [],
      deterministic: {
        ok: true,
        reasons: [],
        width: 1440,
        height: 1920,
        size_bytes: 512000,
      },
      vision: {
        verdict: 'pass',
        reasons: [],
        checks: [
          { key: 'subject_intact', passed: true },
          { key: 'same_product', passed: true },
          { key: 'text_matches_original', passed: true },
          { key: 'no_extra_items', passed: true },
          { key: 'no_prohibited_overlay', passed: true },
        ],
      },
    },
    human_review: null,
    download_url: `/api/stores/tb-slot/main-3-4/candidates/${id}/download`,
    created_at: new Date().toISOString(),
    slot_index: slotIndex,
    source_index: slotIndex,
    ...overrides,
  }
}

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'row-slot-1',
    store_id: 'tb-slot',
    item_id: 'item-slot-901',
    title: 'acme 女童纯棉平角内裤五条装透气A类',
    source_images: [
      'https://example.com/1x1_1.jpg',
      'https://example.com/1x1_2.jpg',
      'https://example.com/1x1_3.jpg',
      'https://example.com/1x1_4.jpg',
    ],
    current_3_4_images: [],
    status: 'pending_human_review',
    auto_retry_count: 0,
    max_auto_retries: 2,
    last_error: null,
    last_scanned_at: now,
    created_at: now,
    updated_at: now,
    latest_candidate: null,
    latest_writeback: null,
    ...overrides,
  }
}

function listResponse(items: Main34Item[]): WorkbenchListResponse {
  return {
    store_id: 'tb-slot',
    supported: true,
    platforms: ['taobao'],
    last_scanned_at: new Date().toISOString(),
    counts: {
      missing_3_4: items.filter(i => i.status === 'missing_3_4').length,
      ai_rejected: items.filter(i => i.status === 'ai_rejected').length,
      pending_human_review: items.filter(i => i.status === 'pending_human_review').length,
      pending_writeback: items.filter(i => i.status === 'pending_writeback').length,
    },
    items,
  }
}

describe('Main 3:4 Workbench Per-Slot Qianniu Alignment (M36)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(main34Api, 'getWritebackPlan').mockRejectedValue(new Error('not mocked'))
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders Qianniu-aligned columns, top publish reminder, 3:4 tooltip, 5 horizontal 1:1/3:4 slots with all 4 slot_states, and status hover summary', async () => {
    const store = makeStore({ id: 'tb-slot', name: 'TB Slot Store', platforms: ['taobao'] })
    const c2 = makeCandidate('cand-2', 2)
    const c3 = makeCandidate('cand-3', 3, {
      ai_review: {
        verdict: 'needs_human',
        reasons: ['text check inconclusive'],
        vision: {
          verdict: 'needs_human',
          reasons: ['text check inconclusive'],
          checks: [
            { key: 'text_matches_original', passed: null, reason: 'unclear label' },
            { key: 'no_prohibited_overlay', passed: true },
          ],
        },
      },
    })

    const slots: SlotStateOut[] = [
      {
        slot_index: 1,
        qianniu_image_url: 'https://example.com/qn_34_1.jpg',
        candidate: null,
        state: 'filled_on_qianniu',
      },
      {
        slot_index: 2,
        qianniu_image_url: null,
        candidate: c2,
        state: 'candidate',
      },
      {
        slot_index: 3,
        qianniu_image_url: null,
        candidate: c3,
        state: 'candidate',
      },
      {
        slot_index: 4,
        qianniu_image_url: null,
        candidate: null,
        state: 'empty',
      },
      {
        slot_index: 5,
        qianniu_image_url: null,
        candidate: null,
        state: 'no_source',
      },
    ]

    const item = makeItem({
      candidates: [c2, c3],
      slot_states: slots,
      latest_candidate: c2,
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(listResponse([item]))

    render(wrap(<MainImageWorkbench store={store} />))

    await waitFor(() => {
      expect(screen.getByText('acme 女童纯棉平角内裤五条装透气A类')).toBeInTheDocument()
    })

    // Top publish reminder
    expect(screen.getByText(/请注意：更改主图后，您必须点击“发布”按钮才可生效/)).toBeInTheDocument()

    // Exact Qianniu column header order
    const headers = screen.getAllByRole('columnheader')
    expect(headers.map(h => h.textContent?.trim())).toEqual([
      '',
      '商品名称',
      expect.stringContaining('1:1主图'),
      expect.stringContaining('3:4主图'),
      '状态',
      '操作',
    ])

    // 3:4 header tooltip matches the live-verified spec (1440x1920)
    const header34TipTrigger = within(headers[3]).getByRole('button')
    fireEvent.click(header34TipTrigger)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '宽高比为3:4，推荐尺寸1440x1920；至多可上传5张',
    )
    fireEvent.keyDown(window, { key: 'Escape' })

    // Product column: thumbnail + ID + Qianniu page link
    expect(screen.getByTestId('product-thumb-row-slot-1')).toHaveAttribute(
      'src',
      'https://example.com/1x1_1.jpg',
    )
    expect(screen.getByText('ID: item-slot-901')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '商品装修' })).toHaveAttribute(
      'href',
      expect.stringContaining('myseller.taobao.com'),
    )

    // 1:1 strip: all 5 slots wrap onto further rows instead of clipping
    const strip11 = screen.getByTestId('slot-strip-1-1-row-slot-1')
    expect(strip11.className).toContain('flex-wrap')
    expect(within(strip11).getAllByTestId(/^slot-11-\d+$/)).toHaveLength(5)
    expect(within(strip11).getByTestId('slot-11-1').className).toContain('aspect-square')
    expect(within(strip11).getByTestId('slot-11-5')).toHaveAttribute('data-slot-state', 'empty')
    expect(within(strip11).getByTestId('slot-11-5').className).toContain('border-dashed')

    // 3:4 strip: all 5 slots visible, wrapping
    const strip34 = screen.getByTestId('slot-strip-3-4-row-slot-1')
    expect(strip34.className).toContain('flex-wrap')
    expect(within(strip34).getAllByTestId(/^slot-34-\d+$/)).toHaveLength(5)
    expect(within(strip34).getByTestId('slot-34-1')).toHaveAttribute('data-slot-state', 'filled_on_qianniu')
    expect(within(strip34).getByTestId('slot-34-2')).toHaveAttribute('data-slot-state', 'candidate')
    expect(within(strip34).getByTestId('slot-34-2')).toHaveTextContent('#2')
    expect(within(strip34).getByTestId('slot-34-2')).toHaveTextContent('AI通过')
    expect(within(strip34).getByTestId('slot-34-3')).toHaveAttribute('data-slot-state', 'candidate')
    expect(within(strip34).getByTestId('slot-34-3')).toHaveTextContent('需人工')
    expect(within(strip34).getByTestId('slot-34-4')).toHaveAttribute('data-slot-state', 'empty')
    expect(within(strip34).getByTestId('slot-34-4')).toHaveTextContent('上传图片')
    expect(within(strip34).getByTestId('slot-34-5')).toHaveAttribute('data-slot-state', 'no_source')
    expect(within(strip34).getByTestId('slot-34-5')).toHaveTextContent('无原图')

    // Status column: per-slot concrete numbers + hover breakdown
    const summary = screen.getByTestId('slot-summary-row-slot-1')
    expect(summary).toHaveTextContent('已补 3/5 格')
    expect(summary).toHaveTextContent('AI 通过 1')
    expect(summary).toHaveTextContent('需人工 1')
    fireEvent.mouseEnter(summary)
    const summaryTip = await screen.findByRole('tooltip')
    expect(summaryTip).toHaveTextContent('#1')
    expect(summaryTip).toHaveTextContent('#2')
    expect(summaryTip).toHaveTextContent('#3')
    expect(summaryTip).toHaveTextContent('#5')
  })

  it('supports per-slot review panel switching (#1~#5), categorized AI checks, immediate approve/reject with candidate_ids, and hides 补到千牛 until item.status === pending_writeback', async () => {
    const store = makeStore({ id: 'tb-slot', name: 'TB Slot Store', platforms: ['taobao'] })
    const c1 = makeCandidate('cand-1', 1)
    const c2 = makeCandidate('cand-2', 2, {
      ai_review: {
        verdict: 'needs_human',
        reasons: ['check added text'],
        vision: {
          verdict: 'needs_human',
          reasons: ['check added text'],
          checks: [
            { key: 'no_prohibited_overlay', passed: true },
            { key: 'no_extra_items', passed: true },
            { key: 'text_matches_original', passed: false, reason: '号数模糊' },
          ],
        },
      },
    })
    const c3 = makeCandidate('cand-3', 3)

    const initialSlots: SlotStateOut[] = [
      { slot_index: 1, qianniu_image_url: null, candidate: c1, state: 'candidate' },
      { slot_index: 2, qianniu_image_url: null, candidate: c2, state: 'candidate' },
      { slot_index: 3, qianniu_image_url: null, candidate: c3, state: 'candidate' },
      { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
      { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
    ]

    const initialItem = makeItem({
      candidates: [c1, c2, c3],
      slot_states: initialSlots,
      latest_candidate: c1,
      status: 'pending_human_review',
    })

    const afterSlot1Approved: Main34Item = {
      ...initialItem,
      status: 'pending_human_review',
      last_error: 'Missing human approval for slot(s): #2, #3',
      candidates: [
        { ...c1, human_review: { decision: 'approve' } },
        c2,
        c3,
      ],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: { ...c1, human_review: { decision: 'approve' } }, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: c2, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: c3, state: 'candidate' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    }

    const afterAllApproved: Main34Item = {
      ...afterSlot1Approved,
      status: 'pending_writeback',
      last_error: null,
      candidates: [
        { ...c1, human_review: { decision: 'approve' } },
        { ...c2, human_review: { decision: 'approve' } },
        { ...c3, human_review: { decision: 'approve' } },
      ],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: { ...c1, human_review: { decision: 'approve' } }, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: { ...c2, human_review: { decision: 'approve' } }, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: { ...c3, human_review: { decision: 'approve' } }, state: 'candidate' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    }

    let serverItem = initialItem
    vi.spyOn(main34Api, 'getItems').mockImplementation(async () => listResponse([serverItem]))
    const reviewSpy = vi.spyOn(main34Api, 'submitHumanReview')
      .mockImplementationOnce(async () => {
        serverItem = afterSlot1Approved
        return afterSlot1Approved
      })
      .mockImplementationOnce(async () => {
        serverItem = afterAllApproved
        return afterAllApproved
      })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('action-review-btn')).toBeInTheDocument())

    // Before all empty slots approved, 补到千牛 must NOT appear
    expect(screen.queryByTestId('action-writeback-btn')).toBeNull()

    fireEvent.click(screen.getByTestId('action-review-btn'))
    const dialog = screen.getByRole('dialog')

    // #1~#5 switcher tabs exist; switch to #2 to verify side-by-side comparison & check categories
    fireEvent.click(within(dialog).getByTestId('review-slot-tab-2'))
    expect(within(dialog).getByText('第 #2 张 1:1 原图')).toBeInTheDocument()
    expect(within(dialog).getByText('第 #2 张 3:4 候选')).toBeInTheDocument()
    expect(within(dialog).getAllByText('新增文字/元素').length).toBeGreaterThanOrEqual(1)
    expect(within(dialog).getByText('原有文字被改坏')).toBeInTheDocument()
    expect(within(dialog).getByText(/号数模糊/)).toBeInTheDocument()

    // Switch back to #1 and click 确认这张 -> submits candidate_ids: ['cand-1'], keeps modal open, advances to #2
    fireEvent.click(within(dialog).getByTestId('review-slot-tab-1'))
    fireEvent.click(within(dialog).getByTestId('slot-approve-btn'))

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenNthCalledWith(
        1,
        'tb-slot',
        'item-slot-901',
        expect.objectContaining({
          decision: 'approve',
          candidate_ids: ['cand-1'],
        }),
      )
    })

    // Modal stayed open and auto-advanced to #2; 补到千牛 still NOT rendered while status === pending_human_review
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(within(screen.getByRole('dialog')).getByText('第 #2 张 3:4 候选')).toBeInTheDocument()
    expect(screen.queryByTestId('action-writeback-btn')).toBeNull()

    // Select checkboxes for #2 and #3 -> click "确认已选的 2 张"
    fireEvent.click(within(dialog).getByTestId('review-slot-check-2'))
    fireEvent.click(within(dialog).getByTestId('review-slot-check-3'))
    const approveSelectedBtn = within(dialog).getByRole('button', { name: '确认已选的 2 张' })
    fireEvent.click(approveSelectedBtn)

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenNthCalledWith(
        2,
        'tb-slot',
        'item-slot-901',
        expect.objectContaining({
          decision: 'approve',
          candidate_ids: ['cand-2', 'cand-3'],
        }),
      )
      // Now backend returned pending_writeback -> 补到千牛 appears!
      expect(screen.getByTestId('action-writeback-btn')).toBeInTheDocument()
    })
  })

  it('opens zoomable side-by-side lightbox on thumbnail click and displays resolution (including naturalWidth) and file size', async () => {
    const store = makeStore({ id: 'tb-slot', name: 'TB Slot Store', platforms: ['taobao'] })
    const c1 = makeCandidate('cand-lb-1', 1, {
      ai_review: {
        verdict: 'pass',
        reasons: [],
        deterministic: { ok: true, reasons: [], width: 750, height: 1000, size_bytes: 204800 },
      },
    })
    const item = makeItem({
      candidates: [c1],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: c1, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 3, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(listResponse([item]))
    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('slot-34-1')).toBeInTheDocument())

    // Click slot #1 candidate image in the table row
    fireEvent.click(screen.getByTestId('slot-34-1-img'))

    const lightbox = await screen.findByTestId('image-lightbox-modal')
    expect(lightbox).toHaveTextContent('大图对比预览')
    expect(lightbox).toHaveTextContent('750×1000')
    expect(lightbox).toHaveTextContent('200.0 KB')

    // Simulate naturalWidth/naturalHeight loading on left 1:1 original image
    const origImg = within(lightbox).getByTestId('lightbox-original-img')
    Object.defineProperty(origImg, 'naturalWidth', { value: 800, configurable: true })
    Object.defineProperty(origImg, 'naturalHeight', { value: 800, configurable: true })
    fireEvent.load(origImg)
    expect(lightbox).toHaveTextContent('800×800')

    // Zoom in button increases scale
    const zoomInBtn = within(lightbox).getByRole('button', { name: '放大' })
    fireEvent.click(zoomInBtn)
    expect(within(lightbox).getByTestId('lightbox-zoom-level')).toHaveTextContent('150%')
  })

  it('renders zip archive button, writeback-plan file mapping 1_<itemId>_<n>.jpg, and manual fallback banner with slot count', async () => {
    const store = makeStore({ id: 'tb-slot', name: 'TB Slot Store', platforms: ['taobao'] })
    const c1 = makeCandidate('cand-wb-1', 1, { human_review: { decision: 'approve' } })
    const c2 = makeCandidate('cand-wb-2', 2, { human_review: { decision: 'approve' } })
    const archiveUrl = '/api/stores/tb-slot/main-3-4/items/item-slot-901/candidates/archive'

    const item = makeItem({
      status: 'pending_writeback',
      candidates: [c1, c2],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: c1, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: c2, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
      latest_writeback: {
        writeback_id: 'wb-1',
        candidate_id: 'cand-wb-1',
        before_snapshot: {},
        after_snapshot: {},
        status: 'pending_writeback',
        gate_resolution: 'human_required',
        gate_code: 'SLIDER_CAPTCHA',
        archive_url: archiveUrl,
        manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
        manual_slots: [
          {
            slot_index: 1,
            candidate_id: 'cand-wb-1',
            filename: '1_item-slot-901_1.jpg',
            source_index: 1,
            download_url: '/api/stores/tb-slot/main-3-4/candidates/cand-wb-1/download',
          },
          {
            slot_index: 2,
            candidate_id: 'cand-wb-2',
            filename: '1_item-slot-901_2.jpg',
            source_index: 2,
            download_url: '/api/stores/tb-slot/main-3-4/candidates/cand-wb-2/download',
          },
        ],
        manual_fallback: {
          slot_count: 2,
          archive_url: archiveUrl,
          manual_upload_url: 'https://myseller.taobao.com/home.htm/SellManage/all_sucai',
        },
        auto_reupload_allowed: true,
        error: '需要滑块验证，请手动上传 2 张图片',
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(listResponse([item]))
    vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({
      store_id: 'tb-slot',
      item_id: 'item-slot-901',
      status: 'pending_writeback',
      ready: true,
      missing_slots: [],
      archive_url: archiveUrl,
      slots: item.latest_writeback!.manual_slots!,
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('action-download-zip-btn')).toBeInTheDocument())

    const zipBtn = screen.getByTestId('action-download-zip-btn')
    expect(zipBtn).toHaveTextContent('下载全部（zip）')
    expect(zipBtn).toHaveAttribute('href', archiveUrl)

    // Lists each slot filename and source image index
    expect(screen.getAllByText(/1_item-slot-901_1\.jpg/).length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText(/1_item-slot-901_2\.jpg/).length).toBeGreaterThanOrEqual(1)

    const fallbackBanner = screen.getByTestId('manual-fallback-banner')
    expect(fallbackBanner).toHaveTextContent('可手动上传 2 格')
    const open = vi.spyOn(main34Api, 'openChallenge').mockResolvedValue({ opened: true })
    const write = vi.spyOn(main34Api, 'writeback')
    fireEvent.click(within(fallbackBanner).getByRole('button', { name: '在本店浏览器完成验证' }))
    await waitFor(() => expect(open).toHaveBeenCalledWith(store.id))
    expect(write).not.toHaveBeenCalled()
    expect(within(fallbackBanner).getByText(/第 #1 格：1_item-slot-901_1\.jpg（对应第 1 张原图）/)).toBeInTheDocument()
  })

  it('shows inline 重做这一格 for rejected slot calling /retry with slot_indices and counts batch progress by slots', async () => {
    const store = makeStore({ id: 'tb-slot', name: 'TB Slot Store', platforms: ['taobao'] })
    const c1 = makeCandidate('cand-ok', 1, { human_review: { decision: 'approve' } })
    const c2 = makeCandidate('cand-rej', 2, {
      ai_review: { verdict: 'reject', reasons: ['原有文字歪斜'] },
      human_review: { decision: 'reject', note: '文字糊了' },
    })

    const item1 = makeItem({
      id: 'r-rej',
      item_id: 'item-rej',
      title: '商品1-退回格',
      status: 'pending_human_review',
      candidates: [c1, c2],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: c1, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: c2, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    const itemBatchA = makeItem({
      id: 'r-batch-a',
      item_id: 'item-ba',
      title: '商品2-缺3格',
      status: 'missing_3_4',
      source_images: ['a1.jpg', 'a2.jpg', 'a3.jpg'],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: null, state: 'empty' },
        { slot_index: 2, qianniu_image_url: null, candidate: null, state: 'empty' },
        { slot_index: 3, qianniu_image_url: null, candidate: null, state: 'empty' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(listResponse([item1, itemBatchA]))

    const retrySpy = vi.spyOn(main34Api, 'retry').mockResolvedValue({
      ...item1,
      status: 'ai_reviewing',
    })
    vi.spyOn(main34Api, 'aiReview').mockResolvedValue({
      item: item1,
      candidate: c2,
      review: { verdict: 'pass', reasons: [] },
      reviews: [{ slot_index: 2, candidate_id: 'cand-rej', verdict: 'pass', reasons: [], checks: [] }],
      auto_retry_eligible: true,
      auto_retried: false,
      parked: false,
    } satisfies AIReviewResponse)

    let resolveGen!: (val: Main34Item) => void
    vi.spyOn(main34Api, 'generate').mockImplementation(
      () => new Promise<Main34Item>(resolve => { resolveGen = resolve }),
    )

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('retry-slot-btn-2')).toBeInTheDocument())

    // AI reject reason is displayed for slot #2
    expect(screen.getByText(/原有文字歪斜|文字糊了/)).toBeInTheDocument()

    // Click 重做这一格 for slot #2 -> sends pure-AI options with slot_indices: [2]
    fireEvent.click(screen.getByTestId('retry-slot-btn-2'))
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith('tb-slot', 'item-rej', {
        slot_indices: [2],
        generation_method: 'ai',
        ai_mode: 'full_image',
        prompt_style: 'auto',
      })
    })

    // Select itemBatchA (3 empty slots) and batch generate -> progress counts 0 / 3 slots
    const checkboxes = screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[2])
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))

    await waitFor(() => {
      expect(screen.getByTestId('batch-progress-banner')).toHaveTextContent('已提交 0 / 共 3 格')
    })

    resolveGen({ ...itemBatchA, status: 'generating' })
    await waitFor(() => {
      expect(screen.queryByTestId('batch-progress-banner')).toBeNull()
    })
  })

  it('supports AI generation method selector, distinguishes risk=none vs text_heavy badges, and renders per-slot readback evidence & EN check categories', async () => {
    const store = makeStore({ id: 'tb-slot', name: 'TB Slot Store', platforms: ['taobao'] })
    const candSafe = makeCandidate('cand-safe', 1, {
      generation_method: 'extend',
      risk: 'none',
    })
    const candRiskyAi = makeCandidate('cand-ai-risky', 2, {
      generation_method: 'ai',
      risk: 'text_heavy',
      generation_note: 'edge_density=0.29 >= 0.25; crop_recomposite top=0.18 bottom=0.22',
    })

    const itemMissing = makeItem({
      id: 'r-ai-gen',
      item_id: 'item-ai-1',
      title: '商品AI选择器测试',
      status: 'missing_3_4',
      source_images: ['s1.jpg', 's2.jpg'],
    })

    const itemCandidates = makeItem({
      id: 'r-risk',
      item_id: 'item-risk-1',
      title: '商品风险角标测试',
      status: 'pending_human_review',
      candidates: [candSafe, candRiskyAi],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: candSafe, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: candRiskyAi, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    const itemReadbackFailed = makeItem({
      id: 'r-rb-fail',
      item_id: 'item-rb-1',
      title: '商品逐格回读失败测试',
      status: 'readback_failed',
      last_error: 'slot #2 mismatch',
      latest_writeback: {
        writeback_id: 'wb-rb',
        candidate_id: 'cand-safe',
        before_snapshot: {},
        after_snapshot: {},
        status: 'failed',
        auto_reupload_allowed: false,
        error: 'slot #2 mismatch',
        per_slot: [
          {
            slot_index: 1,
            matched: true,
            expected_url: 'https://cdn.example.com/ok1.jpg',
            observed_url: 'https://cdn.example.com/ok1.jpg',
          },
          {
            slot_index: 2,
            matched: false,
            reason: 'url_changed',
            expected_url: 'https://cdn.example.com/expected2.jpg',
            observed_url: 'https://cdn.example.com/old2.jpg',
          },
        ],
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      },
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(
      listResponse([itemMissing, itemCandidates, itemReadbackFailed]),
    )
    const genSpy = vi.spyOn(main34Api, 'generate').mockResolvedValue({
      ...itemMissing,
      status: 'generating',
    })

    const { unmount } = render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('商品风险角标测试')).toBeInTheDocument())

    // 1. risk='none' must NOT show risk badge, while risk='text_heavy' shows 文字多 + AI badge
    const riskRow = screen.getByText('商品风险角标测试').closest('tr')!
    expect(within(riskRow).queryByTestId('slot-34-1-risk')).toBeNull()
    expect(within(riskRow).getByTestId('slot-34-1-method')).toHaveTextContent('扩边')
    expect(within(riskRow).getByTestId('slot-34-2-method')).toHaveTextContent('AI')
    expect(within(riskRow).getByTestId('slot-34-2-risk')).toHaveTextContent('文字多')

    // 2. Toolbar removes extend/outpaint/template controls and always generates with pure AI + auto brief.
    expect(screen.queryByTestId('generation-method-select')).toBeNull()
    expect(screen.queryByTestId('ai-mode-select')).toBeNull()
    expect(screen.queryByTestId('prompt-style-group')).toBeNull()
    expect(screen.queryByTestId('prompt-style-auto')).toBeNull()
    expect(screen.getByTestId('ai-model-select')).toBeInTheDocument()
    expect(screen.getByTestId('review-model-select')).toBeInTheDocument()
    expect(screen.getByTestId('refresh-models-btn')).toBeInTheDocument()
    const missingRow = screen.getByText('商品AI选择器测试').closest('tr')!
    fireEvent.click(within(missingRow).getByTestId('action-generate-btn'))
    await waitFor(() => {
      expect(genSpy).toHaveBeenCalledWith('tb-slot', 'item-ai-1', {
        generation_method: 'ai',
        ai_mode: 'full_image',
        prompt_style: 'auto',
      })
    })

    // 3. Readback failure EvidenceModal renders per-slot verification table
    const rbRow = screen.getByText('商品逐格回读失败测试').closest('tr')!
    fireEvent.click(within(rbRow).getByRole('button', { name: '查看证据' }))
    const evDialog = await screen.findByRole('dialog')
    expect(evDialog).toHaveTextContent('逐格回读比对')
    expect(evDialog).toHaveTextContent('https://cdn.example.com/expected2.jpg')
    expect(evDialog).toHaveTextContent('https://cdn.example.com/old2.jpg')
    fireEvent.click(within(evDialog).getByRole('button', { name: '关闭' }))

    const unlock = vi.spyOn(main34Api, 'unlockReadback').mockResolvedValue({
      item: { ...itemReadbackFailed, status: 'pending_human_review' },
    })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    const unlockButton = within(rbRow).getByRole('button', { name: '人工解锁回读' })
    fireEvent.click(unlockButton)
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('请先在千牛核对'))
    expect(unlock).not.toHaveBeenCalled()
    fireEvent.click(unlockButton)
    expect(unlock).toHaveBeenCalledWith('tb-slot', 'item-rb-1')
    confirm.mockRestore()

    unmount()

    // 4. EN check categories render properly
    render(wrap(<MainImageWorkbench store={store} />, 'en'))
    await waitFor(() => expect(screen.getByText('商品风险角标测试')).toBeInTheDocument())
    fireEvent.click(within(screen.getByText('商品风险角标测试').closest('tr')!).getByTestId('action-review-btn'))
    const enDialog = await screen.findByRole('dialog')
    expect(enDialog).toHaveTextContent('Added Text / Elements')
    expect(enDialog).toHaveTextContent('Original Text Altered')
  })

  it('renders broken 404 qianniu slot as expired and dispatches pure AI generation', async () => {
    const store = makeStore({ id: 'tb-broken', name: 'TB Broken Store', platforms: ['taobao'] })
    const itemBroken = makeItem({
      id: 'item-broken-1',
      store_id: 'tb-broken',
      item_id: 'item-broken-code',
      title: '失效槽位测试商品',
      source_images: [
        'https://cdn.example.com/sq1.jpg',
        'https://cdn.example.com/sq2.jpg',
      ],
      current_3_4_images: [
        { url: 'https://cdn.example.com/ok1.jpg', width: 750, height: 1000, slot_index: 1 },
        { url: 'https://cdn.example.com/dead2.jpg', slot_index: 2 },
      ],
      slot_states: [
        {
          slot_index: 1,
          qianniu_image_url: 'https://cdn.example.com/ok1.jpg',
          candidate: null,
          square_candidate: null,
          state: 'filled_on_qianniu',
          source_image_url: 'https://cdn.example.com/sq1.jpg',
          retry_count: 0,
        },
        {
          slot_index: 2,
          qianniu_image_url: 'https://cdn.example.com/dead2.jpg',
          candidate: null,
          square_candidate: null,
          state: 'filled_on_qianniu',
          source_image_url: 'https://cdn.example.com/sq2.jpg',
          retry_count: 0,
        },
        { slot_index: 3, qianniu_image_url: null, candidate: null, square_candidate: null, state: 'empty', retry_count: 0 },
        { slot_index: 4, qianniu_image_url: null, candidate: null, square_candidate: null, state: 'empty', retry_count: 0 },
        { slot_index: 5, qianniu_image_url: null, candidate: null, square_candidate: null, state: 'empty', retry_count: 0 },
      ],
      status: 'missing_3_4',
    })

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(listResponse([itemBroken]))
    const genSpy = vi.spyOn(main34Api, 'generate').mockResolvedValue({
      ...itemBroken,
      status: 'generating',
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByText('失效槽位测试商品')).toBeInTheDocument())

    const row = screen.getByText('失效槽位测试商品').closest('tr')!
    const slot2Img = within(row).getByTestId('slot-34-2-img').querySelector('img')!
    fireEvent.error(slot2Img)
    expect(within(row).getByTestId('slot-34-2')).toHaveAttribute('data-slot-state', 'broken')
    expect(within(row).getByTestId('slot-34-2-broken')).toHaveTextContent('图已失效')
    expect(within(row).getByTestId('slot-34-2')).toHaveTextContent('已失效')

    fireEvent.click(within(row).getByTestId('action-generate-btn'))
    await waitFor(() => {
      expect(genSpy).toHaveBeenCalledWith('tb-broken', 'item-broken-code', {
        generation_method: 'ai',
        ai_mode: 'full_image',
        prompt_style: 'auto',
      })
    })
  })
})
