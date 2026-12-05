import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import i18n from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, main34Api } from '../api'
import enTranslation from '../i18n/locales/en/translation.json'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { bootApp } from '../test/appHarness'
import { makeStore } from '../test/factories'
import type { CandidateOut, Main34Item } from '../types'
import { MainImageWorkbench } from '../views/MainImageWorkbench'

const instance = i18n.createInstance()
void instance.use(initReactI18next).init({
  resources: { zh: { translation: zhTranslation }, en: { translation: enTranslation } },
  lng: 'zh',
  interpolation: { escapeValue: false },
})
const store = makeStore({ id: 'store-direct-example', platforms: ['taobao'] })
const operator = { id: 'member-example', role: 'member' }
const batchButton = '直接补到千牛（跳过审核）'
const storageKey = `main34.directWriteback.skipBatchPrompt.${operator.id}`
const path = (item: Main34Item) => `/api/stores/${store.id}/main-3-4/items/${item.item_id}/direct-writeback`

const example = (itemId: string, status: Main34Item['status'], count: number): Main34Item => {
  const now = new Date().toISOString()
  const candidates: CandidateOut[] = Array.from({ length: count }, (_, index) => ({
    candidate_id: `${itemId}-candidate-${index + 1}`,
    item_id: itemId,
    slot_index: index + 1,
    task_id: null,
    image_path: `main_3_4/example-${index + 1}.png`,
    prompt_version: 'v1',
    model: 'fake-image-model',
    reference_images: [],
    ai_review: index === 0 ? { verdict: 'reject' } : null,
    human_review: null,
    download_url: `/downloads/example-${index + 1}.png`,
    created_at: now,
  }))
  return {
    id: `${itemId}-workbench`,
    store_id: store.id,
    item_id: itemId,
    title: `Synthetic product: ${itemId}`,
    source_images: ['https://example.test/source.png'],
    current_3_4_images: [],
    status,
    auto_retry_count: 0,
    max_auto_retries: 2,
    last_error: null,
    last_scanned_at: now,
    created_at: now,
    updated_at: now,
    candidates,
    latest_candidate: candidates[0] ?? null,
    latest_writeback: null,
  }
}

function renderWorkbench(items: Main34Item[], currentUser = operator) {
  vi.spyOn(main34Api, 'getItems').mockResolvedValue({
    store_id: store.id,
    supported: true,
    platforms: ['taobao'],
    last_scanned_at: null,
    counts: {},
    items,
  })
  vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: '', slots: [] })
  return render(
    <I18nextProvider i18n={instance}>
      <MainImageWorkbench store={store} currentUser={currentUser} />
    </I18nextProvider>,
  )
}

const matched = (item: Main34Item) => ({
  gate_resolution: 'resolved',
  readback_status: 'matched',
  auto_reupload_allowed: false,
  manual_upload_url: 'https://example.test/qianniu',
  writeback: null,
  item: { ...item, status: 'done' },
  per_slot: [{ slot_index: 1, target_aspect: '3:4', matched: true }],
  skipped_slots: [
    { slot_index: 2, target_aspect: '3:4', candidate_id: 'rejected-fixture', reasons: ['undersized_image'] },
    { slot_index: 3, target_aspect: '3:4', candidate_id: null, reasons: ['no_candidate'] },
  ],
})

const selectRows = () => fireEvent.click(screen.getAllByRole('checkbox')[0])

describe('human direct writeback', () => {
  beforeEach(async () => {
    localStorage.removeItem(storageKey)
    await instance.changeLanguage('zh')
    vi.spyOn(api, 'get').mockResolvedValue(null)
    vi.spyOn(window, 'confirm').mockReturnValue(false)
  })

  afterEach(() => {
    localStorage.removeItem(storageKey)
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('sends one member click without review or confirmation and shows localized slot outcomes', async () => {
    const item = example('widget-rejected', 'ai_rejected', 2)
    const post = vi.spyOn(api, 'post').mockResolvedValue(matched(item))
    const review = vi.spyOn(main34Api, 'submitHumanReview')
    const regular = vi.spyOn(main34Api, 'writeback')
    renderWorkbench([item])

    fireEvent.click(await screen.findByRole('button', { name: /^直接补到千牛$/ }))
    await waitFor(() => expect(post).toHaveBeenCalledWith(path(item), {}, expect.objectContaining({ timeoutMs: expect.any(Number) })))
    expect(post).toHaveBeenCalledTimes(1)
    expect(window.confirm).not.toHaveBeenCalled()
    expect(review).not.toHaveBeenCalled()
    expect(regular).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(await screen.findByText(/已回读确认：3:4 第 1 格/)).toBeInTheDocument()
    expect(screen.getByText(/3:4 第 2 格.*图片尺寸低于要求/)).toBeInTheDocument()
    expect(screen.getByText(/3:4 第 3 格.*没有候选图/)).toBeInTheDocument()
  })

  it('reports matching slots even if other slots fail readback', async () => {
    const item = example('widget-partial', 'missing_3_4', 2)
    const success = matched(item)
    vi.spyOn(api, 'post').mockResolvedValue({
      ...success,
      item: { ...item, status: 'readback_failed' },
      readback_status: 'mismatch',
      gate_resolution: 'human_required',
      per_slot: [...success.per_slot, { slot_index: 2, matched: false }],
      skipped_slots: [],
    })
    renderWorkbench([item])
    fireEvent.click(await screen.findByRole('button', { name: /^直接补到千牛$/ }))
    expect(await screen.findByText('尚未确认图片在千牛生效。')).toBeInTheDocument()
    expect(screen.getByText('已回读确认：3:4 第 1 格')).toBeInTheDocument()
    expect(screen.queryByText(/已回读确认：.*第 2 格/)).not.toBeInTheDocument()
  })

  it('hides both direct entry points for the AI bot but leaves the original batch action', async () => {
    const item = example('widget-ai', 'missing_3_4', 1)
    renderWorkbench([item], { id: 'ai-example', role: 'ai_bot' })
    await screen.findByText(item.title)
    selectRows()
    expect(screen.queryByRole('button', { name: /^直接补到千牛$/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: batchButton })).not.toBeInTheDocument()
    expect(screen.getByTestId('batch-writeback-btn')).toBeInTheDocument()
  })

  it('confirms the batch count inline, records opt-out only on submit, and honors it after reopening', async () => {
    const rows = [example('widget-first', 'missing_3_4', 2), example('widget-second', 'human_rejected', 1)]
    const post = vi.spyOn(api, 'post').mockImplementation(async url => matched(rows.find(item => path(item) === url) ?? rows[0]))
    const first = renderWorkbench(rows)
    await screen.findByText(rows[0].title)
    selectRows()
    fireEvent.click(screen.getByRole('button', { name: batchButton }))
    const bar = screen.getByRole('group', { name: batchButton })
    expect(within(bar).getByText(/2 件商品.*3 张候选图/)).toBeInTheDocument()
    fireEvent.click(within(bar).getByRole('checkbox', { name: '不再提示' }))
    expect(localStorage.getItem(storageKey)).toBeNull()
    expect(post).not.toHaveBeenCalled()
    fireEvent.click(within(bar).getByRole('button', { name: '确认提交' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    expect(post.mock.calls.map(([url, payload]) => [url, payload])).toEqual([
      [path(rows[0]), {}], [path(rows[1]), {}],
    ])
    expect(localStorage.getItem(storageKey)).toBe('1')
    first.unmount()

    renderWorkbench(rows)
    await screen.findByText(rows[0].title)
    selectRows()
    fireEvent.click(screen.getByRole('button', { name: batchButton }))
    expect(screen.queryByRole('group', { name: batchButton })).not.toBeInTheDocument()
    await waitFor(() => expect(post).toHaveBeenCalledTimes(4))
  })

  it.each([
    ['member', true], ['ai_bot', false],
  ] as const)('passes the %s role from the signed-in app on the store tool route', async (role, allowed) => {
    const item = example('widget-deep-link', 'missing_3_4', 1)
    window.history.replaceState({}, '', `/stores/${store.id}/tools/main-image`)
    vi.mocked(api.get).mockRestore()
    const { router } = await bootApp({
      guideSeen: true,
      route: url => {
        if (url === '/api/auth/me') return { ...operator, username: 'example', role, default_profile_id: 'default' }
        if (url === '/api/stores') return [store]
        if (url.split('?')[0] === `/api/stores/${store.id}/main-3-4/items`) return {
          store_id: store.id, supported: true, platforms: ['taobao'], counts: {}, items: [item],
        }
      },
    })
    expect(router.state.location.pathname).toBe(`/stores/${store.id}/tools/main-image`)
    await screen.findByText(item.title)
    const row = screen.queryByRole('button', { name: /^(直接补到千牛|Send directly to Qianniu)$/ })
    if (allowed) expect(row).toBeInTheDocument()
    else expect(row).not.toBeInTheDocument()
  })

  it('displays the structured all-skipped response and leaves the original batch gated', async () => {
    const item = example('widget-undersized', 'ai_rejected', 1)
    const post = vi.spyOn(api, 'post').mockRejectedValue(Object.assign(new Error('Request failed (409)'), {
      detail: { code: 'no_qualified_candidates', skipped_slots: matched(item).skipped_slots },
    }))
    const regular = vi.spyOn(main34Api, 'writeback')
    renderWorkbench([item])
    await screen.findByText(item.title)
    selectRows()
    fireEvent.click(screen.getByTestId('batch-writeback-btn'))
    expect(await screen.findByText('所选商品中没有待补图项')).toBeInTheDocument()
    expect(regular).not.toHaveBeenCalled()
    expect(post).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: /^直接补到千牛$/ }))
    expect(await screen.findByText(/没有可上传的合格图/)).toBeInTheDocument()
    expect(screen.getByText(/3:4 第 2 格.*图片尺寸低于要求/)).toBeInTheDocument()
    expect(screen.getByText(/3:4 第 3 格.*没有候选图/)).toBeInTheDocument()
  })
})
