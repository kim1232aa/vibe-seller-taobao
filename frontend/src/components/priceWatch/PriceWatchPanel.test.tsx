import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import i18n from '../../i18n'
import { api } from '../../api'
import { PriceWatchPanel } from './PriceWatchPanel'

const watch = {
  id: 'watch-acme', owner_id: 'u-acme', label: 'widget-006',
  url: 'https://item.taobao.com/item.htm?id=100000000001',
  threshold_percent: '5', interval_minutes: 60, price_selector: '',
  notify_bot_id: '', paused: false, status: 'ok', last_error: '',
  last_price: '100', last_checked_at: '2026-11-01T00:00:00+00:00',
}

function server(paused = false) {
  let watches = [{ ...watch, paused, status: paused ? 'human_required' : 'ok' }]
  vi.spyOn(api, 'get').mockImplementation(async url => {
    if (url.endsWith('/bots')) return { items: [] }
    if (url.endsWith('/alerts')) return { items: [{
      id: 'alert-acme', watch_id: watch.id, label: watch.label,
      old_price: '100', new_price: '90', change_percent: '-10',
      acknowledged: false, notification_status: 'failed',
    }] }
    if (url.endsWith('/history')) return { items: [{
      price: '100', basis: 'public', observed_at: '2026-11-01T00:00:00Z',
    }] }
    return { items: watches }
  })
  vi.spyOn(api, 'post').mockImplementation(async (url, body) => {
    if (url === '/api/price-watch') {
      watches = [{ ...watch, ...(body as object) }]
      return watches[0]
    }
    if (url.endsWith('/human-page')) return { shown: true, message: '请人工完成验证' }
    return watches[0]
  })
  vi.spyOn(api, 'patch').mockImplementation(async (_url, body) => {
    watches = [{ ...watches[0], ...(body as object) }]
    return watches[0]
  })
}

beforeEach(async () => {
  await i18n.changeLanguage('zh')
})

afterEach(() => vi.restoreAllMocks())

it('shows alert delivery failure and a persistent price history', async () => {
  server()
  render(<PriceWatchPanel />)
  expect(await screen.findByText('widget-006')).toBeInTheDocument()
  expect(screen.getByText('通知发送失败')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '历史台账' }))
  const history = await screen.findByRole('region', { name: /价格台账/ })
  expect(within(history).getByText('100')).toBeInTheDocument()
})

it('saves editable threshold and interval without triggering a scrape', async () => {
  server()
  render(<PriceWatchPanel />)
  fireEvent.click(await screen.findByRole('button', { name: '编辑设置' }))
  const form = screen.getByRole('form', { name: '监控设置' })
  fireEvent.change(within(form).getByLabelText('预警阈值（%）'), { target: { value: '8' } })
  fireEvent.change(within(form).getByLabelText('检查间隔（分钟）'), { target: { value: '30' } })
  fireEvent.click(within(form).getByRole('button', { name: '保存设置' }))
  await waitFor(() => expect(screen.getByText(/> 8%/)).toBeInTheDocument())
  expect(api.post).not.toHaveBeenCalled()
})

it('keeps a challenge paused until the explicit resume action', async () => {
  server(true)
  render(<PriceWatchPanel />)
  expect(await screen.findByText('待人工验证')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '立即检查' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '打开验证页' }))
  expect(await screen.findByText('请人工完成验证')).toBeInTheDocument()
  expect(api.patch).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '人工处理后恢复' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '立即检查' })).toBeEnabled())
})
