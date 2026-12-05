import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { main34Api } from '../api'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { makeStore } from '../test/factories'
import { WorkbenchRow } from '../components/mainImageWorkbench/WorkbenchRow'
import { SlotStrip } from '../components/mainImageWorkbench/SlotStrip'
import {
  MAX_SLOT_UPLOAD_BYTES,
  precheckImageFile,
  type LocalPrecheckResult,
} from '../components/mainImageWorkbench/slotUploadHelpers'
import { resolveItemSlots } from '../components/mainImageWorkbench/statusConfig'
import type { CandidateOut, Main34Item, WorkbenchListResponse } from '../types'

function createTestI18n(lng: 'zh' | 'en' = 'zh') {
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
  return <I18nextProvider i18n={createTestI18n(lng)}>{ui}</I18nextProvider>
}

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'row-upload-1',
    store_id: 'tb-store-1',
    item_id: 'widget-006',
    title: 'acme 演示商品',
    source_images: [
      'https://example.com/orig1.jpg',
      'https://example.com/orig2.jpg',
      'https://example.com/orig3.jpg',
      'https://example.com/orig4.jpg',
      'https://example.com/orig5.jpg',
    ],
    current_3_4_images: [],
    status: 'missing_3_4',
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

function makeUploadedCandidate(slotIndex: number, overrides: Partial<CandidateOut> = {}): CandidateOut {
  return {
    candidate_id: `cand-slot-${slotIndex}`,
    item_id: 'widget-006',
    slot_index: slotIndex,
    task_id: null,
    image_path: `/vibe/main_3_4/acme-shop/1_widget-006_${slotIndex}.jpg`,
    prompt_version: 'upload',
    model: '',
    generation_method: 'upload',
    generation_note: '用户上传（900×1200，JPEG）',
    risk: 'none',
    retry_count: 0,
    width: 900,
    height: 1200,
    size_bytes: 180_000,
    reference_images: [`https://example.com/orig${slotIndex}.jpg`],
    ai_review: null,
    human_review: null,
    download_url: `/api/stores/tb-store-1/main-3-4/candidates/cand-slot-${slotIndex}/download`,
    created_at: new Date().toISOString(),
    ...overrides,
  }
}

function renderRow(
  item: Main34Item,
  opts: {
    lng?: 'zh' | 'en'
    precheckFile?: (file: File) => Promise<LocalPrecheckResult>
    onGenerateOrRetry?: (it: Main34Item) => void
    onRetrySlot?: (it: Main34Item, slotIdx: number) => void
    onWriteback?: (it: Main34Item) => void
  } = {},
) {
  return render(
    wrap(
      <table>
        <tbody>
          <WorkbenchRow
            item={item}
            storeId={item.store_id}
            isChecked={false}
            onToggleSelect={vi.fn()}
            actionLoading={false}
            onGenerateOrRetry={opts.onGenerateOrRetry ?? vi.fn()}
            onRetrySlot={opts.onRetrySlot ?? vi.fn()}
            onResetItem={vi.fn()}
            onViewReason={vi.fn()}
            onOpenReview={vi.fn()}
            onOpenLightbox={vi.fn()}
            onWriteback={opts.onWriteback ?? vi.fn()}
            onReadback={vi.fn()}
            onViewEvidence={vi.fn()}
            precheckFile={opts.precheckFile}
          />
        </tbody>
      </table>,
      opts.lng ?? 'zh',
    ),
  )
}

describe('Main 3:4 Per-Slot Local Image Upload (M39)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('clicking an empty 3:4 slot opens the 2-item menu, accepts JPG/PNG, uploads with progress, and replaces the slot in place with resolution', async () => {
    const item = makeItem()
    const uploadedCand = makeUploadedCandidate(2)

    let resolveUpload!: (val: CandidateOut) => void
    const uploadSpy = vi.spyOn(main34Api, 'uploadSlotImage').mockImplementation(
      (_sid, _iid, _slot, _file, options) => {
        options?.onProgress?.(45)
        return new Promise<CandidateOut>(resolve => {
          resolveUpload = resolve
        })
      },
    )

    const validPrecheck = vi.fn(async (): Promise<LocalPrecheckResult> => ({
      ok: true,
      width: 900,
      height: 1200,
      sizeBytes: 180_000,
      issues: [],
    }))

    renderRow(item, { precheckFile: validPrecheck })

    // Slot #2 has descriptive aria-label naming slot index & empty status
    const slot2Btn = screen.getByTestId('slot-34-2-trigger')
    expect(slot2Btn).toHaveAttribute('aria-label', expect.stringContaining('第 2 格'))
    expect(slot2Btn).toHaveAttribute('aria-label', expect.stringContaining('空位'))

    // Click empty slot #2 -> menu with 2 items
    fireEvent.click(slot2Btn)
    const menu = screen.getByTestId('slot-menu-2')
    expect(within(menu).getByText('上传本地图片')).toBeInTheDocument()
    expect(within(menu).getByText('用第 2 张原图生成')).toBeInTheDocument()

    // File input enforces jpeg/png accept attribute (platform-neutral)
    const fileInput = screen.getByTestId(`slot-file-input-${item.id}`) as HTMLInputElement
    expect(fileInput.accept).toBe('image/jpeg,image/png')

    // Click "上传本地图片" then select a 3:4 image file
    fireEvent.click(screen.getByTestId('slot-menu-upload-2'))
    const file = new File([new Uint8Array([1, 2, 3])], 'local_3x4.jpg', { type: 'image/jpeg' })
    fireEvent.change(fileInput, { target: { files: [file] } })

    // Progress indicator appears while uploading
    await waitFor(() => {
      expect(uploadSpy).toHaveBeenCalledTimes(1)
      expect(uploadSpy).toHaveBeenCalledWith(
        'tb-store-1',
        'widget-006',
        2,
        file,
        expect.objectContaining({ onProgress: expect.any(Function) }),
      )
      expect(screen.getByTestId('slot-34-2-progress')).toHaveTextContent('上传中 45%')
    })

    // Resolve upload -> slot #2 turns into candidate in-place with resolution & upload badge
    resolveUpload(uploadedCand)

    await waitFor(() => {
      const slot2Container = screen.getByTestId('slot-34-2')
      expect(slot2Container).toHaveAttribute('data-slot-state', 'candidate')
      expect(screen.getByTestId('slot-34-2-img')).toBeInTheDocument()
      expect(screen.getByTestId('slot-34-2-method')).toHaveTextContent('上传')
      expect(screen.getByTestId('slot-34-2-resolution')).toHaveTextContent('900×1200')
      expect(screen.getByTestId('item-status-badge')).toHaveTextContent('待人工看图')
    })

    // Inline preview URL includes ?attachment=false so nosniff serves inline image
    const img = within(screen.getByTestId('slot-34-2-img')).getByRole('img') as HTMLImageElement
    expect(img.getAttribute('src')).toContain('attachment=false')
  })

  it('uses a gallery asset ID for the open 3:4 slot and preserves the other portrait and square candidates', async () => {
    const first = makeUploadedCandidate(1, { human_review: { decision: 'approve' } })
    const square = makeUploadedCandidate(3, { candidate_id: 'square-3', target_aspect: '1:1' })
    const item = makeItem({ candidates: [first, square], latest_candidate: first })
    const assetId = 'main34:fixture'
    const base = '/api/stores/tb-store-1/main-3-4/items/widget-006'
    const thumbnailUrl = `${base}/library/main34%3Afixture/thumbnail`
    const requests: Array<{ url: string; method?: string; body?: BodyInit | null }> = []
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      requests.push({ url, method: init?.method, body: init?.body })
      if (url === `${base}/library?offset=0`) return Response.json({ total: 1, offset: 0, limit: 24, items: [{
        id: assetId, title: '店内成图', name: 'example.png', item_id: item.item_id,
        source: 'main34', width: 900, height: 1200, size_bytes: 9000,
        thumbnail_url: thumbnailUrl,
      }] })
      if (url === `${base}/slots/3/from-library`) return Response.json(makeUploadedCandidate(3))
      throw new Error(`Unexpected request ${url}`)
    })
    renderRow(item)

    fireEvent.click(screen.getByTestId('slot-34-3-trigger'))
    fireEvent.click(screen.getByRole('menuitem', { name: '从图库选成图' }))
    const dialog = screen.getByRole('dialog', { name: '从图库选择第 #3 格成图' })
    expect(await within(dialog).findByRole('img', { name: 'example.png' })).toHaveAttribute('src', thumbnailUrl)
    expect(within(dialog).getByText('本商品')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    fireEvent.click(within(dialog).getByRole('button', { name: '使用 example.png' }))

    await waitFor(() => expect(screen.getByTestId('slot-34-3')).toHaveAttribute('data-slot-state', 'candidate'))
    expect(requests).toHaveLength(2)
    expect(requests[1]).toEqual({ url: `${base}/slots/3/from-library`, method: 'POST', body: JSON.stringify({ image_id: assetId }) })
    expect(screen.getByTestId('slot-34-1')).toHaveTextContent('已确认')
    fireEvent.click(screen.getByTestId('slot-11-stale-3'))
    expect(within(screen.getByTestId('slot-11-menu-3')).getByRole('img')).toHaveAttribute('src', square.download_url)
    expect(screen.queryByRole('menuitem', { name: '从图库选成图' })).not.toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })
    fireEvent.click(screen.getByTestId('slot-34-3-edit'))
    expect(screen.getByRole('menuitem', { name: '从图库选成图' })).toBeEnabled()
  })

  it('local precheck intercepts non-3:4 image BEFORE upload with two explicit choices (cancel vs confirm upload) and displays server rejection inline on the slot', async () => {
    const item = makeItem()
    const uploadSpy = vi
      .spyOn(main34Api, 'uploadSlotImage')
      .mockRejectedValue(
        new Error('图片比例不是 3:4（wrong_aspect_ratio：实测 1000×1000，要求 3:4）'),
      )

    const badPrecheck = vi.fn(async (): Promise<LocalPrecheckResult> => ({
      ok: false,
      width: 1000,
      height: 1000,
      sizeBytes: 220_000,
      issues: [{ code: 'aspect', params: { width: 1000, height: 1000, ratio: '1.00' } }],
    }))

    renderRow(item, { precheckFile: badPrecheck })

    const fileInput = screen.getByTestId(`slot-file-input-${item.id}`)
    const badFile = new File([new Uint8Array([9, 9])], 'square.jpg', { type: 'image/jpeg' })

    // 1. Choose "取消" -> must NEVER call uploadSlotImage
    fireEvent.click(screen.getByTestId('slot-34-1-trigger'))
    fireEvent.click(screen.getByTestId('slot-menu-upload-1'))
    fireEvent.change(fileInput, { target: { files: [badFile] } })

    const dialog = await screen.findByTestId('upload-precheck-dialog')
    expect(dialog).toHaveTextContent('1000×1000')
    expect(within(dialog).getByTestId('precheck-confirm-upload-btn')).toHaveTextContent(
      '仍然上传（我确认）',
    )
    expect(within(dialog).getByTestId('precheck-cancel-btn')).toHaveTextContent('取消')
    expect(uploadSpy).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('precheck-cancel-btn'))
    expect(screen.queryByTestId('upload-precheck-dialog')).toBeNull()
    expect(uploadSpy).not.toHaveBeenCalled()

    // 2. Choose "仍然上传（我确认）" -> sends file to server, and backend 400 detail renders ON THE SLOT
    fireEvent.click(screen.getByTestId('slot-34-1-trigger'))
    fireEvent.click(screen.getByTestId('slot-menu-upload-1'))
    fireEvent.change(fileInput, { target: { files: [badFile] } })

    await screen.findByTestId('upload-precheck-dialog')
    fireEvent.click(screen.getByTestId('precheck-confirm-upload-btn'))

    await waitFor(() => {
      expect(uploadSpy).toHaveBeenCalledTimes(1)
      expect(screen.getByTestId('slot-34-1-error')).toHaveTextContent('1000×1000')
    })
  })

  it('candidate slot menu supports confirm -> reveals writeback button (never auto-writeback), plus withdraw slot', async () => {
    const cand = makeUploadedCandidate(1)
    const item = makeItem({
      status: 'pending_human_review',
      latest_candidate: cand,
      candidates: [cand],
    })

    const approvedItem: Main34Item = {
      ...item,
      status: 'pending_writeback',
      latest_candidate: { ...cand, human_review: { decision: 'approve' } },
      candidates: [{ ...cand, human_review: { decision: 'approve' } }],
    }
    const reviewSpy = vi.spyOn(main34Api, 'submitHumanReview').mockResolvedValue(approvedItem)
    const writebackSpy = vi.spyOn(main34Api, 'writeback')

    renderRow(item)

    // Open slot #1 action menu through its own "改图" button (the image itself opens the lightbox)
    fireEvent.click(screen.getByTestId('slot-34-1-edit'))
    const menu = screen.getByTestId('slot-menu-1')
    expect(within(menu).getByText('看大图')).toBeInTheDocument()
    expect(within(menu).getByText('换一张')).toBeInTheDocument()
    expect(within(menu).getByText('撤掉这一格')).toBeInTheDocument()
    expect(within(menu).getByText('确认这张')).toBeInTheDocument()
    expect(within(menu).getByText('退回重做')).toBeInTheDocument()
    expect(within(menu).getByText('重做这一格')).toBeInTheDocument()

    // Click "确认这张" -> moves to pending_writeback and reveals "补到千牛（落位）"
    fireEvent.click(screen.getByTestId('slot-action-approve-1'))

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenCalledWith('tb-store-1', 'widget-006', {
        decision: 'approve',
        candidate_id: 'cand-slot-1',
        candidate_ids: ['cand-slot-1'],
      })
      expect(screen.getByTestId('action-writeback-btn')).toHaveTextContent('补到千牛')
    })
    expect(writebackSpy).not.toHaveBeenCalled()

    // Now test withdraw slot on the same row
    const withdrawnItem = makeItem({ status: 'missing_3_4', candidates: [], latest_candidate: null })
    const withdrawSpy = vi
      .spyOn(main34Api, 'withdrawSlotCandidate')
      .mockResolvedValue(withdrawnItem)

    fireEvent.click(screen.getByTestId('slot-34-1-edit'))
    fireEvent.click(screen.getByTestId('slot-action-withdraw-1'))

    await waitFor(() => {
      expect(withdrawSpy).toHaveBeenCalledWith('tb-store-1', 'widget-006', 1)
      expect(screen.getByTestId('slot-34-1')).toHaveAttribute('data-slot-state', 'empty')
    })
  })

  it('drag-and-drop highlights target slot, uploads single file to exact slot, and fills sequential empty slots for multi-file drop with explicit summary', async () => {
    // Pre-fill slot #4 so multi-file drop starting at #2 must fill #2, #3, #5 (skipping #4)
    const cand4 = makeUploadedCandidate(4)
    const item = makeItem({
      status: 'pending_human_review',
      latest_candidate: cand4,
      candidates: [cand4],
    })

    const uploadSpy = vi
      .spyOn(main34Api, 'uploadSlotImage')
      .mockImplementation(async (_sid, _iid, slotIdx) => makeUploadedCandidate(slotIdx))

    const okPrecheck = vi.fn(async (): Promise<LocalPrecheckResult> => ({
      ok: true,
      width: 900,
      height: 1200,
      sizeBytes: 150_000,
      issues: [],
    }))

    renderRow(item, { precheckFile: okPrecheck })

    const slot2 = screen.getByTestId('slot-34-2')
    fireEvent.dragEnter(slot2)
    expect(slot2).toHaveAttribute('data-drag-over', 'true')

    const f1 = new File([new Uint8Array([1])], 'a.jpg', { type: 'image/jpeg' })
    const f2 = new File([new Uint8Array([2])], 'b.jpg', { type: 'image/jpeg' })
    const f3 = new File([new Uint8Array([3])], 'c.jpg', { type: 'image/jpeg' })

    fireEvent.drop(slot2, { dataTransfer: { files: [f1, f2, f3] } })

    await waitFor(() => {
      expect(uploadSpy).toHaveBeenCalledTimes(3)
    })
    expect(uploadSpy.mock.calls.map(c => c[2])).toEqual([2, 3, 5])
    expect(screen.getByTestId('slot-drop-summary')).toHaveTextContent('#2、#3、#5')
  })

  it('prevents duplicate clicks while a slot action is in flight', async () => {
    const item = makeItem()
    let resolveRetry!: () => void
    const retrySlotSpy = vi.fn(
      () =>
        new Promise<void>(resolve => {
          resolveRetry = resolve
        }),
    )

    render(
      wrap(
        <SlotStrip
          variant="3-4"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onRetrySlot={retrySlotSpy}
          onUploadSlot={vi.fn()}
        />,
      ),
    )

    fireEvent.click(screen.getByTestId('slot-34-1-trigger'))
    const genMenuItem = screen.getByTestId('slot-menu-generate-1')
    fireEvent.click(genMenuItem)
    // Trigger button becomes disabled/busy immediately; clicking again cannot re-open or re-fire
    const trigger = screen.getByTestId('slot-34-1-trigger')
    expect(trigger).toBeDisabled()
    expect(trigger).toHaveAttribute('aria-busy', 'true')
    fireEvent.click(trigger)
    expect(retrySlotSpy).toHaveBeenCalledTimes(1)

    resolveRetry()
    await waitFor(() => {
      expect(trigger).not.toBeDisabled()
    })
  })

  it('falls back cleanly to candidates by slot_index when old backend omits slot_states, and precheck catches >20MB locally', async () => {
    const legacyCand = makeUploadedCandidate(3, { slot_index: undefined })
    const legacyItem = makeItem({
      slot_states: undefined,
      candidates: [legacyCand],
      latest_candidate: legacyCand,
      status: 'pending_human_review',
    })

    const resolved = resolveItemSlots(legacyItem)
    expect(resolved[2].state).toBe('candidate')
    expect(resolved[2].candidate?.candidate_id).toBe('cand-slot-3')
    expect(resolved[0].state).toBe('empty')

    // Local precheck catches >20MB, non-3:4 aspect, and <750x1000 via createImageBitmap
    const origBitmap = globalThis.createImageBitmap
    const closeSpy = vi.fn()
    try {
      globalThis.createImageBitmap = vi.fn(async (src: ImageBitmapSource) => {
        const name = (src as File).name
        if (name === 'small.jpg') return { width: 600, height: 800, close: closeSpy } as unknown as ImageBitmap
        if (name === 'square.jpg') return { width: 1000, height: 1000, close: closeSpy } as unknown as ImageBitmap
        return { width: 900, height: 1200, close: closeSpy } as unknown as ImageBitmap
      }) as typeof globalThis.createImageBitmap

      const huge = new File([new Uint8Array(10)], 'huge.jpg', { type: 'image/jpeg' })
      Object.defineProperty(huge, 'size', { value: MAX_SLOT_UPLOAD_BYTES + 1024 })
      const resHuge = await precheckImageFile(huge)
      expect(resHuge.ok).toBe(false)
      expect(resHuge.issues.some(i => i.code === 'size')).toBe(true)

      const resSmall = await precheckImageFile(new File([new Uint8Array(10)], 'small.jpg', { type: 'image/jpeg' }))
      expect(resSmall.ok).toBe(false)
      expect(resSmall.issues.some(i => i.code === 'dimensions')).toBe(true)

      const resSquare = await precheckImageFile(new File([new Uint8Array(10)], 'square.jpg', { type: 'image/jpeg' }))
      expect(resSquare.ok).toBe(false)
      expect(resSquare.issues.some(i => i.code === 'aspect')).toBe(true)

      const resGood = await precheckImageFile(new File([new Uint8Array(10)], 'good.jpg', { type: 'image/jpeg' }))
      expect(resGood.ok).toBe(true)
      expect(closeSpy).toHaveBeenCalled()
    } finally {
      globalThis.createImageBitmap = origBitmap
    }

    // English locale check for menu labels
    renderRow(makeItem(), { lng: 'en' })
    fireEvent.click(screen.getByTestId('slot-34-1-trigger'))
    expect(screen.getByText('Upload Local Image')).toBeInTheDocument()
    expect(screen.getByText('Generate from Original #1')).toBeInTheDocument()
  })

  it('uploads a missing 1:1 slot with chosen references without removing its 3:4 candidate', async () => {
    const portrait = makeUploadedCandidate(5, { candidate_id: 'portrait-5' })
    const item = makeItem({
      source_images: [
        'https://example.com/orig1.jpg',
        'https://example.com/orig2.jpg',
        'https://example.com/orig3.jpg',
        'https://example.com/orig4.jpg',
      ],
      candidates: [portrait],
      latest_candidate: portrait,
    })
    const square = makeUploadedCandidate(5, {
      candidate_id: 'square-5',
      target_aspect: '1:1',
      width: 1440,
      height: 1440,
    })
    const uploadSpy = vi.spyOn(main34Api, 'uploadSlotImage').mockResolvedValue(square)
    const onItemUpdated = vi.fn()
    render(
      wrap(
        <table><tbody><WorkbenchRow
          item={item}
          storeId={item.store_id}
          isChecked={false}
          onToggleSelect={vi.fn()}
          actionLoading={false}
          onGenerateOrRetry={vi.fn()}
          onRetrySlot={vi.fn()}
          onResetItem={vi.fn()}
          onViewReason={vi.fn()}
          onOpenReview={vi.fn()}
          onOpenLightbox={vi.fn()}
          onWriteback={vi.fn()}
          onReadback={vi.fn()}
          onViewEvidence={vi.fn()}
          onItemUpdated={onItemUpdated}
          precheckFile={async () => ({
            ok: true,
            width: 1440,
            height: 1440,
            sizeBytes: 180_000,
            issues: [],
          })}
        /></tbody></table>,
      ),
    )

    fireEvent.click(screen.getByTestId('slot-11-5-trigger'))
    fireEvent.click(screen.getByTestId('slot-11-ref-3'))
    fireEvent.click(screen.getByTestId('slot-11-upload-5'))
    fireEvent.change(screen.getByTestId(`slot-file-input-square-${item.id}`), {
      target: { files: [new File([new Uint8Array([1])], 'square.jpg', { type: 'image/jpeg' })] },
    })

    await waitFor(() => expect(uploadSpy).toHaveBeenCalled())
    expect(uploadSpy.mock.calls[0][4]).toMatchObject({
      targetAspect: '1:1',
      referenceSlots: [1, 2, 4],
    })
    const updated = onItemUpdated.mock.calls.at(-1)?.[0] as Main34Item
    const slot = resolveItemSlots(updated)[4]
    expect(slot.candidate?.candidate_id).toBe('portrait-5')
    expect(slot.squareCandidate?.candidate_id).toBe('square-5')
  })

  it('explains square upload requirements and keeps the server error on that slot', async () => {
    const item = makeItem({ source_images: ['https://example.com/orig1.jpg'] })
    const upload = vi.spyOn(main34Api, 'uploadSlotImage').mockRejectedValue(
      new Error('服务端拒绝了这张方图'),
    )
    renderRow(item, {
      precheckFile: async (): Promise<LocalPrecheckResult> => ({
        ok: false,
        width: 600,
        height: 800,
        sizeBytes: 1000,
        issues: [
          { code: 'aspect', params: { width: 600, height: 800, ratio: '0.75' } },
          { code: 'dimensions', params: { width: 600, height: 800 } },
        ],
      }),
    })

    fireEvent.click(screen.getByTestId('slot-11-2-trigger'))
    fireEvent.click(screen.getByTestId('slot-11-upload-2'))
    fireEvent.change(screen.getByTestId(`slot-file-input-square-${item.id}`), {
      target: { files: [new File(['demo'], 'portrait.jpg', { type: 'image/jpeg' })] },
    })

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('要求 1:1')
    expect(dialog).toHaveTextContent('750×750')
    expect(upload).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByTestId('precheck-confirm-upload-btn'))
    expect(await screen.findByRole('alert')).toHaveTextContent('服务端拒绝了这张方图')
    expect(screen.getByTestId('slot-11-2')).toHaveAttribute('data-slot-state', 'empty')
  })

  it('P1-1: confirming slot #1 in HumanReviewModal sends slot #1 candidate_id, NOT latest_candidate (last slot)', async () => {
    const store = makeStore({ id: 'tb-store-1', name: 'TB Multi', platforms: ['taobao'] })
    const cand1 = makeUploadedCandidate(1, { candidate_id: 'cand-slot-1' })
    const cand2 = makeUploadedCandidate(2, { candidate_id: 'cand-slot-2' })
    const multiItem = makeItem({
      status: 'pending_human_review',
      // Intentionally set latest_candidate to slot #2 (the last uploaded slot)
      latest_candidate: cand2,
      candidates: [cand1, cand2],
    })

    const listResp: WorkbenchListResponse = {
      store_id: 'tb-store-1',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { missing_3_4: 0, pending_human_review: 1, pending_writeback: 0 },
      items: [multiItem],
    }

    vi.spyOn(main34Api, 'getItems').mockResolvedValue(listResp)
    const reviewSpy = vi.spyOn(main34Api, 'submitHumanReview').mockResolvedValue({
      ...multiItem,
      candidates: [{ ...cand1, human_review: { decision: 'approve' } }, cand2],
    })

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => {
      expect(screen.getByTestId('action-review-btn')).toBeInTheDocument()
    })

    // P2-3 check: user-uploaded pending_human_review row shows "用户上传", NOT "AI：需要人工检查"
    expect(screen.getByText('用户上传')).toBeInTheDocument()
    expect(screen.queryByText('AI：需要人工检查')).toBeNull()

    // Open review modal, select slot #1 tab explicitly, click that slot's own confirm button
    fireEvent.click(screen.getByTestId('action-review-btn'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByTestId('review-slot-tab-1'))
    fireEvent.click(within(dialog).getByTestId('slot-approve-btn'))

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenCalledTimes(1)
    })
    expect(reviewSpy).toHaveBeenCalledWith(
      'tb-store-1',
      'widget-006',
      expect.objectContaining({
        decision: 'approve',
        candidate_id: 'cand-slot-1',
        candidate_ids: ['cand-slot-1'],
      }),
    )
    // Never the last-uploaded slot's candidate.
    const sent = reviewSpy.mock.calls[0][2] as { candidate_ids?: string[]; candidate_id?: string }
    expect(sent.candidate_ids).not.toContain('cand-slot-2')
    expect(sent.candidate_id).not.toBe('cand-slot-2')
  })

  it('P2-1: uploading a slot refreshes top stat cards immediately via onItemUpdated + loadData', async () => {
    const store = makeStore({ id: 'tb-store-1', name: 'TB Stats', platforms: ['taobao'] })
    const initialItem = makeItem({ status: 'missing_3_4' })
    const uploadedCand = makeUploadedCandidate(1)
    const afterUploadItem = makeItem({
      status: 'pending_human_review',
      latest_candidate: uploadedCand,
      candidates: [uploadedCand],
    })

    let serverResp: WorkbenchListResponse = {
      store_id: 'tb-store-1',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { missing_3_4: 1, pending_human_review: 0, pending_writeback: 0 },
      items: [initialItem],
    }

    const getItemsSpy = vi
      .spyOn(main34Api, 'getItems')
      .mockImplementation(async () => serverResp)
    vi.spyOn(main34Api, 'uploadSlotImage').mockImplementation(async () => {
      serverResp = {
        ...serverResp,
        counts: { missing_3_4: 0, pending_human_review: 1, pending_writeback: 0 },
        items: [afterUploadItem],
      }
      return uploadedCand
    })

    const origBitmap = globalThis.createImageBitmap
    globalThis.createImageBitmap = vi.fn(async () => ({
      width: 900,
      height: 1200,
      close: vi.fn(),
    })) as typeof globalThis.createImageBitmap

    try {
      render(wrap(<MainImageWorkbench store={store} />))
      await waitFor(() => {
        expect(screen.getByTestId('stat-card-missing_3_4')).toHaveTextContent('1')
        expect(screen.getByTestId('stat-card-pending_human_review')).toHaveTextContent('0')
      })

      fireEvent.click(screen.getByTestId('slot-34-1-trigger'))
      fireEvent.click(screen.getByTestId('slot-menu-upload-1'))
      const fileInput = screen.getByTestId(`slot-file-input-${initialItem.id}`)
      const file = new File([new Uint8Array([1, 2, 3])], 'good.jpg', { type: 'image/jpeg' })
      fireEvent.change(fileInput, { target: { files: [file] } })

      await waitFor(() => {
        expect(screen.getByTestId('stat-card-missing_3_4')).toHaveTextContent('0')
        expect(screen.getByTestId('stat-card-pending_human_review')).toHaveTextContent('1')
        expect(getItemsSpy).toHaveBeenCalledTimes(2)
      })
    } finally {
      globalThis.createImageBitmap = origBitmap
    }
  })
})

describe('WorkbenchRow readback_checking recovery', () => {
  it('offers a re-readback button that calls onReadback so the item is not stuck', () => {
    const onReadback = vi.fn()
    const item = makeItem({ status: 'readback_checking' })
    render(
      wrap(
        <table>
          <tbody>
            <WorkbenchRow
              item={item}
              storeId={item.store_id}
              isChecked={false}
              onToggleSelect={vi.fn()}
              actionLoading={false}
              onGenerateOrRetry={vi.fn()}
              onRetrySlot={vi.fn()}
              onResetItem={vi.fn()}
              onViewReason={vi.fn()}
              onOpenReview={vi.fn()}
              onOpenLightbox={vi.fn()}
              onWriteback={vi.fn()}
              onReadback={onReadback}
              onViewEvidence={vi.fn()}
            />
          </tbody>
        </table>,
      ),
    )
    fireEvent.click(screen.getByTestId('action-readback-checking-btn'))
    expect(onReadback).toHaveBeenCalledTimes(1)
    expect(onReadback.mock.calls[0][0].id).toBe(item.id)
  })
})
