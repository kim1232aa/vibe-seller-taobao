import { beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'

const mockApi = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), post: vi.fn() }))
vi.mock('../api', () => ({ api: mockApi }))

import { OpenPlatformPanel, VideoUploadChannelSelect } from '../components/settings/OpenPlatformPanel'

const config = {
  platforms: [{
    platform: 'taobao',
    configured: true,
    notice: '仅天猫/企业店可用；淘宝 C 店不支持自研 TOP 接入。',
    fields: {
      app_key: { set: true, masked: '••••-key' },
      app_secret: { set: true, masked: '••••cret' },
      session_key: { set: true, masked: '••••-key' },
    },
    methods: [{ method: 'taobao.item.get', params: { fields: 'num_iid,title' }, required: ['num_iid'], allowed: ['fields', 'num_iid'], warning: '参数未验证' }],
  }],
}

function wrap(ui: React.ReactElement) {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({ lng: 'zh', resources: { zh: { translation: {} } }, interpolation: { escapeValue: false } })
  return render(<I18nextProvider i18n={inst}>{ui}</I18nextProvider>)
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.get.mockResolvedValue(config)
  mockApi.put.mockResolvedValue(config.platforms[0])
  mockApi.post.mockResolvedValue({ ok: true, data: { item: { title: 'widget-006' } } })
})

it('shows eligibility, keeps masks out of values, and clears saved secrets from the form', async () => {
  wrap(<OpenPlatformPanel isAdmin />)
  await screen.findByText(/仅天猫\/企业店可用/)
  const secret = screen.getByLabelText('AppSecret')
  expect(secret).toHaveValue('')
  fireEvent.change(secret, { target: { value: 'example-new-secret' } })
  fireEvent.click(screen.getByRole('button', { name: '保存凭证' }))
  await waitFor(() => expect(mockApi.put).toHaveBeenCalledWith('/api/open-platform/config/taobao', { app_secret: 'example-new-secret' }))
  await waitFor(() => expect(secret).toHaveValue(''))
  expect(screen.getByRole('status')).toHaveTextContent('已保存')
})

it('submits explicit read parameters and displays gateway failures', async () => {
  wrap(<OpenPlatformPanel isAdmin />)
  await screen.findByLabelText('只读方法')
  fireEvent.change(screen.getByLabelText('查询参数（JSON）'), { target: { value: '{"fields":"num_iid,title","num_iid":"100000000001"}' } })
  fireEvent.click(screen.getByRole('button', { name: '执行只读查询' }))
  expect(await screen.findByText(/widget-006/)).toBeInTheDocument()
  expect(mockApi.post).toHaveBeenLastCalledWith('/api/open-platform/taobao/read', { method: 'taobao.item.get', params: { fields: 'num_iid,title', num_iid: '100000000001' } })
  mockApi.post.mockRejectedValueOnce(Object.assign(new Error('Request failed (502)'), { detail: { message: '权限不足，请重新授权' } }))
  fireEvent.click(screen.getByRole('button', { name: '测试连通性' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('权限不足')
})

it('restricts credential changes and queries to administrators', async () => {
  wrap(<OpenPlatformPanel isAdmin={false} />)
  await screen.findByText(/仅天猫\/企业店可用/)
  expect(screen.queryByLabelText('AppSecret')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '执行只读查询' })).not.toBeInTheDocument()
})

it('exposes the page default and explicitly selects direct upload', () => {
  const onChange = vi.fn()
  wrap(<VideoUploadChannelSelect value="page" onChange={onChange} />)
  const select = screen.getByLabelText('视频上传通道')
  expect(select).toHaveValue('page')
  fireEvent.change(select, { target: { value: 'direct' } })
  expect(onChange).toHaveBeenCalledWith('direct')
  expect(screen.getByText(/直连失败会直接报错/)).toBeInTheDocument()
})
