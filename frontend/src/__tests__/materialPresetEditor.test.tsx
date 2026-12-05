import { afterEach, expect, it, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import '../i18n'
import { api } from '../api'
import { materialCenterApi } from '../materialCenterApi'
import { MaterialCenterWorkbench } from '../views/MaterialCenterWorkbench'
import { makeStore } from '../test/factories'

const defaults = [
  { slot_id: 'detail_02', kind: 'detail' as const, index: 2, title: '实测演示', desc: '', template: '展示 {pain_test}\n保留真实颜色', is_custom: false },
  { slot_id: 'detail_03', kind: 'detail' as const, index: 3, title: '材质分层', desc: '', template: '展示 {layers}', is_custom: false },
]
const root = '/api/stores/example-shop/material-center/presets'

async function openEditor() {
  let presets = defaults.map(p => ({ ...p }))
  const catalog = vi.spyOn(materialCenterApi, 'getPresets').mockImplementation(async () => ({ presets, style_presets: {} }))
  const put = vi.spyOn(api, 'put').mockImplementation(async (url, body) => {
    const match = presets.find(p => `${root}/${p.slot_id}` === url)
    if (!match || !body || typeof body !== 'object' || !('template' in body)) throw new Error('unexpected preset')
    const saved = { ...match, template: String(body.template), is_custom: true }
    presets = presets.map(p => p === match ? saved : p)
    return { preset: saved }
  })
  const del = vi.spyOn(api, 'del').mockImplementation(async url => {
    presets = presets.map((p, i) => url === `${root}/all` || url === `${root}/${p.slot_id}` ? { ...defaults[i] } : p)
    return { presets }
  })
  vi.spyOn(materialCenterApi, 'getAiModels').mockRejectedValue(new Error('models offline'))
  vi.spyOn(materialCenterApi, 'getItems').mockResolvedValue({ items: [], total: 0, counts: { total: 0, missing_copy: 0, missing_white_bg: 0, missing_scene: 0, missing_transparent: 0, pending_human_review: 0, ready: 0, done: 0 } })
  render(<MaterialCenterWorkbench store={makeStore({ id: 'example-shop', platforms: ['taobao'] })} />)
  fireEvent.click(screen.getByText(/场景图高级选项/))
  await screen.findByRole('option', { name: '实测演示' })
  const select = screen.getByRole('combobox', { name: /构图预设/ })
  fireEvent.change(select, { target: { value: 'detail_02' } })
  fireEvent.click(screen.getByText('编辑预设模板'))
  const template = screen.getByRole('textbox', { name: '模板全文' })
  return { put, del, catalog, template, select }
}

afterEach(() => vi.restoreAllMocks())

it('shows full text, saves the active slot and refreshes the selector even when model discovery is offline', async () => {
  const { put, catalog, template, select } = await openEditor()
  expect(template).toHaveValue(defaults[0].template)
  const before = catalog.mock.calls.length
  fireEvent.change(template, { target: { value: '自定义 {pain_test}\n自然光' } })
  fireEvent.click(screen.getByRole('button', { name: '保存模板' }))
  await screen.findByRole('option', { name: /实测演示.*已自定义/ })
  expect(select).toHaveValue('detail_02')
  expect(put).toHaveBeenCalledWith(`${root}/detail_02`, expect.objectContaining({ template: '自定义 {pain_test}\n自然光', kind: 'detail' }))
  expect(catalog.mock.calls.length).toBeGreaterThan(before)
  expect(template).toHaveValue('自定义 {pain_test}\n自然光')
})

it('requires separate confirmations before resetting one template or all stores’ overrides', async () => {
  const { del, template, select } = await openEditor()
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  fireEvent.change(template, { target: { value: '一条草稿' } })
  fireEvent.click(screen.getByRole('button', { name: '恢复当前预设' }))
  expect(confirm.mock.lastCall?.[0]).toMatch(/实测演示/)
  expect(del).not.toHaveBeenCalled()
  expect(template).toHaveValue('一条草稿')
  confirm.mockReturnValue(true)
  fireEvent.click(screen.getByRole('button', { name: '恢复当前预设' }))
  await waitFor(() => expect(template).toHaveValue(defaults[0].template))
  expect(del).toHaveBeenCalledWith(`${root}/detail_02`)
  fireEvent.change(select, { target: { value: 'detail_03' } })
  const other = screen.getByRole('textbox', { name: '模板全文' })
  fireEvent.change(other, { target: { value: '另一草稿' } })
  confirm.mockReturnValue(false)
  fireEvent.click(screen.getByRole('button', { name: '全部恢复出厂' }))
  expect(confirm.mock.lastCall?.[0]).toMatch(/所有店铺/)
  expect(del).not.toHaveBeenCalledWith(`${root}/all`)
  expect(other).toHaveValue('另一草稿')
  confirm.mockReturnValue(true)
  fireEvent.click(screen.getByRole('button', { name: '全部恢复出厂' }))
  await waitFor(() => expect(other).toHaveValue(defaults[1].template))
  expect(del).toHaveBeenCalledWith(`${root}/all`)
})

it('keeps separate drafts across slot changes and saves them together with a single bulk request', async () => {
  const { put, template, select, catalog } = await openEditor()
  fireEvent.change(template, { target: { value: '修改动作 {pain_test}' } })
  fireEvent.change(select, { target: { value: 'detail_03' } })
  expect(template).toHaveValue(defaults[1].template)
  fireEvent.change(template, { target: { value: '修改分层 {layers}' } })
  fireEvent.change(select, { target: { value: 'detail_02' } })
  expect(template).toHaveValue('修改动作 {pain_test}')
  const saved = defaults.map((p, i) => ({ ...p, template: ['修改动作 {pain_test}', '修改分层 {layers}'][i], is_custom: true }))
  put.mockResolvedValueOnce({ presets: saved })
  catalog.mockResolvedValue({ presets: saved, style_presets: {} })
  fireEvent.click(screen.getByRole('button', { name: /保存全部修改/ }))
  await screen.findByRole('option', { name: /材质分层.*已自定义/ })
  expect(put).toHaveBeenCalledWith(root, { presets: [
    { slot_id: 'detail_02', template: '修改动作 {pain_test}', kind: 'detail' },
    { slot_id: 'detail_03', template: '修改分层 {layers}', kind: 'detail' },
  ] })
  expect(put).toHaveBeenCalledTimes(1)
})

it('uses the saved result if reload fails and exposes a read-only retry instead of repeating the save', async () => {
  const { put, catalog, template } = await openEditor()
  catalog.mockRejectedValueOnce(new Error('读取暂时失败'))
  fireEvent.change(template, { target: { value: '服务器接受的模板' } })
  fireEvent.click(screen.getByRole('button', { name: '保存模板' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/已接受修改.*无需再次保存/)
  expect(template).toHaveValue('服务器接受的模板')
  fireEvent.click(screen.getByRole('button', { name: '刷新预设' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: '刷新预设' })).toBeNull())
  expect(screen.queryByRole('alert')).toBeNull()
  expect(put).toHaveBeenCalledTimes(1)
})

it('rejects blank text locally and keeps the draft when saving fails', async () => {
  const { put, template } = await openEditor()
  const save = screen.getByRole('button', { name: '保存模板' })
  fireEvent.change(template, { target: { value: '   ' } })
  fireEvent.click(save)
  expect(put).not.toHaveBeenCalled()
  expect(screen.getByRole('alert')).toHaveTextContent(/模板.*不能.*空/)
  fireEvent.change(template, { target: { value: '保留我的修改' } })
  put.mockRejectedValueOnce(new Error('保存失败，网络不可用'))
  fireEvent.click(save)
  expect(await screen.findByRole('alert')).toHaveTextContent(/网络不可用/)
  expect(template).toHaveValue('保留我的修改')
})
