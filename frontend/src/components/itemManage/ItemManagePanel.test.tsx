import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import i18n from '../../i18n'
import { api } from '../../api'
import { ItemManagePanel } from './ItemManagePanel'

const root = '/api/stores/acme/item-manage'
const item = { item_id: '100000000001', title: 'widget-006', scope: 'on_sale', price: '10.00', stock: 5 }
const plan = { id: 'plan-acme', kind: 'action', operation: 'down', state: 'preview', confirmation: '确认下架 1 件', rows: [{ item_id: item.item_id, before: item, target_scope: 'inventory', status: 'preview', after: null, message: '' }], warnings: [], expires_at: '2026-12-03T14:00:00Z' }

function setup(excelAvailable = true) {
  sessionStorage.clear()
  const requests: { url: string; body: unknown }[] = []
  let stored = plan
  vi.spyOn(api, 'get').mockImplementation(async url => {
    if (url.endsWith('/capabilities')) return { excel_available: excelAvailable, steps: [], warnings: [] }
    if (url.endsWith('/plans/plan-acme')) return stored
    throw new Error('unexpected read')
  })
  vi.spyOn(api, 'post').mockImplementation(async (url, body) => {
    requests.push({ url, body })
    if (url.endsWith('/items/query')) return { items: [item], scope: 'on_sale', coverage: 'loaded_page' }
    if (url.endsWith('/actions/preview')) return plan
    if (url.endsWith('/execute')) {
      stored = { ...plan, state: 'completed', rows: [{ ...plan.rows[0], status: 'verified', message: '已在目标列表逐件回读。' }] }
      return stored
    }
    if (url.endsWith('/health/candidates')) return { items: [{ item_id: item.item_id, title: item.title, selectable: true, reasons: ['体检分层：滞销款', '未提供历史复查'], score: {}, tags: [] }] }
    if (url.endsWith('/excel/inspect')) return { workbook_id: 'official-workbook', headers: ['商品ID', '商品标题', '价格', '库存'], identity_column: '商品ID', columns: { price: '价格', stock: '库存', title: '商品标题' }, rows: [{ item_id: item.item_id, cells: { '商品ID': item.item_id, '商品标题': item.title, '价格': 10, '库存': 5 } }], warnings: [] }
    if (url.endsWith('/excel/preview')) return { ...plan, kind: 'excel', operation: undefined, confirmation: '确认官方导入 1 件', steps: ['在千牛官方批量导入并上传结果文件'], rows: [{ item_id: item.item_id, status: 'preview', after: null, message: '', changes: { '价格': { before: 10, after: '11.00' }, '库存': { before: 5, after: 0 }, '商品标题': { before: item.title, after: 'acme widget-006' } } }] }
    if (url.endsWith('/import')) return { ...plan, kind: 'excel', state: 'awaiting_import', steps: ['在千牛官方批量导入并上传结果文件'] }
    throw new Error('unexpected mutation')
  })
  render(<ItemManagePanel storeId="acme" />)
  return requests
}

beforeEach(async () => { await i18n.changeLanguage('zh') })
afterEach(() => { vi.restoreAllMocks(); sessionStorage.clear() })

it('requires a frozen preview and exact human confirmation before showing verified results', async () => {
  const requests = setup()
  fireEvent.click(screen.getByRole('button', { name: '读取商品' }))
  await screen.findByText('widget-006')
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 100000000001' }))
  fireEvent.click(screen.getByRole('button', { name: '预览下架' }))
  await screen.findByText('确认下架 1 件')
  const execute = screen.getByRole('button', { name: '人工确认并执行' })
  expect(execute).toBeDisabled()
  expect(requests.some(r => r.url.endsWith('/execute'))).toBe(false)
  fireEvent.change(screen.getByRole('textbox', { name: '输入确认文字' }), { target: { value: '确认下架 1 件' } })
  fireEvent.click(execute)
  await screen.findByText('已在目标列表逐件回读。')
  expect(screen.queryByRole('button', { name: '人工确认并执行' })).toBeNull()
  expect(requests.find(r => r.url.endsWith('/execute'))?.body).toEqual({ confirmed: true, confirmation: '确认下架 1 件' })
})

it('keeps the pending plan after a timeout and offers only a read-only status refresh', async () => {
  setup()
  fireEvent.change(screen.getByRole('textbox', { name: '商品 ID（可选）' }), { target: { value: item.item_id } })
  fireEvent.click(screen.getByRole('button', { name: '预览下架' }))
  await screen.findByText('确认下架 1 件')
  fireEvent.change(screen.getByRole('textbox', { name: '输入确认文字' }), { target: { value: '确认下架 1 件' } })
  vi.mocked(api.post).mockRejectedValueOnce(new Error('timeout'))
  fireEvent.click(screen.getByRole('button', { name: '人工确认并执行' }))
  await screen.findByRole('alert')
  expect(screen.getByRole('button', { name: '人工确认并执行' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '只读刷新状态' })).toBeEnabled()
  expect(sessionStorage.getItem('item-manage:acme:plan')).toBe('plan-acme')
})

it('routes selected health candidates through the same down-shelf preview gate', async () => {
  const requests = setup()
  fireEvent.click(screen.getByRole('button', { name: '滞销候选' }))
  const file = new File([JSON.stringify({ items: [{ itemId: item.item_id, tier: '滞销款' }] })], 'scored.json', { type: 'application/json' })
  fireEvent.change(screen.getByLabelText('本次 scored.json'), { target: { files: [file] } })
  fireEvent.click(screen.getByRole('button', { name: '读取体检结果' }))
  await screen.findByText('未提供历史复查')
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 100000000001' }))
  fireEvent.click(screen.getByRole('button', { name: '预览所选下架' }))
  await screen.findByText('确认下架 1 件')
  expect(requests.find(r => r.url === root + '/actions/preview')?.body).toEqual(expect.objectContaining({ operation: 'down', source_scope: 'on_sale', item_ids: [item.item_id] }))
  expect(requests.some(r => r.url.endsWith('/execute'))).toBe(false)
})

it('shows an unavailable workbook dependency instead of enabling upload actions', async () => {
  setup(false)
  fireEvent.click(screen.getByRole('button', { name: 'Excel 批量修改' }))
  await waitFor(() => expect(screen.getByText('未安装 openpyxl，此功能不可用')).toBeInTheDocument())
  expect(screen.getByLabelText('上传官方 Excel')).toBeDisabled()
})

it('uploads official Excel, previews table edits with rules, and gates the official import guidance', async () => {
  const requests = setup()
  fireEvent.click(screen.getByRole('button', { name: 'Excel 批量修改' }))
  await waitFor(() => expect(screen.getByLabelText('上传官方 Excel')).toBeEnabled())
  fireEvent.change(screen.getByLabelText('上传官方 Excel'), { target: { files: [new File(['fixture'], 'official.xlsx')] } })
  await screen.findByRole('textbox', { name: '100000000001 商品标题' })
  fireEvent.click(screen.getByRole('checkbox', { name: '选择 100000000001' }))
  fireEvent.change(screen.getByRole('spinbutton', { name: '价格乘系数' }), { target: { value: '1.1' } })
  fireEvent.change(screen.getByRole('spinbutton', { name: '库存统一设值' }), { target: { value: '0' } })
  fireEvent.change(screen.getByRole('textbox', { name: '100000000001 商品标题' }), { target: { value: 'acme widget-006' } })
  fireEvent.click(screen.getByRole('button', { name: '预览 Excel 差异' }))
  await screen.findByText('确认官方导入 1 件')
  const request = requests.find(r => r.url.endsWith('/excel/preview'))
  expect(request?.body).toEqual(expect.objectContaining({ workbook_id: 'official-workbook', item_ids: [item.item_id], rules: expect.objectContaining({ price_factor: '1.1', stock_value: 0 }), edits: [{ item_id: item.item_id, fields: { '商品标题': 'acme widget-006' } }] }))
  expect(screen.getByText('库存: 5 → 0')).toBeInTheDocument()
  const confirm = screen.getByRole('button', { name: '人工确认，按指引官方导入' })
  expect(confirm).toBeDisabled()
  expect(screen.queryByLabelText('上传官方导入结果 Excel')).toBeNull()
  fireEvent.change(screen.getByRole('textbox', { name: '输入确认文字' }), { target: { value: '确认官方导入 1 件' } })
  fireEvent.click(confirm)
  await screen.findByLabelText('上传官方导入结果 Excel')
  expect(requests.some(r => r.url.endsWith('/execute'))).toBe(false)
})
