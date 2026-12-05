import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { main34Api } from '../api'
import zh from '../i18n/locales/zh/translation.json'
import { makeStore } from '../test/factories'
import type { Main34Item, WorkbenchListResponse } from '../types'
import { MainImageWorkbench } from '../views/MainImageWorkbench'

async function setupI18n() {
  const inst = createInstance()
  await inst.use(initReactI18next).init({
    lng: 'zh',
    resources: { zh: { translation: zh } },
    interpolation: { escapeValue: false },
  })
  return inst
}

afterEach(() => vi.restoreAllMocks())

describe('MainImageWorkbench AI-rejected manual override', () => {
  it('shows 去看图 on ai_rejected items and lets human override AI reject inside review modal', async () => {
    const i18n = await setupI18n()
    const store = makeStore({ id: 'tb-ov', name: 'TB Ov', platforms: ['taobao'] })

    const item: Main34Item = {
      id: 'row-ov-1',
      store_id: 'tb-ov',
      item_id: 'item-ov-1',
      title: 'Sample Lip Glaze',
      source_images: ['https://example.com/1.jpg'],
      current_3_4_images: [],
      slot_occupancy_known: true,
      shelf_status: 'on_sale',
      status: 'ai_rejected',
      auto_retry_count: 2,
      max_auto_retries: 2,
      last_error: '原图水印缺失',
      last_scanned_at: '2026-12-02T06:00:00Z',
      created_at: '2026-12-02T06:00:00Z',
      updated_at: '2026-12-02T06:00:00Z',
      latest_candidate: {
        id: 'cand-ov-1',
        candidate_id: 'cand-ov-1',
        item_id: 'item-ov-1',
        slot_index: 1,
        image_path: '/tmp/1.jpg',
        image_url: '/api/stores/tb-ov/main-3-4/candidates/cand-ov-1/download?attachment=0',
        download_url: '/api/stores/tb-ov/main-3-4/candidates/cand-ov-1/download',
        task_id: null,
        reference_images: [],
        prompt_version: 'v1',
        model: 'nano/gemini-nano-banana-2.1',
        generation_method: 'ai',
        target_aspect: '3:4',
        ai_review: {
          verdict: 'reject',
          reasons: ['原图水印缺失'],
          deterministic: { ok: true },
        },
        human_review: null,
        created_at: '2026-12-02T06:01:00Z',
      },
      candidates: [],
      latest_writeback: null,
    }
    item.candidates = [item.latest_candidate!]

    const listResp: WorkbenchListResponse = {
      store_id: 'tb-ov',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: '2026-12-02T06:00:00Z',
      counts: {
        missing_3_4: 0,
        generating: 0,
        ai_rejected: 1,
        pending_human_review: 0,
        pending_writeback: 0,
        readback_failed: 0,
      },
      items: [item],
    }

    vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
      generation_models: [],
      review_models: [],
      default_generation_model: '',
      default_review_model: '',
      provider_names: {},
      model_labels: {},
    })
    vi.spyOn(main34Api, 'getItems').mockResolvedValue(listResp)
    const ovSpy = vi.spyOn(main34Api, 'overrideAiReject').mockResolvedValue({
      ...item,
      status: 'pending_writeback',
    })

    render(
      <I18nextProvider i18n={i18n}>
        <MainImageWorkbench store={store} />
      </I18nextProvider>,
    )

    await screen.findByText('Sample Lip Glaze')
    const reviewBtn = screen.getByTestId('action-review-btn')
    fireEvent.click(reviewBtn)

    const dialog = await screen.findByRole('dialog')
    const overrideBtn = within(dialog).getByTestId('slot-override-ai-reject-btn')
    fireEvent.click(overrideBtn)

    await waitFor(() => {
      expect(ovSpy).toHaveBeenCalledWith('tb-ov', 'item-ov-1', expect.objectContaining({
        decision: 'approve',
        candidate_ids: ['cand-ov-1'],
      }))
    })
  })
})
