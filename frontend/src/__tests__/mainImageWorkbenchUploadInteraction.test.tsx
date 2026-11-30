import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { main34Api } from '../api'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { WorkbenchRow } from '../components/mainImageWorkbench/WorkbenchRow'
import { makeStore } from '../test/factories'
import type { LocalPrecheckResult } from '../components/mainImageWorkbench/slotUploadHelpers'
import type { CandidateOut, Main34Item, WorkbenchListResponse } from '../types'

function wrap(ui: ReactElement) {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({
    resources: {
      zh: { translation: zhTranslation },
      en: { translation: enTranslation },
    },
    lng: 'zh',
    fallbackLng: 'zh',
    interpolation: { escapeValue: false },
  })
  return <I18nextProvider i18n={inst}>{ui}</I18nextProvider>
}

function makeItem(overrides: Partial<Main34Item> = {}): Main34Item {
  const now = new Date().toISOString()
  return {
    id: 'row-interact-1',
    store_id: 'tb-store-1',
    item_id: 'widget-006',
    title: 'acme 演示商品',
    source_images: [1, 2, 3, 4, 5].map(n => `https://example.com/orig${n}.jpg`),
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

function makeCandidate(slotIndex: number, overrides: Partial<CandidateOut> = {}): CandidateOut {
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
    reference_images: [],
    ai_review: null,
    human_review: null,
    download_url: `/api/stores/tb-store-1/main-3-4/candidates/cand-slot-${slotIndex}/download`,
    created_at: new Date().toISOString(),
    ...overrides,
  }
}

const okPrecheck = async (): Promise<LocalPrecheckResult> => ({
  ok: true,
  width: 900,
  height: 1200,
  sizeBytes: 150_000,
  issues: [],
})

function renderRow(
  item: Main34Item,
  opts: {
    onOpenLightbox?: (it: Main34Item, slotIdx: number) => void
    onItemUpdated?: (it: Main34Item) => void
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
            onGenerateOrRetry={vi.fn()}
            onRetrySlot={vi.fn()}
            onResetItem={vi.fn()}
            onViewReason={vi.fn()}
            onOpenReview={vi.fn()}
            onOpenLightbox={opts.onOpenLightbox ?? vi.fn()}
            onWriteback={vi.fn()}
            onReadback={vi.fn()}
            onViewEvidence={vi.fn()}
            onItemUpdated={opts.onItemUpdated}
            precheckFile={okPrecheck}
          />
        </tbody>
      </table>,
    ),
  )
}

describe('Main 3:4 slot interaction contract after M36 + M39 merge', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('clicking a filled slot image opens the lightbox and never the edit menu', () => {
    const cand = makeCandidate(1)
    const item = makeItem({
      status: 'pending_human_review',
      latest_candidate: cand,
      candidates: [cand],
    })
    const onOpenLightbox = vi.fn()
    renderRow(item, { onOpenLightbox })

    fireEvent.click(screen.getByTestId('slot-34-1-img'))

    expect(onOpenLightbox).toHaveBeenCalledTimes(1)
    expect(onOpenLightbox).toHaveBeenCalledWith(expect.objectContaining({ item_id: 'widget-006' }), 1)
    expect(screen.queryByTestId('slot-menu-1')).toBeNull()
  })

  it('the separate edit button is keyboard reachable: opens the menu, moves focus in, Escape returns focus', () => {
    const cand = makeCandidate(1)
    const item = makeItem({
      status: 'pending_human_review',
      latest_candidate: cand,
      candidates: [cand],
    })
    renderRow(item)

    const edit = screen.getByTestId('slot-34-1-edit')
    expect(edit.tagName).toBe('BUTTON')
    expect(edit).toHaveAttribute('aria-haspopup', 'menu')
    expect(edit).toHaveAttribute('aria-expanded', 'false')
    expect(edit).toHaveAttribute('aria-label', expect.stringContaining('第 1 格'))

    edit.focus()
    fireEvent.click(edit)

    const menu = screen.getByTestId('slot-menu-1')
    expect(edit).toHaveAttribute('aria-expanded', 'true')
    const firstItem = within(menu).getAllByRole('menuitem')[0]
    expect(document.activeElement).toBe(firstItem)

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByTestId('slot-menu-1')).toBeNull()
    expect(document.activeElement).toBe(edit)
  })

  it('aria-busy and disabled follow only the slot that is working, not its neighbours', async () => {
    const item = makeItem()
    let resolveUpload!: (c: CandidateOut) => void
    vi.spyOn(main34Api, 'uploadSlotImage').mockImplementation(
      () =>
        new Promise<CandidateOut>(resolve => {
          resolveUpload = resolve
        }),
    )
    renderRow(item)

    fireEvent.click(screen.getByTestId('slot-34-2-trigger'))
    fireEvent.click(screen.getByTestId('slot-menu-upload-2'))
    const input = screen.getByTestId(`slot-file-input-${item.id}`)
    fireEvent.change(input, {
      target: { files: [new File([new Uint8Array([1])], 'a.jpg', { type: 'image/jpeg' })] },
    })

    await waitFor(() => {
      expect(screen.getByTestId('slot-34-2-trigger')).toHaveAttribute('aria-busy', 'true')
    })
    expect(screen.getByTestId('slot-34-2-trigger')).toBeDisabled()
    expect(screen.getByTestId('slot-34-3-trigger')).toHaveAttribute('aria-busy', 'false')
    expect(screen.getByTestId('slot-34-3-trigger')).not.toBeDisabled()

    resolveUpload(makeCandidate(2))
    await waitFor(() => {
      expect(screen.getByTestId('slot-34-2')).toHaveAttribute('data-slot-state', 'candidate')
    })
    // A filled slot's image button is disabled while that slot is busy only.
    expect(screen.getByTestId('slot-34-2-img')).toHaveAttribute('aria-busy', 'false')
    expect(screen.getByTestId('slot-34-2-img')).not.toBeDisabled()
  })

  it('an old backend without slot_states still shows the uploaded candidate in its own slot and keeps earlier ones', async () => {
    const legacyCand = makeCandidate(3, { slot_index: undefined })
    const item = makeItem({
      slot_states: undefined,
      status: 'pending_human_review',
      candidates: [legacyCand],
      latest_candidate: legacyCand,
    })
    vi.spyOn(main34Api, 'uploadSlotImage').mockResolvedValue(makeCandidate(1))
    renderRow(item)

    expect(screen.getByTestId('slot-34-3')).toHaveAttribute('data-slot-state', 'candidate')
    expect(screen.getByTestId('slot-34-1')).toHaveAttribute('data-slot-state', 'empty')

    fireEvent.click(screen.getByTestId('slot-34-1-trigger'))
    fireEvent.click(screen.getByTestId('slot-menu-upload-1'))
    fireEvent.change(screen.getByTestId(`slot-file-input-${item.id}`), {
      target: { files: [new File([new Uint8Array([1])], 'a.jpg', { type: 'image/jpeg' })] },
    })

    await waitFor(() => {
      expect(screen.getByTestId('slot-34-1')).toHaveAttribute('data-slot-state', 'candidate')
    })
    expect(screen.getByTestId('slot-34-3')).toHaveAttribute('data-slot-state', 'candidate')
  })

  it('a multi-file drop keeps EVERY uploaded slot even when the uploads finish back to back', async () => {
    const item = makeItem()
    const onItemUpdated = vi.fn()
    vi.spyOn(main34Api, 'uploadSlotImage').mockImplementation(
      async (_sid, _iid, slotIdx) => makeCandidate(slotIdx),
    )
    renderRow(item, { onItemUpdated })

    const files = ['a', 'b', 'c'].map(
      name => new File([new Uint8Array([1])], `${name}.jpg`, { type: 'image/jpeg' }),
    )
    fireEvent.drop(screen.getByTestId('slot-34-1'), { dataTransfer: { files } })

    await waitFor(() => {
      for (const n of [1, 2, 3]) {
        expect(screen.getByTestId(`slot-34-${n}`)).toHaveAttribute('data-slot-state', 'candidate')
      }
    })
    const last = onItemUpdated.mock.calls.at(-1)?.[0] as Main34Item
    const slotsInLast = (last.slot_states ?? []).filter(s => s.state === 'candidate')
    expect(slotsInLast.map(s => s.slot_index)).toEqual([1, 2, 3])
  })

  it('confirming from the slot menu sends the candidate of THAT slot, not the latest candidate', async () => {
    const c1 = makeCandidate(1)
    const c2 = makeCandidate(2)
    const item = makeItem({
      status: 'pending_human_review',
      latest_candidate: c2,
      candidates: [c1, c2],
    })
    const reviewSpy = vi
      .spyOn(main34Api, 'submitHumanReview')
      .mockResolvedValue({ ...item, candidates: [{ ...c1, human_review: { decision: 'approve' } }, c2] })
    renderRow(item)

    fireEvent.click(screen.getByTestId('slot-34-1-edit'))
    fireEvent.click(screen.getByTestId('slot-action-approve-1'))

    await waitFor(() => {
      expect(reviewSpy).toHaveBeenCalledWith('tb-store-1', 'widget-006', {
        decision: 'approve',
        candidate_id: 'cand-slot-1',
        candidate_ids: ['cand-slot-1'],
      })
    })
  })

  it('opens the lightbox of the full workbench when a filled slot image is clicked', async () => {
    const store = makeStore({ id: 'tb-store-1', name: 'TB Lightbox', platforms: ['taobao'] })
    const cand = makeCandidate(1)
    const item = makeItem({
      status: 'pending_human_review',
      latest_candidate: cand,
      candidates: [cand],
    })
    const list: WorkbenchListResponse = {
      store_id: 'tb-store-1',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: new Date().toISOString(),
      counts: { pending_human_review: 1 },
      items: [item],
    }
    vi.spyOn(main34Api, 'getItems').mockResolvedValue(list)

    render(wrap(<MainImageWorkbench store={store} />))
    await waitFor(() => expect(screen.getByTestId('slot-34-1-img')).toBeInTheDocument())

    fireEvent.click(screen.getByTestId('slot-34-1-img'))
    expect(await screen.findByTestId('image-lightbox-modal')).toBeInTheDocument()
    expect(screen.queryByTestId('slot-menu-1')).toBeNull()
  })
})
