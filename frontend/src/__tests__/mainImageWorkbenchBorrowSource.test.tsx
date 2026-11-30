import type { ReactElement } from 'react'
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { SlotStrip } from '../components/mainImageWorkbench/SlotStrip'
import { resolveItemSlots } from '../components/mainImageWorkbench/statusConfig'
import { ImageLightboxModal } from '../components/mainImageWorkbench/ImageLightboxModal'
import type { CandidateOut, Main34Item } from '../types'

const testI18n = i18n.createInstance()
testI18n.use(initReactI18next).init({
  resources: {
    zh: { translation: zhTranslation },
    en: { translation: enTranslation },
  },
  lng: 'zh',
  fallbackLng: 'zh',
  interpolation: { escapeValue: false },
})

function wrap(ui: ReactElement) {
  return <I18nextProvider i18n={testI18n}>{ui}</I18nextProvider>
}

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'row-borrow-1',
    store_id: 'store-example',
    item_id: '100000000123',
    title: '无原图测试款',
    source_images: [],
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

/** Four 1:1 sources, slots 1-4 already on Qianniu, slot 5 has no source. */
function itemWithSourcelessSlot5() {
  return makeItem({
    source_images: [1, 2, 3, 4].map(
      n => `https://example.com/source-${n}.jpg`,
    ),
    slot_states: [
      { slot_index: 1, qianniu_image_url: 'https://example.com/q1.jpg', candidate: null, state: 'filled_on_qianniu' },
      { slot_index: 2, qianniu_image_url: 'https://example.com/q2.jpg', candidate: null, state: 'filled_on_qianniu' },
      { slot_index: 3, qianniu_image_url: 'https://example.com/q3.jpg', candidate: null, state: 'filled_on_qianniu' },
      { slot_index: 4, qianniu_image_url: 'https://example.com/q4.jpg', candidate: null, state: 'filled_on_qianniu' },
      { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
    ],
  })
}

function itemWithBorrowedCandidate(lastSource: string | null, ref = 'https://example.com/source-2.jpg') {
  const item = itemWithSourcelessSlot5()
  const candidate: CandidateOut = {
    candidate_id: 'cand-borrowed-5', item_id: item.item_id, task_id: null,
    image_path: '1_example_5_ai.jpg', slot_index: 5, prompt_version: 'v1',
    model: 'fixture', reference_images: [ref], ai_review: null,
    human_review: { decision: 'reject', note: '重做构图' },
    download_url: '/api/example/candidates/cand-borrowed-5/download', created_at: item.created_at,
  }
  item.status = 'human_rejected'
  item.slot_states = item.slot_states!.map(s => s.slot_index === 5
    ? { ...s, candidate, state: 'candidate', source_image_url: lastSource }
    : s)
  return item
}

function renderStrip(item: Main34Item, variant: '1-1' | '3-4', generate = vi.fn()) {
  return render(wrap(<SlotStrip variant={variant} item={item} slots={resolveItemSlots(item)}
    onOpenLightbox={vi.fn()} onRetrySlot={generate} onGenerateSlot={generate} onUploadSlot={vi.fn()} />))
}

describe('Main 3:4 borrow-a-source slot 5', () => {
  it('never displays a borrowed reference in the unfilled 1:1 position', () => {
    const item = itemWithBorrowedCandidate('https://example.com/source-2.jpg')
    renderStrip(item, '1-1')
    expect(screen.getByTestId('slot-11-5')).toHaveAttribute('data-slot-state', 'empty')
    expect(screen.queryByTestId('slot-11-5-img')).not.toBeInTheDocument()
    expect(screen.getByTestId('slot-11-2').querySelector('img')).toHaveAttribute('src', 'https://example.com/source-2.jpg')
  })

  it('permits a scoped redo when the saved reference is still in the same item, even without the convenience URL', async () => {
    const item = itemWithBorrowedCandidate(null, '//example.com/source-2.jpg')
    const generate = vi.fn()
    renderStrip(item, '3-4', generate)
    fireEvent.click(screen.getByTestId('slot-34-5-edit'))
    const redo = screen.getByRole('menuitem', { name: '重做这一格' })
    expect(redo).toBeEnabled()
    fireEvent.click(redo)
    await waitFor(() => expect(generate.mock.calls).toEqual([[item, 5]]))
  })

  it('cannot redo from a stale reference that no longer belongs to this item', () => {
    const gone = 'https://example.com/removed.jpg'
    renderStrip(itemWithBorrowedCandidate(gone, gone), '3-4')
    fireEvent.click(screen.getByTestId('slot-34-5-edit'))
    expect(screen.getByRole('menuitem', { name: '重做这一格' })).toBeDisabled()
    expect(screen.getByTestId('retry-slot-btn-5')).toBeDisabled()
  })

  it('identifies the actual borrowed source in the comparison view', () => {
    const item = itemWithBorrowedCandidate(null)
    render(wrap(<ImageLightboxModal item={item} initialSlotIndex={5} onClose={vi.fn()} />))
    const reference = screen.getByRole('img', { name: /参考图.*2/ })
    expect(reference).toHaveAttribute('src', 'https://example.com/source-2.jpg')
  })

  it('offers a reference picker instead of a disabled button on a slot with no source', () => {
    const item = itemWithSourcelessSlot5()
    render(
      wrap(
        <SlotStrip
          variant="3-4"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onGenerateSlot={vi.fn()}
          onUploadSlot={vi.fn()}
        />,
      ),
    )
    fireEvent.click(screen.getByTestId('slot-34-5-trigger'))

    // The plain button would be disabled (no sourceUrl); the borrow entry
    // must exist instead and must not be disabled for that reason.
    const borrow = screen.getByTestId('slot-menu-borrow-5')
    expect(borrow).toBeInTheDocument()
    expect(borrow).not.toBeDisabled()
  })

  it('sends the picked reference slot when the seller chooses one', async () => {
    const item = itemWithSourcelessSlot5()
    const generate = vi.fn()
    render(
      wrap(
        <SlotStrip
          variant="3-4"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onGenerateSlot={generate}
          onUploadSlot={vi.fn()}
        />,
      ),
    )
    fireEvent.click(screen.getByTestId('slot-34-5-trigger'))
    fireEvent.change(screen.getByTestId('slot-menu-borrow-select-5'), {
      target: { value: '2' },
    })
    fireEvent.click(screen.getByTestId('slot-menu-borrow-5'))

    await waitFor(() => expect(generate).toHaveBeenCalledTimes(1))
    expect(generate).toHaveBeenCalledWith(item, 5, { borrowSourceSlot: 2 })
  })

  it('keeps the ordinary generate button usable on a slot that has its own source', async () => {
    // A slot with an image gets the image menu (view/replace/withdraw/…);
    // its "generate from this source" entry lives in the empty-slot menu.
    // Point the assertion at a slot that is empty but does have a source.
    const item = makeItem({
      source_images: [1, 2, 3, 4, 5].map(
        n => `https://example.com/source-${n}.jpg`,
      ),
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: null, state: 'empty' },
      ],
    })
    const generate = vi.fn()
    render(
      wrap(
        <SlotStrip
          variant="3-4"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onGenerateSlot={generate}
          onUploadSlot={vi.fn()}
        />,
      ),
    )
    fireEvent.click(screen.getByTestId('slot-34-1-trigger'))
    const gen = await screen.findByTestId('slot-menu-generate-1')
    expect(gen).not.toBeDisabled()
    fireEvent.click(gen)
    await waitFor(() => expect(generate).toHaveBeenCalledWith(item, 1))
  })

  it('allows generating a missing 1:1 slot 5 using multiple preceding 1:1 references', async () => {
    const item = itemWithSourcelessSlot5()
    const generate = vi.fn()
    renderStrip(item, '1-1', generate)
    const trigger = screen.getByTestId('slot-11-5-trigger')
    expect(trigger).toBeEnabled()
    fireEvent.click(trigger)
    // All 4 preceding 1:1 slots are checked by default; uncheck #2 to verify selection works.
    fireEvent.click(screen.getByTestId('slot-11-ref-2'))
    fireEvent.click(screen.getByTestId('slot-11-generate-5'))
    await waitFor(() =>
      expect(generate).toHaveBeenCalledWith(item, 5, {
        referenceSlots: [1, 3, 4],
        targetAspect: '1:1',
      }),
    )
  })

  it('keeps a superseded square candidate visible after the seller fills its slot', async () => {
    const item = itemWithBorrowedCandidate(null)
    const live = 'https://example.com/shop-square-5.jpg'
    item.source_images.push(live)
    const slot = item.slot_states![4]
    slot.square_candidate = { ...slot.candidate!, target_aspect: '1:1' }
    slot.candidate = null
    const withdraw = vi.fn()
    render(wrap(<SlotStrip variant="1-1" item={item} slots={resolveItemSlots(item)}
      onOpenLightbox={vi.fn()} onWithdrawSlot={withdraw} onApproveSlot={vi.fn()}
      onGenerateSlot={vi.fn()} />))
    expect(screen.getByTestId('slot-11-5-img').querySelector('img')).toHaveAttribute('src', live)
    fireEvent.click(screen.getByTestId('slot-11-stale-5'))
    expect(screen.getByText('千牛已有方图，候选仅供查看')).toBeInTheDocument()
    expect(screen.queryByTestId('slot-11-approve-5')).not.toBeInTheDocument()
    expect(screen.queryByTestId('slot-11-generate-5')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('slot-11-withdraw-5'))
    await waitFor(() => expect(withdraw).toHaveBeenCalledWith(item, 5, '1:1'))
  })

  it('allows multi-reference 3:4 generation on a sourceless slot', async () => {
    const item = itemWithSourcelessSlot5()
    const generate = vi.fn()
    render(
      wrap(
        <SlotStrip
          variant="3-4"
          item={item}
          slots={resolveItemSlots(item)}
          onOpenLightbox={vi.fn()}
          onGenerateSlot={generate}
          onUploadSlot={vi.fn()}
        />,
      ),
    )
    fireEvent.click(screen.getByTestId('slot-34-5-trigger'))
    fireEvent.click(screen.getByTestId('slot-menu-multiref-5'))
    await waitFor(() =>
      expect(generate).toHaveBeenCalledWith(item, 5, {
        referenceSlots: [1, 2, 3, 4],
        targetAspect: '3:4',
      }),
    )
  })
})
