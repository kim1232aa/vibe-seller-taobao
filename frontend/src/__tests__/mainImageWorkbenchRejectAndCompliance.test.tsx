import type { ReactElement } from 'react'
import { useState } from 'react'
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { SlotStrip } from '../components/mainImageWorkbench/SlotStrip'
import { SlotActionMenu } from '../components/mainImageWorkbench/SlotActionMenu'
import { HumanReviewModal } from '../components/mainImageWorkbench/HumanReviewModal'
import { appendSuggestion } from '../components/mainImageWorkbench/rejectSuggestions'
import { resolveItemSlots, type ResolvedSlot } from '../components/mainImageWorkbench/statusConfig'
import { MaterialReviewModal } from '../components/materialCenter/MaterialReviewModal'
import { MaterialSlotMenu } from '../components/materialCenter/MaterialSlotMenu'
import type { CandidateOut, Main34Item } from '../types'
import type {
  MaterialCenterCandidate,
  MaterialCenterItem,
} from '../materialCenterTypes'

function wrap(ui: ReactElement, lng: 'zh' | 'en' = 'zh') {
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
  return <I18nextProvider i18n={inst}>{ui}</I18nextProvider>
}

function makeCandidate(
  slotIndex: number,
  overrides: Partial<CandidateOut> = {},
): CandidateOut {
  return {
    candidate_id: `cand-test-${slotIndex}`,
    item_id: 'item-demo-001',
    slot_index: slotIndex,
    source_index: slotIndex,
    task_id: null,
    image_path: `/tmp/1_item-demo-001_${slotIndex}.jpg`,
    prompt_version: 'v1',
    model: 'demo/image-model',
    generation_method: 'ai',
    reference_images: [`https://example.com/src-${slotIndex}.jpg`],
    ai_review: {
      verdict: 'needs_human',
      reasons: [],
      deterministic: { ok: true, reasons: [], width: 750, height: 1000, size_bytes: 120_000 },
      vision: { verdict: 'needs_human', reasons: [], checks: [] },
    },
    human_review: null,
    download_url: `/api/stores/store-demo/main-3-4/candidates/cand-test-${slotIndex}/download`,
    created_at: '2026-12-01T00:00:00Z',
    ...overrides,
  }
}

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  return {
    id: 'row-demo-1',
    store_id: 'store-demo',
    item_id: 'item-demo-001',
    title: '示例纯棉家居服套装',
    source_images: [
      'https://example.com/src-1.jpg',
      'https://example.com/src-2.jpg',
      'https://example.com/src-3.jpg',
      'https://example.com/src-4.jpg',
    ],
    current_3_4_images: [],
    status: 'pending_human_review',
    auto_retry_count: 0,
    max_auto_retries: 2,
    last_error: null,
    last_scanned_at: '2026-12-01T00:00:00Z',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    latest_candidate: null,
    latest_writeback: null,
    ...overrides,
  }
}

function makeMaterialCandidate(
  overrides: Partial<MaterialCenterCandidate> = {},
): MaterialCenterCandidate {
  return {
    candidate_id: 'mc-cand-1',
    item_id: 'item-demo-001',
    material_type: 'white_bg',
    image_url: 'https://example.com/mc-white.jpg',
    download_url: 'https://example.com/mc-white-dl.jpg',
    image_format: 'jpg',
    width: 800,
    height: 800,
    size_bytes: 95_000,
    has_alpha: false,
    target_aspect: '1:1',
    model: 'demo/image-model',
    generation_method: 'ai',
    reference_images: ['https://example.com/src-1.jpg'],
    ai_review: {
      verdict: 'reject',
      reasons: ['背景有灰边'],
      checks: {
        same_product: true,
        pure_white_bg: false,
        no_promotional_text: false,
        no_human_parts: true,
        subject_intact: true,
        compliance_and_safety: false,
      },
    },
    human_review: null,
    created_at: '2026-12-01T00:00:00Z',
    ...overrides,
  }
}

function makeMaterialItem(cand: MaterialCenterCandidate): MaterialCenterItem {
  return {
    id: 'mc-row-1',
    store_id: 'store-demo',
    item_id: 'item-demo-001',
    title: '示例白底素材商品',
    cover_url: 'https://example.com/src-1.jpg',
    reference_images: [
      { slot: 1, url: 'https://example.com/src-1.jpg', recommended: true, is_text_heavy: false },
    ],
    qianniu_assets: {},
    copy_draft: {
      sell_point_1: '',
      sell_point_2: '',
      short_title: '',
      item_title_8: '',
      recommend_reason: '',
    },
    status: 'pending_human_review',
    candidates: [cand],
    updated_at: '2026-12-01T00:00:00Z',
  }
}

describe('Main 3:4 Rejection Suggestions, Full Reason Display, Compliance & Material Review UI', () => {
  it('appendSuggestion joins with semicolon and deduplicates repeated chips', () => {
    expect(appendSuggestion('', '商品外观/颜色有偏差')).toBe('商品外观/颜色有偏差')
    expect(appendSuggestion('商品外观/颜色有偏差', '商品外观/颜色有偏差')).toBe('商品外观/颜色有偏差')
    expect(appendSuggestion('商品外观/颜色有偏差', '原有文字被改坏/乱码')).toBe(
      '商品外观/颜色有偏差；原有文字被改坏/乱码',
    )
    expect(appendSuggestion('商品外观/颜色有偏差；原有文字被改坏/乱码', '商品外观/颜色有偏差')).toBe(
      '商品外观/颜色有偏差；原有文字被改坏/乱码',
    )
  })

  it('SlotActionMenu widens on reject, fills/appends preset chips without duplicates, and submits note', async () => {
    const c1 = makeCandidate(1)
    const item = makeItem({ candidates: [c1], latest_candidate: c1 })
    const onRejectSlot = vi.fn().mockResolvedValue(undefined)

    render(
      wrap(
        <SlotStrip
          variant="3-4"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onUploadSlot={vi.fn()}
          onRejectSlot={onRejectSlot}
        />,
      ),
    )

    fireEvent.click(screen.getByTestId('slot-34-1-edit'))
    const menu = screen.getByTestId('slot-menu-1')
    expect(menu.className).toContain('min-w-[144px]')

    // First click opens inline reject note + chips
    fireEvent.click(screen.getByTestId('slot-action-reject-1'))
    expect(menu.className).toContain('min-w-[240px]')
    const noteInput = screen.getByTestId('slot-reject-note-1') as HTMLInputElement

    fireEvent.click(within(menu).getByRole('button', { name: '商品外观/颜色有偏差' }))
    fireEvent.click(within(menu).getByRole('button', { name: '原有文字被改坏/乱码' }))
    fireEvent.click(within(menu).getByRole('button', { name: '商品外观/颜色有偏差' }))
    expect(noteInput.value).toBe('商品外观/颜色有偏差；原有文字被改坏/乱码')

    // Second click submits the accumulated note
    fireEvent.click(screen.getByTestId('slot-action-reject-1'))
    await waitFor(() => {
      expect(onRejectSlot).toHaveBeenCalledWith(
        item,
        'cand-test-1',
        1,
        '商品外观/颜色有偏差；原有文字被改坏/乱码',
      )
    })
  })

  it('HumanReviewModal fills rejectNote via preset suggestion chips and submits reject', async () => {
    const c1 = makeCandidate(1)
    const item = makeItem({ candidates: [c1], latest_candidate: c1 })
    let latestSubmittedNote = ''
    const onSubmit = vi.fn().mockImplementation(async () => undefined)

    function StatefulReviewHarness() {
      const [checks, setChecks] = useState({ check1: false, check2: false, check3: false })
      const [rejectNote, setRejectNote] = useState('')
      return (
        <HumanReviewModal
          reviewItem={item}
          onClose={vi.fn()}
          onSubmit={async (decision, ids) => {
            latestSubmittedNote = rejectNote
            await onSubmit(decision, ids)
          }}
          humanChecks={checks}
          setHumanChecks={setChecks}
          rejectNote={rejectNote}
          setRejectNote={setRejectNote}
          submittingReview={false}
        />
      )
    }

    render(wrap(<StatefulReviewHarness />))
    const dialog = screen.getByRole('dialog')

    fireEvent.click(within(dialog).getByRole('button', { name: '出现多余文字/牛皮癣' }))
    fireEvent.click(within(dialog).getByRole('button', { name: '背景杂乱或白边明显' }))

    const textarea = within(dialog).getByTestId('human-review-reject-note') as HTMLTextAreaElement
    expect(textarea.value).toBe('出现多余文字/牛皮癣；背景杂乱或白边明显')

    fireEvent.click(within(dialog).getByTestId('slot-reject-btn'))
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith('reject', ['cand-test-1'])
      expect(latestSubmittedNote).toBe('出现多余文字/牛皮癣；背景杂乱或白边明显')
    })
  })

  it('SlotStrip renders full multi-character rejection reasons below the 3:4 strip instead of truncating inside 44px', () => {
    const longHumanReason = '商品主体不完整且边缘有明显白边和多余促销水印文字需要重做'
    const longAiReason = '原有中文卖点文字被改坏且包装颜色明显偏浅'
    const c3 = makeCandidate(3, {
      human_review: { decision: 'reject', note: longHumanReason },
    })
    const c4 = makeCandidate(4, {
      ai_review: {
        verdict: 'reject',
        reasons: [longAiReason],
        deterministic: { ok: true, reasons: [] },
        vision: { verdict: 'reject', reasons: [longAiReason], checks: [] },
      },
    })
    const item = makeItem({
      status: 'human_rejected',
      candidates: [c3, c4],
      slot_states: [
        { slot_index: 1, qianniu_image_url: 'https://example.com/q1.jpg', candidate: null, state: 'filled_on_qianniu' },
        { slot_index: 2, qianniu_image_url: null, candidate: null, state: 'empty' },
        { slot_index: 3, qianniu_image_url: null, candidate: c3, state: 'candidate' },
        { slot_index: 4, qianniu_image_url: null, candidate: c4, state: 'candidate' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    render(
      wrap(
        <SlotStrip
          variant="3-4"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onRetrySlot={vi.fn()}
          onUploadSlot={vi.fn()}
        />,
      ),
    )

    const strip = screen.getByTestId(`slot-strip-3-4-${item.id}`)
    const reasonsBox = screen.getByTestId(`slot-reject-reasons-${item.id}`)

    // Reason text must live in the full-width box below the 5-slot strip, not inside a 44px slot column
    expect(within(strip).queryByText(longHumanReason)).toBeNull()
    expect(within(strip).queryByText(longAiReason)).toBeNull()
    expect(reasonsBox.className).toContain('break-words')
    expect(reasonsBox.className).not.toContain('truncate')
    expect(reasonsBox).toHaveTextContent(`#3：${longHumanReason}`)
    expect(reasonsBox).toHaveTextContent(`#4：${longAiReason}`)
    expect(screen.getByTestId('retry-slot-btn-3')).toBeInTheDocument()
  })

  it('SquareSlotStrip supports inline reject chips + note on 退回 1:1 and shows full rejected reason below strip', async () => {
    const sq5 = makeCandidate(5, {
      candidate_id: 'cand-sq-5',
      target_aspect: '1:1',
      human_review: { decision: 'reject', note: '主体比例偏小且背景边缘发灰需要重新生成' },
    })
    const item = makeItem({
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: null, state: 'filled_on_qianniu' },
        { slot_index: 2, qianniu_image_url: null, candidate: null, state: 'filled_on_qianniu' },
        { slot_index: 3, qianniu_image_url: null, candidate: null, state: 'filled_on_qianniu' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'filled_on_qianniu' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, square_candidate: sq5, state: 'no_source' },
      ],
    })
    const onRejectSlot = vi.fn().mockResolvedValue(undefined)

    render(
      wrap(
        <SlotStrip
          variant="1-1"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onUploadSlot={vi.fn()}
          onRejectSlot={onRejectSlot}
        />,
      ),
    )

    const sqReasonBox = screen.getByTestId(`slot-11-reject-reasons-${item.id}`)
    expect(sqReasonBox).toHaveTextContent('#5：主体比例偏小且背景边缘发灰需要重新生成')

    fireEvent.click(screen.getByTestId('slot-11-5-trigger'))
    fireEvent.click(screen.getByTestId('slot-11-reject-5'))
    expect(onRejectSlot).not.toHaveBeenCalled()

    const sqMenu = screen.getByTestId('slot-11-menu-5')
    fireEvent.click(within(sqMenu).getByRole('button', { name: '主体变形或比例偏小' }))
    expect((screen.getByTestId('slot-11-reject-note-5') as HTMLInputElement).value).toBe('主体变形或比例偏小')

    fireEvent.click(screen.getByTestId('slot-11-reject-5'))
    await waitFor(() => {
      expect(onRejectSlot).toHaveBeenCalledWith(item, 'cand-sq-5', 5, '主体变形或比例偏小')
    })
  })

  it('HumanReviewModal renders compliance check categories, Chinese labels, and compliance_issues in ZH and EN', () => {
    const c1 = makeCandidate(1, {
      ai_review: {
        verdict: 'reject',
        reasons: ['存在疑似广告法违禁词'],
        deterministic: { ok: true, reasons: [], width: 750, height: 1000 },
        vision: {
          verdict: 'reject',
          reasons: ['存在疑似广告法违禁词'],
          compliance_issues: ['疑似绝对化用语“全网最低价”', '角落存在外部导流二维码'],
          checks: [
            { key: 'ad_law_compliant', passed: false, reason: '包含极限词' },
            { key: 'platform_rule_compliant', passed: false, reason: '有外部二维码' },
            { key: 'no_prohibited_hazardous', passed: true },
          ],
        },
      },
    })
    const item = makeItem({ status: 'ai_rejected', candidates: [c1], latest_candidate: c1 })

    const { unmount } = render(
      wrap(
        <HumanReviewModal
          reviewItem={item}
          onClose={vi.fn()}
          onSubmit={vi.fn()}
          humanChecks={{ check1: false, check2: false, check3: false }}
          setHumanChecks={vi.fn()}
          rejectNote=""
          setRejectNote={vi.fn()}
          submittingReview={false}
        />,
        'zh',
      ),
    )

    const zhDialog = screen.getByRole('dialog')
    expect(zhDialog).toHaveTextContent('广告法合规')
    expect(zhDialog).toHaveTextContent('平台规则')
    expect(zhDialog).toHaveTextContent('违禁/危险品')
    expect(zhDialog).toHaveTextContent('符合广告法（无极限词/虚假夸大/绝对化用语）')
    expect(zhDialog).toHaveTextContent('符合平台规则（无牛皮癣/导流/违规标识）')
    expect(zhDialog).toHaveTextContent('不含违禁品或危险品元素')

    const complianceBanner = within(zhDialog).getByTestId('ai-compliance-issues')
    expect(complianceBanner).toHaveTextContent('合规/安全提示：')
    expect(complianceBanner).toHaveTextContent('疑似绝对化用语“全网最低价”；角落存在外部导流二维码')

    unmount()

    render(
      wrap(
        <HumanReviewModal
          reviewItem={item}
          onClose={vi.fn()}
          onSubmit={vi.fn()}
          humanChecks={{ check1: false, check2: false, check3: false }}
          setHumanChecks={vi.fn()}
          rejectNote=""
          setRejectNote={vi.fn()}
          submittingReview={false}
        />,
        'en',
      ),
    )
    const enDialog = screen.getByRole('dialog')
    expect(enDialog).toHaveTextContent('Ad Law Compliance')
    expect(enDialog).toHaveTextContent('Platform Rules')
    expect(enDialog).toHaveTextContent('Prohibited / Hazardous')
    expect(within(enDialog).getByTestId('ai-compliance-issues')).toHaveTextContent('Compliance / Safety Notice:')
  })

  it('MaterialReviewModal maps check keys including compliance_and_safety to Chinese and appends reject chips', async () => {
    const cand = makeMaterialCandidate()
    const item = makeMaterialItem(cand)
    const onReject = vi.fn().mockResolvedValue(undefined)

    render(
      wrap(
        <MaterialReviewModal
          item={item}
          candidate={cand}
          busy={false}
          onClose={vi.fn()}
          onSelectCandidate={vi.fn()}
          onApprove={vi.fn()}
          onReject={onReject}
          onAiReview={vi.fn()}
        />,
      ),
    )

    const dialog = screen.getByTestId('mc-review-dialog')
    expect(dialog).toHaveTextContent('✓ 商品与原图一致')
    expect(dialog).toHaveTextContent('✗ 背景纯白无灰边')
    expect(dialog).toHaveTextContent('✗ 无促销文字/水印')
    expect(dialog).toHaveTextContent('✓ 无人体/手指/嘴唇')
    expect(dialog).toHaveTextContent('✓ 主体完整无畸变')
    expect(dialog).toHaveTextContent('✗ 合规/无违禁元素')
    expect(dialog).not.toHaveTextContent('compliance_and_safety')
    expect(dialog).not.toHaveTextContent('pure_white_bg')

    fireEvent.click(within(dialog).getByRole('button', { name: '背景不够纯白/有灰边' }))
    fireEvent.click(within(dialog).getByRole('button', { name: '疑似拼图/白边/违规元素' }))
    const noteInput = within(dialog).getByTestId('mc-review-reject-note') as HTMLInputElement
    expect(noteInput.value).toBe('背景不够纯白/有灰边；疑似拼图/白边/违规元素')

    fireEvent.click(within(dialog).getByRole('button', { name: '退回' }))
    await waitFor(() => {
      expect(onReject).toHaveBeenCalledWith(cand, '背景不够纯白/有灰边；疑似拼图/白边/违规元素')
    })
  })

  it('MaterialSlotMenu shows previous rejection reason hint box when candidate was rejected', () => {
    const rejectedCand = makeMaterialCandidate({
      human_review: { decision: 'reject', note: '边缘抠穿需要保留高光' },
    })

    render(
      wrap(
        <MaterialSlotMenu
          itemId="item-demo-001"
          materialType="white_bg"
          candidate={rejectedCand}
          whiteBgCandidate={rejectedCand}
          refs={[{ slot: 1, url: 'https://example.com/src-1.jpg', recommended: true }]}
          busy={false}
          onClose={vi.fn()}
          onGenerate={vi.fn()}
          onUploadLocal={vi.fn()}
          onOpenReview={vi.fn()}
          onApprove={vi.fn()}
          onWithdraw={vi.fn()}
        />,
      ),
    )

    const hint = screen.getByTestId('mc-slot-reject-reason-item-demo-001-white_bg')
    expect(hint).toHaveTextContent('边缘抠穿需要保留高光')
  })

  it('SlotActionMenu supports direct feedback-redo and puts override first, while HumanReviewModal formats generation_note JSON cleanly', async () => {
    const onOverride = vi.fn()
    const onRedoWithFeedback = vi.fn()
    const cand = makeCandidate(3, {
      generation_note: JSON.stringify({
        generation_method: 'ai',
        model: 'local:gptfree-pool/gpt-image-2.6',
        aspect_ratio: '3:4',
        risk: 'text_heavy,full_image_text_distortion',
        prompt: 'Keep product centered on pastel studio background.',
        text_analysis: { block_densities: [0.1, 0.2, 0.3] },
      }),
      ai_review: {
        verdict: 'reject',
        reasons: ['原图文字缺失'],
        deterministic: { ok: true, reasons: [], width: 750, height: 1000, size_bytes: 120_000 },
      },
    })
    const item = makeItem({
      status: 'ai_rejected',
      candidates: [cand],
      latest_candidate: cand,
    })

    const { rerender } = render(
      wrap(
        <SlotActionMenu
          slot={{
            slotIndex: 3,
            sourceUrl: 'https://example.com/src-3.jpg',
            referenceUrl: 'https://example.com/src-3.jpg',
            referenceSlotIndex: 3,
            sourceWidth: 800,
            sourceHeight: 800,
            sourceSizeBytes: 12000,
            state: 'candidate',
            qianniuImageUrl: null,
            candidate: cand,
            squareCandidate: null,
            squareDisplayUrl: null,
            displayUrl: cand.image_url ?? null,
            aiReview: (cand.ai_review ?? null) as ResolvedSlot['aiReview'],
            aiVerdict: 'reject',
            aiReasons: ['原图文字缺失'],
            humanDecision: null,
            humanNote: null,
            isApproved: false,
            isRejected: true,
            width: 750,
            height: 1000,
            sizeBytes: 24000,
          }}
          hasImage
          isDone={false}
          busy={false}
          isSlotBusy={false}
          canUpload
          canGenerate
          canWithdraw
          canApprove={false}
          canOverrideAiReject
          canReject
          onUploadLocal={vi.fn()}
          onGenerateFromSource={vi.fn()}
          onViewLarge={vi.fn()}
          onReplaceImage={vi.fn()}
          onWithdraw={vi.fn()}
          onApprove={vi.fn()}
          onOverrideAiReject={onOverride}
          onReject={vi.fn()}
          onRedoSlot={vi.fn()}
          onRedoWithFeedback={onRedoWithFeedback}
        />,
      ),
    )

    const menu = screen.getByTestId('slot-menu-3')
    const menuButtons = within(menu).getAllByRole('menuitem')
    const labels = menuButtons.map(b => b.textContent)
    expect(labels.indexOf('人工放行（忽略 AI 驳回）')).toBeLessThan(labels.indexOf('退回重做'))

    fireEvent.click(within(menu).getByTestId('slot-action-feedback-retry-3'))
    fireEvent.click(within(menu).getByTestId('slot-feedback-chip-3-0'))
    fireEvent.click(within(menu).getByTestId('slot-action-feedback-retry-3'))
    expect(onRedoWithFeedback).toHaveBeenCalledWith('原图文字缺失；商品外观/颜色有偏差')

    const onOverrideModal = vi.fn().mockResolvedValue(undefined)
    const onRetryModal = vi.fn()
    rerender(
      wrap(
        <HumanReviewModal
          reviewItem={item}
          initialSlotIndex={3}
          onClose={vi.fn()}
          onSubmit={vi.fn()}
          onOverrideAiReject={onOverrideModal}
          onRetrySlot={onRetryModal}
          humanChecks={{ check1: false, check2: false, check3: false }}
          setHumanChecks={vi.fn()}
          rejectNote="请保留底部卖点文字"
          setRejectNote={vi.fn()}
          submittingReview={false}
        />,
      ),
    )

    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('Keep product centered on pastel studio background.')
    expect(dialog).not.toHaveTextContent('block_densities')
    fireEvent.click(within(dialog).getByTestId('slot-feedback-retry-btn'))
    expect(onRetryModal).toHaveBeenCalledWith(item, 3, { feedback: '请保留底部卖点文字' })
    fireEvent.click(within(dialog).getByTestId('approve-all-slots-btn'))
    await waitFor(() => {
      expect(onOverrideModal).toHaveBeenCalledWith(['cand-test-3'])
    })
  })

  it('SlotActionMenu does not prefill AI-pass praise reasons when opening feedback-redo on a passed slot', () => {
    const passCand = makeCandidate(5, {
      ai_review: {
        verdict: 'pass',
        reasons: ['商品主体数量、款式一致', '原有文字完整保留'],
        deterministic: { ok: true, reasons: [], width: 750, height: 1000, size_bytes: 120_000 },
      },
    })
    render(
      wrap(
        <SlotActionMenu
          slot={{
            slotIndex: 5,
            sourceUrl: 'https://example.com/src-5.jpg',
            referenceUrl: 'https://example.com/src-5.jpg',
            referenceSlotIndex: 5,
            sourceWidth: 800,
            sourceHeight: 800,
            sourceSizeBytes: 12000,
            state: 'candidate',
            qianniuImageUrl: null,
            candidate: passCand,
            squareCandidate: null,
            squareDisplayUrl: null,
            displayUrl: passCand.image_url ?? null,
            aiReview: (passCand.ai_review ?? null) as ResolvedSlot['aiReview'],
            aiVerdict: 'pass',
            aiReasons: ['商品主体数量、款式一致', '原有文字完整保留'],
            humanDecision: null,
            humanNote: null,
            isApproved: false,
            isRejected: false,
            width: 750,
            height: 1000,
            sizeBytes: 24000,
          }}
          hasImage
          isDone={false}
          busy={false}
          isSlotBusy={false}
          canUpload
          canGenerate
          canWithdraw
          canApprove
          canReject
          onUploadLocal={vi.fn()}
          onGenerateFromSource={vi.fn()}
          onViewLarge={vi.fn()}
          onReplaceImage={vi.fn()}
          onWithdraw={vi.fn()}
          onApprove={vi.fn()}
          onReject={vi.fn()}
          onRedoSlot={vi.fn()}
          onRedoWithFeedback={vi.fn()}
        />,
      ),
    )

    fireEvent.click(screen.getByTestId('slot-action-feedback-retry-5'))
    const input = screen.getByTestId('slot-feedback-note-5') as HTMLInputElement
    expect(input.value).toBe('')
  })

  it('MaterialReviewModal orders tabs 白底图→透明图→场景图, shows human status, and supports inline redo & approve-all', async () => {
    const wb = makeMaterialCandidate({
      candidate_id: 'mc-wb',
      material_type: 'white_bg',
      human_review: { decision: 'reject', note: '背景不够纯白' },
      created_at: '2026-12-01T00:00:00Z',
    })
    const tr = makeMaterialCandidate({
      candidate_id: 'mc-tr',
      material_type: 'transparent',
      image_format: 'png',
      has_alpha: true,
      created_at: '2026-12-01T00:01:00Z',
    })
    const sc = makeMaterialCandidate({
      candidate_id: 'mc-sc',
      material_type: 'scene',
      created_at: '2026-12-01T00:02:00Z',
    })
    const item = {
      ...makeMaterialItem(sc),
      // Deliberately reverse creation order (scene -> transparent -> white_bg)
      candidates: [sc, tr, wb],
    }
    const onRedo = vi.fn().mockResolvedValue(undefined)
    const onApproveAll = vi.fn().mockResolvedValue(undefined)

    render(
      wrap(
        <MaterialReviewModal
          item={item}
          candidate={wb}
          busy={false}
          onClose={vi.fn()}
          onSelectCandidate={vi.fn()}
          onApprove={vi.fn()}
          onApproveAll={onApproveAll}
          onReject={vi.fn()}
          onRegenerateWithFeedback={onRedo}
          onAiReview={vi.fn()}
        />,
      ),
    )

    const dialog = screen.getByTestId('mc-review-dialog')
    const tabButtons = within(dialog)
      .getAllByRole('button')
      .filter(btn => /白底图 ·|透明图 ·|场景图 ·/.test(btn.textContent || ''))
    expect(tabButtons.map(b => b.textContent?.slice(0, 3))).toEqual(['白底图', '透明图', '场景图'])
    expect(within(dialog).getByTestId('mc-human-status-badge')).toHaveTextContent('人工状态：已退回（背景不够纯白）')

    fireEvent.click(within(dialog).getByTestId('mc-review-redo-btn'))
    await waitFor(() => {
      expect(onRedo).toHaveBeenCalledWith(wb, '背景不够纯白')
    })

    fireEvent.click(within(dialog).getByTestId('mc-review-approve-all-btn'))
    await waitFor(() => {
      expect(onApproveAll).toHaveBeenCalledTimes(1)
    })
  })

  it('HumanReviewModal translates raw risk tokens into Chinese instead of showing full_image_text_distortion', () => {
    const c1 = makeCandidate(1, { risk: 'text_heavy,full_image_text_distortion' })
    const item = makeItem({ candidates: [c1], latest_candidate: c1 })

    render(
      wrap(
        <HumanReviewModal
          reviewItem={item}
          initialSlotIndex={1}
          onClose={vi.fn()}
          onSubmit={vi.fn()}
          humanChecks={{ check1: false, check2: false, check3: false }}
          setHumanChecks={vi.fn()}
          rejectNote=""
          setRejectNote={vi.fn()}
          submittingReview={false}
        />,
      ),
    )

    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('风险提示：文字多、整图文字风险')
    expect(dialog).not.toHaveTextContent('full_image_text_distortion')
  })
})
