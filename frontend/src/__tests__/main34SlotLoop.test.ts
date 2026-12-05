import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { main34Api, runMain34GenerateAndReview, type Main34ReviewLoopEntry } from '../api'
import type { AIReviewResponse, CandidateOut, WorkbenchItemOut } from '../types'

function makeCandidate(id: string, slotIndex: number): CandidateOut {
  return {
    candidate_id: id,
    item_id: 'item-slot-1',
    task_id: null,
    image_path: `/tmp/${id}.jpg`,
    prompt_version: 'v1',
    model: '',
    reference_images: [`https://example.com/src_${slotIndex}.jpg`],
    ai_review: null,
    human_review: null,
    download_url: `/api/stores/s1/main-3-4/candidates/${id}/download`,
    created_at: new Date().toISOString(),
    slot_index: slotIndex,
    source_index: slotIndex,
  }
}

function makeItem(overrides: Partial<WorkbenchItemOut> = {}): WorkbenchItemOut {
  const now = new Date().toISOString()
  return {
    id: 'row-slot-1',
    store_id: 's1',
    item_id: 'item-slot-1',
    title: '女童纯棉家居服套装',
    source_images: [
      'https://example.com/src_1.jpg',
      'https://example.com/src_2.jpg',
      'https://example.com/src_3.jpg',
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

describe('main34Api & runMain34GenerateAndReview per-slot contract', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('reads reviews array per slot, merges slot verdicts onto item, updates reviewLoop entries, and resolves slot count', async () => {
    const initial = makeItem()
    const c1 = makeCandidate('c1', 1)
    const c2 = makeCandidate('c2', 2)
    const c3 = makeCandidate('c3', 3)
    const afterGenerate = makeItem({
      status: 'ai_reviewing',
      candidates: [c1, c2, c3],
      latest_candidate: c1,
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: c1, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: c2, state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: c3, state: 'candidate' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    const afterRetry = makeItem({
      status: 'ai_reviewing',
      auto_retry_count: 1,
      candidates: [c1, makeCandidate('c2-r1', 2), c3],
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: c1, state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: makeCandidate('c2-r1', 2), state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: c3, state: 'candidate' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    const finalItem = makeItem({
      status: 'pending_human_review',
      auto_retry_count: 1,
      candidates: [c1, makeCandidate('c2-r1', 2), c3],
      slot_states: afterRetry.slot_states,
    })

    vi.spyOn(main34Api, 'generate').mockResolvedValue(afterGenerate)
    const aiReviewSpy = vi.spyOn(main34Api, 'aiReview')
      .mockResolvedValueOnce({
        item: afterRetry,
        candidate: c2,
        review: { verdict: 'reject', reasons: ['text distorted'] },
        reviews: [
          {
            slot_index: 1,
            candidate_id: 'c1',
            verdict: 'pass',
            reasons: [],
            checks: [{ key: 'text_matches_original', passed: true }],
          },
          {
            slot_index: 2,
            candidate_id: 'c2',
            verdict: 'reject',
            reasons: ['text distorted'],
            checks: [{ key: 'text_matches_original', passed: false, reason: 'text distorted' }],
          },
          {
            slot_index: 3,
            candidate_id: 'c3',
            verdict: 'needs_human',
            reasons: ['vision_reviewer_unavailable'],
            checks: [{ key: 'no_prohibited_overlay', passed: null }],
          },
        ],
        auto_retry_eligible: true,
        auto_retried: true,
        parked: false,
      } satisfies AIReviewResponse)
      .mockResolvedValueOnce({
        item: finalItem,
        candidate: c1,
        review: { verdict: 'needs_human', reasons: [] },
        reviews: [
          { slot_index: 1, candidate_id: 'c1', verdict: 'pass', reasons: [], checks: [] },
          { slot_index: 2, candidate_id: 'c2-r1', verdict: 'pass', reasons: [], checks: [] },
          { slot_index: 3, candidate_id: 'c3', verdict: 'needs_human', reasons: ['vision_reviewer_unavailable'], checks: [] },
        ],
        auto_retry_eligible: true,
        auto_retried: false,
        parked: false,
      } satisfies AIReviewResponse)

    const updatedItems: WorkbenchItemOut[] = []
    const loopEntries: Array<Main34ReviewLoopEntry | null> = []
    const dispatchedCounts: Array<number | undefined> = []

    const outcome = await runMain34GenerateAndReview('s1', initial, {
      isActive: () => true,
      onItemUpdate: item => updatedItems.push(item),
      onDispatched: slotCount => dispatchedCounts.push(slotCount),
      onReviewLoopChange: (_id, entry) => loopEntries.push(entry),
    })

    expect(aiReviewSpy).toHaveBeenCalledTimes(2)
    expect(dispatchedCounts[0]).toBe(3)
    const retryingEntry = loopEntries.find(e => e?.phase === 'auto_retrying')
    expect(retryingEntry?.reason).toContain('#2')
    expect(retryingEntry?.reason).toContain('text distorted')
    expect(retryingEntry?.slotReviews).toHaveLength(3)

    const lastUpdated = updatedItems[updatedItems.length - 1]
    expect(lastUpdated.slot_states?.[0]?.candidate?.ai_review).toMatchObject({ verdict: 'pass' })
    expect(lastUpdated.slot_states?.[2]?.candidate?.ai_review).toMatchObject({ verdict: 'needs_human' })
    expect(outcome?.notice?.type).toBe('info')
  })

  it('single-slot retry sends { slot_indices: [slotIndex] } to /retry and /ai-review', async () => {
    const rejectedSlotItem = makeItem({
      status: 'pending_human_review',
      slot_states: [
        { slot_index: 1, qianniu_image_url: null, candidate: makeCandidate('c1', 1), state: 'candidate' },
        { slot_index: 2, qianniu_image_url: null, candidate: makeCandidate('c2', 2), state: 'candidate' },
        { slot_index: 3, qianniu_image_url: null, candidate: null, state: 'empty' },
        { slot_index: 4, qianniu_image_url: null, candidate: null, state: 'no_source' },
        { slot_index: 5, qianniu_image_url: null, candidate: null, state: 'no_source' },
      ],
    })

    const retrySpy = vi.spyOn(main34Api, 'retry').mockResolvedValue({
      ...rejectedSlotItem,
      status: 'ai_reviewing',
    })
    const aiReviewSpy = vi.spyOn(main34Api, 'aiReview').mockResolvedValue({
      item: { ...rejectedSlotItem, status: 'pending_human_review' },
      candidate: makeCandidate('c2-new', 2),
      review: { verdict: 'pass', reasons: [] },
      reviews: [
        { slot_index: 2, candidate_id: 'c2-new', verdict: 'pass', reasons: [], checks: [] },
      ],
      auto_retry_eligible: true,
      auto_retried: false,
      parked: false,
    })

    const dispatched: Array<number | undefined> = []
    await runMain34GenerateAndReview(
      's1',
      rejectedSlotItem,
      {
        isActive: () => true,
        onItemUpdate: vi.fn(),
        onDispatched: n => dispatched.push(n),
        onReviewLoopChange: vi.fn(),
      },
      { slotIndices: [2] },
    )

    expect(retrySpy).toHaveBeenCalledWith('s1', 'item-slot-1', {
      slot_indices: [2],
      generation_method: 'ai',
      ai_mode: 'full_image',
      prompt_style: 'auto',
    })
    expect(aiReviewSpy).toHaveBeenCalledWith('s1', 'item-slot-1', { auto_retry: true, slot_indices: [2] })
    expect(dispatched).toEqual([1])
  })

  it('builds item archive URL and calls GET /items/{itemId}/writeback-plan', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          store_id: 's1',
          item_id: 'item-42',
          status: 'pending_writeback',
          ready: true,
          missing_slots: [],
          slots: [
            {
              slot_index: 1,
              candidate_id: 'c1',
              filename: '1_item-42_1.jpg',
              download_url: '/api/stores/s1/main-3-4/candidates/c1/download',
              source_index: 1,
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const plan = await main34Api.getWritebackPlan('s1', 'item-42')
    expect(fetchSpy).toHaveBeenCalledWith(
      '/api/stores/s1/main-3-4/items/item-42/writeback-plan',
      expect.objectContaining({ credentials: 'include' }),
    )
    expect(plan.slots[0].filename).toBe('1_item-42_1.jpg')
    expect(main34Api.getArchiveUrl('s1', 'item-42')).toBe(
      '/api/stores/s1/main-3-4/items/item-42/candidates/archive',
    )
  })
})
