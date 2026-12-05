import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import i18n from '../../i18n'
import { api } from '../../api'
import { MerchantMediaPanel } from './MerchantMediaPanel'

beforeEach(async () => { await i18n.changeLanguage('zh') })

const base = '/api/stores/example-store/merchant-media'

function setup(bound = true) {
  const get = vi.spyOn(api, 'get').mockImplementation(async url => {
    if (url.endsWith('/capabilities')) return {
      quota: { store_bound: bound, default_warn_at: 80 },
      crop: { available: true, max_bytes: 20 * 1024 ** 2, max_output_width: 3000 },
      video_reuse: { adapter_configured: bound, max_bytes: 500 * 1024 ** 2 },
    }
    if (url.endsWith('/quota?warn_at=75')) return {
      used: '768M', total: '1G', remaining: '256M', usage_percent: 75, warn_at: 75, status: 'warning',
    }
    throw new Error('unexpected GET')
  })
  render(<MerchantMediaPanel storeId="example-store" />)
  return get
}

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('queries capacity only after an explicit refresh and shows a threshold warning', async () => {
  const get = setup()
  const threshold = await screen.findByLabelText('容量提醒阈值（%）')
  fireEvent.change(threshold, { target: { value: '75' } })
  expect(get).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: '查询图片空间' }))
  expect(await screen.findByText('768M')).toBeInTheDocument()
  expect(await screen.findByText('使用量已达 75% 提醒阈值。')).toBeInTheDocument()
})

it('keeps local crop available when platform capabilities are not configured', async () => {
  setup(false)
  await screen.findByText('当前店铺尚未配置图片容量查询的店铺绑定。')
  expect(screen.getByRole('button', { name: '查询图片空间' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '检查同店视频复用' })).toBeDisabled()
  expect(screen.getByLabelText('选择 JPG、PNG 或 WebP 图片')).toBeEnabled()
})

it('sends multipart files only to the local crop and read-only video check endpoints', async () => {
  setup()
  class TestURL extends URL {
    static createObjectURL = vi.fn(() => 'blob:crop')
    static revokeObjectURL = vi.fn()
  }
  vi.stubGlobal('URL', TestURL)
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    expect(init.method).toBe('POST')
    expect(init.body).toBeInstanceOf(FormData)
    const form = init.body as FormData
    const file = form.get('file') as File
    if (url === `${base}/crop`) {
      expect(file.name).toBe('image.png')
      expect(form.get('output_width')).toBe('300')
      return new Response('fixture', {
        headers: { 'Content-Type': 'image/png', 'X-Image-Width': '300', 'X-Image-Height': '400' },
      })
    }
    expect(url).toBe(`${base}/video/reuse-check`)
    expect(file.name).toBe('local.mp4')
    return Response.json({ status: 'reused', video_id: 'example-video' })
  })
  vi.stubGlobal('fetch', fetcher)
  const image = await screen.findByLabelText('选择 JPG、PNG 或 WebP 图片')
  fireEvent.change(image, { target: { files: [new File(['fixture'], 'image.png')] } })
  fireEvent.change(screen.getByLabelText('输出宽度（可选，留空自动）'), { target: { value: '300' } })
  fireEvent.click(screen.getByRole('button', { name: '裁切图片' }))
  expect(await screen.findByText('输出尺寸：300 × 400 px')).toBeInTheDocument()
  expect(await screen.findByRole('link', { name: '下载裁切图' })).toHaveAttribute('download', 'crop-3x4.png')
  fireEvent.change(screen.getByLabelText('选择本地视频'), { target: { files: [new File(['fixture'], 'local.mp4')] } })
  fireEvent.click(screen.getByRole('button', { name: '检查同店视频复用' }))
  expect(await screen.findByText('平台已再次确认同店视频可复用：example-video。未上传或绑定。')).toBeInTheDocument()
  expect(fetcher).toHaveBeenCalledTimes(2)
})
