import { act, fireEvent, render, screen } from '@testing-library/react'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { beforeEach, expect, it, vi } from 'vitest'
import { LibraryRedraw } from './LibraryRedraw'
import type { RedrawHandoff } from './types'

const mocks = vi.hoisted(() => ({ redraw: vi.fn(), getTask: vi.fn(), startTasks: vi.fn(), regenerateTask: vi.fn(), upload: vi.fn() }))
vi.mock('./api', () => ({ imageLibraryApi: { redraw: mocks.redraw } }))
vi.mock('../../buyerShowApi', () => ({ buyerShowApi: mocks }))
vi.mock('../freeStudio/freeStudioApi', () => ({ freeStudioApi: { uploadReferences: mocks.upload } }))
vi.mock('../freeStudio/FreeStudioWorkbench', () => ({ FreeStudioWorkbench: ({ initialDraft }: { initialDraft: { prompt: string; reference: { id: string } } }) => <output>{initialDraft.prompt} · {initialDraft.reference.id}</output> }))

const handoff = (id: string): RedrawHandoff => ({
  version: 1, target: 'buyershow', image_id: `buyershow:${id}`, candidate_id: id,
  store_id: null, item_id: null, task_id: id, slot_index: null, material_type: null,
  prompt: `完整 ${id}`, custom_prompt: `附加 ${id}`, model: 'acme/model', target_aspect: '9:16',
  reference_images: [], prompt_origin: 'recorded', reference_image_url: `/api/image-library/images/buyershow%3A${id}/file`,
})

function pending<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(yes => { resolve = yes })
  return { promise, resolve }
}

async function mount(id: string, free = false) {
  const i18n = createInstance()
  await i18n.use(initReactI18next).init({ lng: 'zh', resources: {} })
  const ui = (key: string) => <I18nextProvider i18n={i18n}><LibraryRedraw imageId={`buyershow:${key}`} free={free} /></I18nextProvider>
  let view!: ReturnType<typeof render>
  await act(async () => { view = render(ui(id)) })
  return { switchTo: (next: string) => act(async () => { view.rerender(ui(next)) }) }
}

beforeEach(() => {
  vi.resetAllMocks()
  mocks.redraw.mockImplementation((id: string) => Promise.resolve(handoff(id.split(':')[1])))
  mocks.getTask.mockImplementation(async (id: string) => ({ task_id: id, status: 'succeeded', engine_mode: 'chatgpt_same_conv', mode: 'single', aspect_ratio: '16:9', draw_count: '2', review_model: 'acme/review', matched_color_id: 'blue' }))
})

it('retries a confirmed failed redraw without duplicate dispatch or changing the engine', async () => {
  const first = pending<{ status: string; error_message: string }>()
  mocks.regenerateTask.mockReturnValueOnce(first.promise).mockResolvedValueOnce({ status: 'succeeded' })
  await mount('first')
  const submit = await screen.findByRole('button', { name: '在原工作台重跑' })
  await act(async () => { fireEvent.click(submit); fireEvent.click(submit) })
  expect(mocks.regenerateTask).toHaveBeenCalledTimes(1)
  expect(mocks.regenerateTask).toHaveBeenCalledWith('first', expect.objectContaining({
    engine_mode: 'chatgpt_same_conv', ai_model: 'acme/model', review_model: 'acme/review', draw_count: '2', custom_prompt: '附加 first',
  }))
  await act(async () => first.resolve({ status: 'failed', error_message: 'offline failure' }))
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '在原工作台重跑' })) })
  expect(mocks.regenerateTask).toHaveBeenCalledTimes(2)
})

it('does not install a late reference or prompt on a different record', async () => {
  const first = pending<{ id: string }[]>()
  const fetchImage = vi.fn(async () => ({ ok: true, blob: async () => new Blob(['pixels'], { type: 'image/png' }) }))
  vi.stubGlobal('fetch', fetchImage)
  mocks.upload.mockReturnValueOnce(first.promise).mockResolvedValueOnce([{ id: 'reference-B' }])
  try {
    const view = await mount('A', true)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '打开自由生图草稿' })) })
    expect(mocks.upload).toHaveBeenCalledTimes(1)
    await view.switchTo('B')
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '打开自由生图草稿' })) })
    expect(await screen.findByText('完整 B · reference-B')).toBeInTheDocument()
    await act(() => first.resolve([{ id: 'reference-A' }]))
    expect(screen.queryByText(/reference-A/)).not.toBeInTheDocument()
    expect(mocks.regenerateTask).not.toHaveBeenCalled()
  } finally { vi.unstubAllGlobals() }
})


it('does not resend when the previous dispatch result is unknown', async () => {
  mocks.regenerateTask.mockRejectedValueOnce(new TypeError('network'))
  const view = await mount('uncertain')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '在原工作台重跑' })) })
  expect(screen.getByRole('alert')).toHaveTextContent('提交结果未确认')
  expect(screen.getByRole('button', { name: '在原工作台重跑' })).toBeDisabled()
  await view.switchTo('different')
  await view.switchTo('uncertain')
  expect(screen.getByRole('alert')).toHaveTextContent('提交结果未确认')
  expect(mocks.regenerateTask).toHaveBeenCalledTimes(1)
})
