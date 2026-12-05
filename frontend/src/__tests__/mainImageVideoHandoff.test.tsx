import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { main34Api } from '../api'
import type { Main34Item } from '../types'
import { makeStore } from '../test/factories'
import { videoStudioApi } from '../videoStudioApi'
import { MainImageWorkbench } from '../views/MainImageWorkbench'
import { VideoStudioWorkbench } from '../views/VideoStudioWorkbench'
import { makeCatalog, makeProject } from './videoStudioFixtures'

const store = makeStore({ id: 'store-a', name: 'acme', platforms: ['taobao'] })

function item(): Main34Item {
  return {
    id: 'row-a', store_id: store.id, item_id: '100000000001',
    title: 'Example widget', source_images: [], current_3_4_images: [],
    status: 'done', auto_retry_count: 0, max_auto_retries: 2,
    last_error: null, last_scanned_at: null,
    created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
    latest_writeback: null,
    latest_candidate: {
      candidate_id: 'candidate-a', item_id: '100000000001', slot_index: 1,
      task_id: null, image_path: 'main_3_4/approved.png',
      prompt_version: 'v1', model: '', reference_images: [],
      generation_method: 'upload', target_aspect: '3:4', ai_review: null,
      human_review: { decision: 'approve' },
      download_url: '/api/stores/store-a/main-3-4/candidates/candidate-a/download',
      created_at: '2026-01-01T00:00:00Z',
    },
  }
}

function mockWorkbench(row: Main34Item) {
  vi.spyOn(main34Api, 'getItems').mockResolvedValue({
    store_id: store.id, supported: true, platforms: ['taobao'],
    counts: { total: 1 }, total: 1, last_scanned_at: null, items: [row],
  })
  vi.spyOn(main34Api, 'getAiModels').mockRejectedValue(new Error('No models'))
}

afterEach(() => vi.restoreAllMocks())

describe('product video handoff', () => {
  it('creates a bound project from a completed row before opening it', async () => {
    mockWorkbench(item())
    const open = vi.fn()
    const create = vi.spyOn(videoStudioApi, 'createProjectFromItem').mockResolvedValue(
      makeProject({ id: 'vs_bound123456', store_id: store.id, item_id: '100000000001' }),
    )
    render(<MainImageWorkbench store={store} onOpenVideoStudio={open} />)
    fireEvent.click(await screen.findByTestId('item-video-button'))
    await waitFor(() => expect(open).toHaveBeenCalledWith('100000000001', 'vs_bound123456'))
    expect(create).toHaveBeenCalledWith({
      store_id: store.id, item_id: '100000000001', reuse_existing: true,
    })
  })

  it('shows the handoff failure and does not navigate to a blank project', async () => {
    mockWorkbench(item())
    const open = vi.fn()
    vi.spyOn(videoStudioApi, 'createProjectFromItem').mockRejectedValue(
      new Error('请先确认至少一张 3:4 主图'),
    )
    render(<MainImageWorkbench store={store} onOpenVideoStudio={open} />)
    fireEvent.click(await screen.findByTestId('item-video-button'))
    expect(await screen.findByText('请先确认至少一张 3:4 主图')).toBeInTheDocument()
    expect(open).not.toHaveBeenCalled()
  })

  it('returns to the source product without searching through the full list', async () => {
    mockWorkbench(item())
    render(<MainImageWorkbench store={store} initialItemId="100000000001" />)
    expect(await screen.findByDisplayValue('100000000001')).toBeInTheDocument()
    await waitFor(() => expect(main34Api.getItems).toHaveBeenCalledWith(
      store.id, expect.objectContaining({ q: '100000000001', offset: 0 }),
    ))
  })

  it('opens the linked product project without a router or another form', async () => {
    const target = makeProject({
      id: 'vs_bound123456', store_id: store.id, item_id: '100000000001',
      title: 'Target widget',
      assets: [{
        asset_id: 'asset_bound', filename: 'approved.png', rel_path: 'assets/approved.png',
        preview_url: '/approved.png', source_type: 'local_path', source_name: 'approved.png',
        width: 30, height: 40, format: 'png', size_bytes: 100, sha256: '', created_at: '',
      }],
    })
    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([
      makeProject({ title: 'Unrelated widget', item_id: '100000000002' }), target,
    ])
    const back = vi.fn()
    render(<VideoStudioWorkbench store={store} itemId="100000000001" projectId={target.id} onBackToImages={back} />)
    expect(await screen.findByAltText('approved.png')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('vs-back-to-images'))
    expect(back).toHaveBeenCalledWith('100000000001')
  })
})
