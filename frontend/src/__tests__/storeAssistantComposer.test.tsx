import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { CreateTaskModal } from '../components/CreateTaskModal'
import { makeStore } from '../test/factories'

beforeEach(async () => { await i18n.changeLanguage('zh') })

it('lets a seller send text and an attachment directly from the home composer', async () => {
  const submit = vi.fn().mockResolvedValue(undefined)
  const close = vi.fn()
  render(<CreateTaskModal inline selectedStore={makeStore({ name: '示例店' })} storeName="示例店" showAllTasks={false} onSubmit={submit} onClose={close} />)
  const prompt = screen.getByRole('textbox', { name: '给店铺助手发消息' })
  const send = screen.getByRole('button', { name: '发送' })
  expect(send).toBeDisabled()
  fireEvent.change(prompt, { target: { value: '先找出缺少主图的商品' } })
  const file = new File(['sku'], 'items.csv', { type: 'text/csv' })
  fireEvent.change(screen.getByLabelText('添加附件'), { target: { files: [file] } })
  expect(screen.getByText('items.csv')).toBeVisible()
  fireEvent.keyDown(prompt, { key: 'Enter', ctrlKey: true, isComposing: true })
  expect(submit).not.toHaveBeenCalled()
  fireEvent.click(send)
  await waitFor(() => expect(submit).toHaveBeenCalledExactlyOnceWith('', '先找出缺少主图的商品', [expect.objectContaining({ file })], undefined, undefined, undefined))
})

it('offers Pinduoduo spreadsheet work without implying a Qianniu connection or sending a task', () => {
  const submit = vi.fn()
  render(<CreateTaskModal inline selectedStore={makeStore({ platforms: ['pdd'], platform_countries: { pdd: ['CN'] } })} storeName="拼多多测试店" showAllTasks={false} onSubmit={submit} onClose={() => {}} />)
  const prompt = screen.getByRole('textbox', { name: '给店铺助手发消息' })
  expect(prompt.getAttribute('placeholder')).not.toMatch(/千牛|3:4/)
  fireEvent.click(screen.getByRole('button', { name: '复盘退款原因' }))
  expect((prompt as HTMLTextAreaElement).value).toContain('退款')
  expect((prompt as HTMLTextAreaElement).value).toContain('表')
  expect(prompt).toHaveFocus()
  expect(submit).not.toHaveBeenCalled()
})

it('updates the suggested work when the merchant selects one platform in a mixed store', () => {
  const store = makeStore({ platforms: ['taobao', 'pdd'], platform_countries: { pdd: ['CN'], taobao: ['CN'] } })
  render(<CreateTaskModal inline selectedStore={store} storeName="混合店" showAllTasks={false} onSubmit={vi.fn()} onClose={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: '模型与任务选项' }))
  fireEvent.change(screen.getByRole('combobox', { name: /平台/ }), { target: { value: 'taobao' } })
  expect(screen.getByRole('button', { name: '盘点缺失主图' })).toBeVisible()
  fireEvent.change(screen.getByRole('combobox', { name: /平台/ }), { target: { value: 'pdd' } })
  expect(screen.queryByRole('button', { name: '盘点缺失主图' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '复盘退款原因' })).toBeVisible()
})

it('keeps the message when AI setup interrupts and allows retry without retyping', async () => {
  const ready = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
  const submit = vi.fn().mockResolvedValue(undefined)
  render(<CreateTaskModal inline beforeSubmit={ready} selectedStore={null} storeName={undefined} showAllTasks onSubmit={submit} onClose={() => {}} />)
  const prompt = screen.getByRole('textbox', { name: '给店铺助手发消息' })
  fireEvent.change(prompt, { target: { value: '整理商品清单' } })
  fireEvent.keyDown(prompt, { key: 'Enter', metaKey: true })
  await waitFor(() => expect(ready).toHaveBeenCalledTimes(1))
  expect(submit).not.toHaveBeenCalled()
  expect(prompt).toHaveValue('整理商品清单')
  fireEvent.click(screen.getByRole('button', { name: '发送' }))
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(1))
})
