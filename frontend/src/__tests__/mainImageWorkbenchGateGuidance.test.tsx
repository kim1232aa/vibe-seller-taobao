import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { afterEach, expect, it, vi } from 'vitest'
import { api, main34Api } from '../api'
import zh from '../i18n/locales/zh/translation.json'
import { makeStore } from '../test/factories'
import type { CandidateOut, Main34Item } from '../types'
import { MainImageWorkbench } from '../views/MainImageWorkbench'

const store = makeStore({ id: 'store-a', name: 'Acme', platforms: ['taobao'] })
const now = '2026-01-01T00:00:00Z'

function candidate(slot: number, verdict: 'pass' | 'reject' | null): CandidateOut {
  return {
    candidate_id: `candidate-${slot}`, item_id: 'widget-review', slot_index: slot,
    generation_method: 'ai', image_path: `example/1_widget_${slot}_ai.jpg`,
    task_id: null, prompt_version: 'example', model: 'example', reference_images: [],
    download_url: `/download/candidate-${slot}`,
    ai_review: verdict ? { verdict, reasons: verdict === 'reject' ? ['subject_changed'] : [] } : null,
    human_review: null, created_at: now,
  }
}

function row(id: string, title: string, status: Main34Item['status'], candidates: CandidateOut[] = []): Main34Item {
  return {
    id, item_id: id, store_id: store.id, title, status,
    source_images: ['https://example.com/1.jpg', 'https://example.com/2.jpg'],
    current_3_4_images: [], candidates, latest_candidate: candidates[0] ?? null,
    last_error: null, latest_writeback: null, last_scanned_at: now,
    auto_retry_count: 0, max_auto_retries: 2, created_at: now, updated_at: now,
  }
}

async function showWorkbench(items: Main34Item[], batchJobs = false) {
  const i18n = createInstance()
  await i18n.use(initReactI18next).init({
    lng: 'zh', resources: { zh: { translation: zh } }, interpolation: { escapeValue: false },
  })
  vi.spyOn(main34Api, 'getAiModels').mockResolvedValue({
    generation_models: [], review_models: [], default_generation_model: '', default_review_model: '',
  })
  vi.spyOn(main34Api, 'getLatestBatchJob').mockResolvedValue(null)
  const list = vi.spyOn(main34Api, 'getItems').mockImplementation(async (_storeId, query) => {
    const matches = items.filter(i => !query?.status || i.status === query.status)
    return { store_id: store.id, supported: true, platforms: ['taobao'], batch_jobs_supported: batchJobs,
      last_scanned_at: now, counts: { pending_human_review: 1 }, items: matches, total: matches.length }
  })
  render(<I18nextProvider i18n={i18n}><MainImageWorkbench store={store} /></I18nextProvider>)
  await screen.findByText(items[0].title)
  return list
}

const productRow = (title: string) => screen.getByText(title, { selector: 'div[title]' }).closest('tr')!
const select = (title: string) => fireEvent.click(within(productRow(title)).getByRole('checkbox'))

afterEach(() => vi.restoreAllMocks())

it('starts human takeover immediately and enables review, approval, redo, and clear', async () => {
  const original = candidate(1, null)
  const item = {
    ...row('widget-takeover', '待接管示例', 'ai_reviewing', [original]),
    updated_at: new Date().toISOString(),
  }
  const takeoverReview = { takeover: { by: 'operator', at: now } }
  const updated = row(item.id, item.title, 'pending_human_review', [{ ...original,
    human_review: takeoverReview as unknown as CandidateOut['human_review'],
  }])
  const items = [item]
  const post = vi.spyOn(api, 'post').mockImplementation(async () => {
    items[0] = updated
    return updated
  })
  await showWorkbench(items)

  const controls = within(productRow(item.title))
  expect(controls.queryByTestId('item-reset-button')).not.toBeInTheDocument()
  fireEvent.click(controls.getByRole('button', { name: '人工接管' }))
  await waitFor(() => expect(post).toHaveBeenCalledWith(
    `/api/stores/${store.id}/main-3-4/items/${item.item_id}/human-takeover`,
  ))
  const review = await controls.findByRole('button', { name: '去看图' })
  expect(controls.getByRole('button', { name: '清空候选图' })).toBeEnabled()
  fireEvent.click(review)
  const dialog = within(screen.getByRole('dialog'))
  expect(dialog.getByTestId('slot-feedback-retry-btn')).toBeEnabled()
  expect(dialog.getByTestId('slot-approve-btn')).toBeEnabled()
})

it('names the missing review slots, opens the review, and offers AI review instead of blind approval', async () => {
  const approved: CandidateOut = {
    ...candidate(1, 'reject'), human_review: { decision: 'approve', override_ai_reject: true },
  }
  const second = candidate(2, null)
  const item = { ...row('widget-review', '待核对示例', 'pending_human_review', [approved, second]),
    last_error: '还差格位未确认: #2' }
  const review = vi.spyOn(main34Api, 'submitHumanReview')
  const writeback = vi.spyOn(main34Api, 'writeback')
  const edited = { ...item, candidates: [approved, candidate(2, 'pass')] }
  const ref = vi.spyOn(api, 'post').mockResolvedValue(edited)
  await showWorkbench([item])

  expect(within(productRow(item.title)).getByText(/#2.*未完成 AI 审核/)).toBeInTheDocument()
  expect(within(productRow(item.title)).queryByTestId('retry-slot-btn-1')).not.toBeInTheDocument()
  select(item.title)
  fireEvent.click(screen.getByTestId('batch-writeback-btn'))
  const banner = screen.getByRole('status')
  expect(banner).toHaveTextContent('widget-review')
  expect(banner).toHaveTextContent('待人工看图')
  expect(banner).toHaveTextContent(/#2.*未完成 AI 审核/)
  fireEvent.click(within(banner).getByRole('button', { name: '去看图' }))
  const dialog = screen.getByRole('dialog')
  expect(within(dialog).getByTestId('slot-approve-btn')).toBeDisabled()
  fireEvent.click(within(dialog).getByRole('button', { name: '补做 AI 审核' }))
  await waitFor(() => expect(ref).toHaveBeenCalledWith(
    `/api/stores/${store.id}/main-3-4/items/${item.item_id}/resume-ai-review`,
    { candidate_id: 'candidate-2' }, expect.anything(),
  ))
  await waitFor(() => expect(within(dialog).getByTestId('slot-approve-btn')).toBeEnabled())
  expect(review).not.toHaveBeenCalled()
  expect(writeback).not.toHaveBeenCalled()
})

it('distinguishes no selection from mixed approval and preserves the blocked rows', async () => {
  const ready = row('widget-ready', '可确认示例', 'pending_human_review', [candidate(1, 'pass')])
  const blocked = row('widget-blocked', '漏审示例', 'pending_human_review', [candidate(2, null)])
  const submit = vi.spyOn(main34Api, 'submitHumanReview').mockResolvedValue({ ...ready, status: 'pending_writeback' })
  vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({ item_id: ready.item_id, slots: [] })
  await showWorkbench([ready, blocked])
  expect(screen.queryByTestId('batch-approve-btn')).not.toBeInTheDocument()
  expect(screen.getByText(/请先勾选商品/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '批量生成' }))
  expect(screen.getByRole('status')).toHaveTextContent('请先勾选商品')
  select(ready.title)
  select(blocked.title)
  fireEvent.click(screen.getByTestId('batch-approve-btn'))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('1 件可执行，1 件被拦'))
  expect(screen.getByRole('status')).toHaveTextContent(/widget-blocked.*#2.*未完成 AI 审核/)
  expect(submit).toHaveBeenCalledExactlyOnceWith(store.id, ready.item_id, expect.objectContaining({ candidate_ids: ['candidate-1'] }))
  expect(screen.getByTestId('selected-count-label')).toHaveTextContent('已选 1 件')
})

it('explains mixed generation while sending only eligible rows to the batch job', async () => {
  const ready = row('widget-missing', '缺图示例', 'missing_3_4')
  const blocked = row('widget-done', '完成示例', 'done')
  const create = vi.spyOn(main34Api, 'createBatchJob').mockResolvedValue({
    job_id: 'job-a', status: 'completed',
    total: 1, completed: 1, succeeded: 1, failed: 0, skipped: 0, items: [],
  })
  await showWorkbench([ready, blocked], true)
  select(ready.title)
  select(blocked.title)
  fireEvent.click(screen.getByRole('button', { name: '批量生成' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('1 件可执行，1 件被拦'))
  expect(screen.getByRole('status')).toHaveTextContent(/widget-done.*已完成/)
  expect(create).toHaveBeenCalledExactlyOnceWith(store.id, expect.objectContaining({ item_ids: [ready.id] }))
})

it('offers to clear a status filter instead of claiming no items were scanned', async () => {
  const item = row('widget-filter', '已盘点示例', 'done')
  const list = await showWorkbench([item])
  fireEvent.click(screen.getByTestId('stat-card-generating'))
  expect(await screen.findByText('没有符合「生成中」筛选的商品')).toBeInTheDocument()
  expect(screen.queryByText('暂无商品记录')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '清除筛选' }))
  await screen.findByText(item.title)
  expect(list).toHaveBeenCalledWith(store.id, expect.objectContaining({ status: undefined, offset: 0 }))
})

it('shows Chinese AI rejection reasons and does not submit clearing while writeback is active', async () => {
  const rejected = { ...row('widget-rejected', 'AI 驳回示例', 'ai_rejected', [candidate(1, 'reject')]), last_error: 'subject_changed' }
  const writing = row('widget-writing', '正在写回示例', 'writing', [candidate(1, 'pass')])
  const clear = vi.spyOn(main34Api, 'clearItemCandidates')
  await showWorkbench([rejected, writing])
  expect(within(productRow(rejected.title)).getByTestId('item-status-error')).toHaveTextContent('商品主体发生变化')
  expect(within(productRow(writing.title)).getByTestId('action-clear-candidates-btn')).toBeDisabled()
  expect(within(productRow(writing.title)).getByText(/补图完成后再清空候选图/)).toBeInTheDocument()
  expect(clear).not.toHaveBeenCalled()
})


it('shows the authoritative writeback-plan blocker before any writeback is sent', async () => {
  const approved = { ...candidate(2, 'pass'), human_review: { decision: 'approve' } }
  const item = row('widget-bad-plan', '计划文件缺失示例', 'pending_writeback', [approved])
  vi.spyOn(main34Api, 'getWritebackPlan').mockResolvedValue({
    item_id: item.item_id, status: item.status, ready: false, missing_slots: [2], slots: [],
  })
  const writeback = vi.spyOn(main34Api, 'writeback')
  await showWorkbench([item])
  await waitFor(() => expect(within(productRow(item.title)).getByTestId('action-writeback-btn')).toBeDisabled())
  expect(within(productRow(item.title)).getByText(/#2.*不可写入/)).toBeInTheDocument()
  select(item.title)
  fireEvent.click(screen.getByTestId('batch-writeback-btn'))
  const banner = screen.getByRole('status')
  expect(banner).toHaveTextContent(/widget-bad-plan.*#2.*不可写入/)
  expect(writeback).not.toHaveBeenCalled()
})
