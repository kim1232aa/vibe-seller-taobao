import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ImageLibraryWorkbench } from './ImageLibraryWorkbench'
import type { ImageLibraryImage, RedrawHandoff } from './types'

const base = '/api/image-library'
function image(id: string, source: ImageLibraryImage['source'], title: string): ImageLibraryImage {
  return {
    id, source, title, candidate_id: id.split(':')[1], store_id: source === 'buyershow' ? null : 's1',
    store_name: source === 'buyershow' ? null : 'acme', item_id: '100000000001', task_id: null,
    slot_index: source === 'main34' ? 2 : null, material_type: source === 'material' ? 'scene' : null,
    created_at: '2026-12-02T01:02:03+00:00', model: 'acme/model', prompt: `${title} 提示词`,
    custom_prompt: '', prompt_origin: 'recorded', time_origin: 'candidate', generation_method: 'ai',
    generation_note: '', target_aspect: '3:4', reference_images: ['https://example.com/ref.png'],
    ai_review: { verdict: 'pass' }, human_review: null, width: 600, height: 800, size_bytes: 1234,
    tags: ['春季'], limitations: [], name: `${id}.png`, review_status: 'pending_human',
    image_url: `${base}/images/${encodeURIComponent(id)}/file`,
    thumbnail_url: `${base}/images/${encodeURIComponent(id)}/thumbnail`,
    download_url: `${base}/images/${encodeURIComponent(id)}/download`,
    archive_url: `${base}/traces/${encodeURIComponent(id)}/archive.zip`,
  }
}
let rows: ImageLibraryImage[]
let deletes: number
let downloads: string[][]
let requestUrls: string[]
let apiError: string | null

function response(data: unknown) {
  return { ok: true, status: 200, json: async () => data } as Response
}

async function server(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const url = new URL(String(input), 'http://localhost')
  requestUrls.push(url.pathname + url.search)
  const path = decodeURIComponent(url.pathname)
  const body = init?.body ? JSON.parse(String(init.body)) : {}
  if (path === `${base}/images` || path === `${base}/traces`) {
    if (apiError) return { ok: false, status: 503, json: async () => ({ detail: apiError }) } as Response
    let result = rows
    const source = url.searchParams.get('source')
    if (source) result = result.filter(r => r.source === source)
    for (const tag of url.searchParams.getAll('tag')) result = result.filter(r => r.tags.includes(tag))
    const offset = Number(url.searchParams.get('offset') || 0)
    const limit = Number(url.searchParams.get('limit') || 24)
    return response({ items: result.slice(offset, offset + limit), total: result.length, offset, limit,
      stores: [{ id: 's1', name: 'acme', count: 2 }, { id: '__unassigned__', name: null, count: 1 }] })
  }
  if (path === `${base}/tags/delete-preview`) {
    return response({ tag: body.tag, affected_images: rows.filter(r => r.tags.includes(body.tag)).length })
  }
  if (path === `${base}/tags` && init?.method === 'DELETE') {
    deletes++
    const count = rows.filter(r => r.tags.includes(body.tag)).length
    rows = rows.map(r => ({ ...r, tags: r.tags.filter(t => t !== body.tag) }))
    return response({ ok: true, removed_from: count })
  }
  if (path === `${base}/tags`) {
    const names = [...new Set(rows.flatMap(r => r.tags))].sort()
    return response({ tags: names.map(name => ({ name, count: rows.filter(r => r.tags.includes(name)).length })) })
  }
  const match = path.match(/\/images\/(.+)\/(tags|redraw)$/)
  if (match) {
    const row = rows.find(r => r.id === match[1])!
    if (match[2] === 'tags') {
      rows = rows.map(r => r.id === row.id ? { ...r, tags: body.tags } : r)
      return response({ tags: body.tags })
    }
    return response({ version: 1, target: row.source, image_id: row.id, candidate_id: row.candidate_id,
      store_id: row.store_id, item_id: row.item_id, task_id: row.task_id, slot_index: row.slot_index,
      material_type: row.material_type, prompt: row.prompt, custom_prompt: '', model: row.model,
      target_aspect: row.target_aspect, reference_image_url: row.image_url,
      reference_images: row.reference_images, prompt_origin: row.prompt_origin,
      session_id: row.session_id, turn_id: row.turn_id })
  }
  if (path === `${base}/download.zip`) {
    downloads.push(body.image_ids)
    return { ok: true, status: 200, blob: async () => new Blob(['zip']) } as Response
  }
  throw new Error(`Unexpected request ${path}`)
}

async function mount(onRedraw: (handoff: RedrawHandoff) => void = () => {}) {
  const i18n = createInstance()
  await i18n.use(initReactI18next).init({ lng: 'zh', resources: {}, interpolation: { escapeValue: false } })
  render(<I18nextProvider i18n={i18n}><ImageLibraryWorkbench onRedraw={onRedraw} /></I18nextProvider>)
  await screen.findByRole('checkbox', { name: '选择 acme 主图' })
}

beforeEach(() => {
  rows = [image('main34:cm', 'main34', 'acme 主图'), image('material:cc', 'material', 'acme 场景'), image('buyershow:bs', 'buyershow', 'acme 买家秀')]
  deletes = 0
  downloads = []
  requestUrls = []
  apiError = null
  vi.stubGlobal('fetch', vi.fn(server))
  vi.stubGlobal('sessionStorage', { setItem: vi.fn(), getItem: () => null, removeItem: vi.fn() })
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('ImageLibraryWorkbench', () => {
  it('聚合三源网格，来源与多标签筛选由后端分页，再切换追踪', async () => {
    await mount()
    expect(screen.getByRole('checkbox', { name: '选择 acme 场景' })).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '选择 acme 买家秀' })).toBeInTheDocument()
    const user = userEvent.setup()
    await user.selectOptions(screen.getByLabelText('来源'), 'material')
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: '选择 acme 主图' })).not.toBeInTheDocument())
    expect(screen.getByRole('checkbox', { name: '选择 acme 场景' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '筛选标签 春季' }))
    await waitFor(() => expect(requestUrls.some(u => u.includes('source=material') && u.includes('tag='))).toBe(true))
    await user.click(screen.getByRole('tab', { name: '生成追踪' }))
    const list = await screen.findByRole('table', { name: '生成追踪记录' })
    expect(within(list).getByText('acme 场景 提示词')).toBeInTheDocument()
  })

  it('查看提示词、参考图和审核，保存标签后刷新全局筛选栏', async () => {
    await mount()
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看 acme 主图' }))
    const dialog = screen.getByRole('dialog', { name: '图片与生成记录' })
    expect(within(dialog).getByText('acme 主图 提示词')).toBeInTheDocument()
    expect(within(dialog).getByText('https://example.com/ref.png')).toBeInTheDocument()
    await user.clear(within(dialog).getByLabelText('图片标签'))
    await user.type(within(dialog).getByLabelText('图片标签'), '春季，活动')
    await user.click(within(dialog).getByRole('button', { name: '保存标签' }))
    expect(await screen.findByRole('button', { name: '筛选标签 活动' })).toBeInTheDocument()
    expect(rows[0].tags).toEqual(['春季', '活动'])
  })

  it('删除标签先显示影响张数，取消不修改，确认后清除所有关联', async () => {
    await mount()
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '删除全局标签 春季' }))
    let dialog = await screen.findByRole('dialog', { name: '删除全局标签' })
    expect(within(dialog).getByText(/3 张图片/)).toBeInTheDocument()
    expect(deletes).toBe(0)
    await user.click(within(dialog).getByRole('button', { name: '取消' }))
    expect(deletes).toBe(0)
    await user.click(screen.getByRole('button', { name: '删除全局标签 春季' }))
    dialog = await screen.findByRole('dialog', { name: '删除全局标签' })
    await user.click(within(dialog).getByRole('button', { name: '确认删除标签' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: '筛选标签 春季' })).not.toBeInTheDocument())
    expect(deletes).toBe(1)
    expect(rows.every(r => r.tags.length === 0)).toBe(true)
    expect(screen.getByRole('status')).toHaveTextContent('3')
  })

  it('多选跨页下载使用稳定图片 ID，更改筛选会清空旧选择', async () => {
    for (let i = 0; i < 23; i++) rows.push(image(`material:extra-${i}`, 'material', `acme ${i}`))
    await mount()
    const user = userEvent.setup()
    await user.click(screen.getByRole('checkbox', { name: '选择 acme 主图' }))
    await user.click(screen.getByRole('button', { name: '下一页' }))
    await user.click(await screen.findByRole('checkbox', { name: '选择 acme 22' }))
    const createUrl = vi.fn(() => 'blob:acme')
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createUrl })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await user.click(screen.getByRole('button', { name: '下载所选 ZIP' }))
    await waitFor(() => expect(downloads).toEqual([['main34:cm', 'material:extra-22']]))
    await user.selectOptions(screen.getByLabelText('来源'), 'buyershow')
    await waitFor(() => expect(screen.getByRole('button', { name: '下载所选 ZIP' })).toBeDisabled())
  })

  it('用此图重画交付完整来源参数，界面不会直接发起付费生成', async () => {
    let handoff: RedrawHandoff | null = null
    await mount(value => { handoff = value })
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '查看 acme 主图' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '用此图重画' }))
    await waitFor(() => expect(handoff).toMatchObject({
      target: 'main34', image_id: 'main34:cm', store_id: 's1', slot_index: 2,
      prompt: 'acme 主图 提示词', reference_image_url: `${base}/images/main34%3Acm/file`,
    }))
    expect(requestUrls.some(u => u.includes('/generate'))).toBe(false)
  })

  it('自由生图来源可筛选，重画继续交付同一协议和会话轮次', async () => {
    rows.push({ ...image('free_studio:img-acme', 'free_studio', 'acme 自由'),
      session_id: 'fs-acme', turn_id: 'trn-acme', store_id: null, store_name: null })
    let handoff: RedrawHandoff | null = null
    await mount(value => { handoff = value })
    const user = userEvent.setup()
    await user.selectOptions(screen.getByLabelText('来源'), 'free_studio')
    await user.click(await screen.findByRole('button', { name: '查看 acme 自由' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: '用此图重画' }))
    await waitFor(() => expect(handoff).toMatchObject({
      version: 1, target: 'free_studio', image_id: 'free_studio:img-acme',
      session_id: 'fs-acme', turn_id: 'trn-acme', prompt: 'acme 自由 提示词',
      reference_image_url: `${base}/images/free_studio%3Aimg-acme/file`,
    }))
  })

  it('读取失败显示后端原因，不把旧筛选结果展示成新结果', async () => {
    await mount()
    apiError = '买家秀索引无法读取'
    await userEvent.setup().selectOptions(screen.getByLabelText('来源'), 'buyershow')
    expect(await screen.findByRole('alert')).toHaveTextContent('买家秀索引无法读取')
    expect(screen.queryByRole('checkbox', { name: '选择 acme 主图' })).not.toBeInTheDocument()
  })

  it('编辑标签不再匹配当前筛选时，从结果中移除该图', async () => {
    await mount()
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: '筛选标签 春季' }))
    await user.click(await screen.findByRole('button', { name: '查看 acme 主图' }))
    const dialog = screen.getByRole('dialog')
    await user.clear(within(dialog).getByLabelText('图片标签'))
    await user.click(within(dialog).getByRole('button', { name: '保存标签' }))
    await user.click(within(dialog).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: '选择 acme 主图' })).not.toBeInTheDocument())
    expect(screen.getByRole('checkbox', { name: '选择 acme 场景' })).toBeInTheDocument()
  })

  it('较早请求晚到不会覆盖较新的筛选结果', async () => {
    await mount()
    let resolveOld: ((value: Response) => void) | undefined
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.includes('source=main34')) return await new Promise<Response>(resolve => { resolveOld = resolve })
      return server(input, init)
    }))
    fireEvent.change(screen.getByLabelText('来源'), { target: { value: 'main34' } })
    await waitFor(() => expect(resolveOld).toBeDefined())
    fireEvent.change(screen.getByLabelText('来源'), { target: { value: 'material' } })
    await screen.findByRole('checkbox', { name: '选择 acme 场景' })
    await act(async () => resolveOld?.(response({ items: [rows[0]], total: 1, limit: 24, offset: 0, stores: [] })))
    expect(screen.queryByRole('checkbox', { name: '选择 acme 主图' })).not.toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '选择 acme 场景' })).toBeInTheDocument()
  })
})
