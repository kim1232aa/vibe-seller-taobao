/**
 * CrossPlatformCollectCard: JD/Kuaishou read-only collect, the unverified
 * warnings, the explicit price unit for KS, and opening the persisted record
 * in the existing publish-preview panel.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import type { CrossPlatformCollectResult } from '../components/competitor/competitorTypes'

const mocks = vi.hoisted(() => ({
  support: vi.fn(),
  collect: vi.fn(),
  humanPage: vi.fn(),
  retry: vi.fn(),
  getRecord: vi.fn(),
}))

vi.mock('../components/competitor/competitorApi', () => ({
  crossPlatformApi: {
    support: mocks.support, collect: mocks.collect,
    humanPage: mocks.humanPage, retry: mocks.retry,
  },
}))
vi.mock('../api', () => ({
  collectApi: { getRecord: mocks.getRecord },
}))
vi.mock('../components/collect/CollectedItemDetailPanel', () => ({
  CollectedItemDetailPanel: ({ record }: { record: { id: string } }) => (
    <div data-testid="publish-preview">{record.id}</div>
  ),
}))

import { CrossPlatformCollectCard } from '../components/competitor/CrossPlatformCollectCard'

const JD_RESULT: CrossPlatformCollectResult = {
  record_id: 'rec-jd-1',
  platform: 'jd',
  item_id: '100000000001',
  source_url: 'https://item.jd.com/100000000001.html',
  canonical_url: 'https://item.jd.com/100000000001.html',
  store_id: null,
  store_name: null,
  collected_at: '2026-12-03T00:00:00+00:00',
  detail: {
    title: 'acme widget-006',
    price: '499.00',
    images: ['https://img14.360buyimg.com/n1/jfs/t1/a.jpg'],
    skus: [{ skuId: '100000000002' }],
    desc: { images: ['https://img14.360buyimg.com/n1/jfs/t1/d.jpg'] },
  },
  published_stores: [],
  notes: [],
}

const KS_RESULT: CrossPlatformCollectResult = {
  ...JD_RESULT,
  record_id: 'rec-ks-1',
  platform: 'kuaishou',
  item_id: '16231231243212',
  detail: {
    title: 'acme 快手商品',
    price: '9900',
    images: ['https://u1-203.ecukwai.com/a.jpg'],
    skus: [],
    desc: { images: [] },
  },
  notes: ['快手返回字段与价格单位未验证，发布前请人工核对'],
}

beforeEach(async () => {
  await i18n.changeLanguage('zh')
  vi.clearAllMocks()
  mocks.support.mockResolvedValue({
    platforms: [
      {
        platform: 'jd',
        label: '京东',
        route: '被动监听',
        verified_fields: true,
        notes: '2026 版字段已核实',
      },
      {
        platform: 'kuaishou',
        label: '快手小店',
        route: '被动监听',
        verified_fields: false,
        notes: '返回字段结构未验证',
      },
    ],
    risk_notice: '不伪造 h5st / __NS_hxfalcon / kww 签名，不绕过风控',
  })
  mocks.collect.mockResolvedValue(JD_RESULT)
  mocks.getRecord.mockResolvedValue({ id: 'rec-jd-1' })
})

describe('CrossPlatformCollectCard', () => {
  it('states the no-forgery route and each platform verification status', async () => {
    render(<CrossPlatformCollectCard />)
    expect(
      await screen.findByText(
        '不伪造 h5st / __NS_hxfalcon / kww 签名，不绕过风控',
      ),
    ).toBeInTheDocument()
    expect(screen.getByText('字段已核实')).toBeInTheDocument()
    expect(screen.getByText('字段未验证')).toBeInTheDocument()
  })

  it('collects a JD link and shows the public fields', async () => {
    render(<CrossPlatformCollectCard />)
    fireEvent.change(
      screen.getByPlaceholderText('粘贴京东 item.jd.com 或快手小店商品链接'),
      { target: { value: 'https://item.jd.com/100000000001.html' } },
    )
    fireEvent.click(screen.getByRole('button', { name: '采集' }))
    await waitFor(() => expect(mocks.collect).toHaveBeenCalled())
    expect(mocks.collect.mock.calls[0][0]).toMatchObject({
      url: 'https://item.jd.com/100000000001.html',
      price_unit: 'yuan',
    })
    expect(await screen.findByText('acme widget-006')).toBeInTheDocument()
    expect(screen.getByText('价格：499.00')).toBeInTheDocument()
    expect(screen.getByText('采集记录：rec-jd-1')).toBeInTheDocument()
  })

  it('offers the explicit price unit for Kuaishou and warns it is unverified', async () => {
    mocks.collect.mockResolvedValue(KS_RESULT)
    render(<CrossPlatformCollectCard />)
    fireEvent.change(
      screen.getByPlaceholderText('粘贴京东 item.jd.com 或快手小店商品链接'),
      {
        target: {
          value:
            'https://app.kwaixiaodian.com/merchant/shop/detail?itemId=16231231243212',
        },
      },
    )
    const unit = await screen.findByDisplayValue('价格按元（默认）')
    fireEvent.change(unit, { target: { value: 'fen' } })
    fireEvent.click(screen.getByRole('button', { name: '采集' }))
    await waitFor(() => expect(mocks.collect).toHaveBeenCalled())
    expect(mocks.collect.mock.calls[0][0].price_unit).toBe('fen')
    expect(
      await screen.findByText('快手返回字段与价格单位未验证，发布前请人工核对'),
    ).toBeInTheDocument()
  })

  it('opens the persisted record in the publish preview panel', async () => {
    render(<CrossPlatformCollectCard />)
    fireEvent.change(
      screen.getByPlaceholderText('粘贴京东 item.jd.com 或快手小店商品链接'),
      { target: { value: 'https://item.jd.com/100000000001.html' } },
    )
    fireEvent.click(screen.getByRole('button', { name: '采集' }))
    const preview = await screen.findByRole('button', { name: '打开发布预览' })
    fireEvent.click(preview)
    await waitFor(() => expect(mocks.getRecord).toHaveBeenCalledWith('rec-jd-1'))
    expect(await screen.findByTestId('publish-preview')).toHaveTextContent(
      'rec-jd-1',
    )
  })

  it('shows the shared login card instead of treating a blocked run as a saved record', async () => {
    mocks.collect.mockResolvedValue({
      ok: false, human_required: true, access_status: 'login_required',
      human_action_hint: '请人工登录访客页', takeover_id: 'acme-cross',
    })
    mocks.humanPage.mockResolvedValue({ focused: true })
    mocks.retry.mockResolvedValue(JD_RESULT)
    const onCollected = vi.fn()
    render(<CrossPlatformCollectCard onCollected={onCollected} />)
    fireEvent.change(
      screen.getByPlaceholderText('粘贴京东 item.jd.com 或快手小店商品链接'),
      { target: { value: 'https://item.jd.com/100000000099.html' } },
    )
    fireEvent.click(screen.getByRole('button', { name: '采集' }))
    expect(await screen.findByText('需要登录')).toBeInTheDocument()
    expect(screen.getByText('请人工登录访客页')).toBeInTheDocument()
    expect(onCollected).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '打开验证页' }))
    await waitFor(() => expect(mocks.humanPage).toHaveBeenCalledWith('acme-cross'))
    expect(mocks.retry).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '重试本次采集' }))
    await waitFor(() => expect(mocks.retry).toHaveBeenCalledWith('acme-cross'))
    expect(await screen.findByRole('button', { name: '打开发布预览' })).toBeInTheDocument()
    expect(onCollected).toHaveBeenCalledWith('rec-jd-1')
  })

  it('surfaces a collect failure instead of pretending it worked', async () => {
    mocks.collect.mockRejectedValue(new Error('没有可用的浏览器会话'))
    render(<CrossPlatformCollectCard />)
    fireEvent.change(
      screen.getByPlaceholderText('粘贴京东 item.jd.com 或快手小店商品链接'),
      { target: { value: 'https://item.jd.com/100000000001.html' } },
    )
    fireEvent.click(screen.getByRole('button', { name: '采集' }))
    expect(
      await screen.findByText('没有可用的浏览器会话'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '打开发布预览' })).toBeNull()
  })
})