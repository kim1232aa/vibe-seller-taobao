/**
 * CompetitorWatchPanel: the risk notice, adding a peer shop, the slow-scan
 * button, the human pause/resume loop, policy clamping notes, and the
 * 新上架/下架/改价 diff buckets.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import type {
  CompetitorDiff,
  CompetitorPolicy,
  CompetitorScanOutcome,
  CompetitorShop,
  CompetitorSnapshot,
} from '../components/competitor/competitorTypes'

const mocks = vi.hoisted(() => ({
  getPolicy: vi.fn(),
  putPolicy: vi.fn(),
  listShops: vi.fn(),
  addShop: vi.fn(),
  scan: vi.fn(),
  humanPage: vi.fn(),
  retry: vi.fn(),
  resume: vi.fn(),
  listSnapshots: vi.fn(),
  getSnapshot: vi.fn(),
  diff: vi.fn(),
}))

vi.mock('../components/competitor/competitorApi', () => ({
  competitorApi: mocks,
}))

import { CompetitorDiffTable } from '../components/competitor/CompetitorDiffTable'
import { CompetitorWatchPanel } from '../components/competitor/CompetitorWatchPanel'

const POLICY: CompetitorPolicy = {
  min_interval_s: 30,
  max_pages: 3,
  page_gap_s: 10,
  challenge_cooldown_s: 1800,
  min_interval_floor_s: 30,
  max_pages_cap: 10,
  page_gap_floor_s: 5,
}

const SHOP: CompetitorShop = {
  key: 'shop-123456',
  shop_id: '123456',
  host: 'shop123456.taobao.com',
  entry_url: 'https://shop123456.taobao.com/search.htm?pageNo=1',
  platform: 'taobao',
  label: 'acme 同行',
  raw_input: '123456',
  template_used: true,
  created_at: '2026-12-01T00:00:00+00:00',
  last_scan_at: null,
  paused: false,
  pause_reason: null,
}

const SNAPSHOT: CompetitorSnapshot = {
  shop_key: 'shop-123456',
  snapshot_id: 'snap-2',
  scanned_at: '2026-12-02T00:00:00+00:00',
  entry_url: SHOP.entry_url,
  shop_id: '123456',
  pages: 1,
  source: 'dom',
  truncated: false,
  challenge: null,
  notes: [],
  item_count: 1,
  items: [
    {
      item_id: '100000000001',
      title: 'acme widget-006',
      price: '¥129.00',
      sold_text: '月销 200+',
      sold: null,
      image: 'https://img.alicdn.com/a.jpg',
      url: 'https://item.taobao.com/item.htm?id=100000000001',
      listed_at: null,
    },
  ],
}

const DIFF: CompetitorDiff = {
  shop_key: 'shop-123456',
  base_snapshot_id: 'snap-1',
  target_snapshot_id: 'snap-2',
  base_scanned_at: '2026-12-01T00:00:00+00:00',
  target_scanned_at: '2026-12-02T00:00:00+00:00',
  added: [
    {
      item_id: '100000000002',
      title: 'acme widget-007',
      price: '¥59.00',
      sold_text: null,
      sold: null,
      image: null,
      url: null,
      listed_at: null,
    },
  ],
  removed: [],
  price_changed: [
    {
      item_id: '100000000001',
      title: 'acme widget-006',
      price: '¥99.00',
      sold_text: null,
      sold: null,
      image: null,
      url: null,
      listed_at: null,
      old_price: '¥129.00',
      new_price: '¥99.00',
      delta: -30,
    },
  ],
  sold_changed: [],
  unchanged_count: 0,
  counts: { added: 1, removed: 0, price_changed: 1, sold_changed: 0 },
  warnings: ['有一次扫描未读完整店铺'],
}

function outcome(
  overrides: Partial<CompetitorScanOutcome> = {},
): CompetitorScanOutcome {
  return {
    ok: true,
    kind: 'ok',
    shop_key: 'shop-123456',
    snapshot: SNAPSHOT,
    diff: DIFF,
    error: null,
    challenge: null,
    pages: 1,
    item_count: 1,
    notes: [],
    ...overrides,
  }
}

beforeEach(async () => {
  await i18n.changeLanguage('zh')
  vi.clearAllMocks()
  mocks.getPolicy.mockResolvedValue({
    policy: POLICY,
    risk_notice: '频繁扫描同行可能触发风控，请控制频率',
    env: {},
  })
  mocks.listShops.mockResolvedValue({
    total: 1,
    risk_notice: '频繁扫描同行可能触发风控，请控制频率',
    items: [SHOP],
  })
  mocks.listSnapshots.mockResolvedValue({
    total: 1,
    items: [
      {
        snapshot_id: 'snap-2',
        scanned_at: SNAPSHOT.scanned_at,
        pages: 1,
        item_count: 1,
        source: 'dom',
        truncated: false,
        challenge: null,
        notes: [],
      },
    ],
  })
  mocks.getSnapshot.mockResolvedValue(SNAPSHOT)
  mocks.addShop.mockResolvedValue({ shop: SHOP, template_used: true, notes: [] })
  mocks.scan.mockResolvedValue(outcome())
  mocks.resume.mockResolvedValue({ shop: { ...SHOP, paused: false } })
  mocks.putPolicy.mockResolvedValue({ policy: POLICY, notes: [] })
  mocks.diff.mockResolvedValue(DIFF)
})

describe('CompetitorWatchPanel', () => {
  it('always shows the risk notice and the loaded shop', async () => {
    render(<CompetitorWatchPanel />)
    expect(
      await screen.findByText('频繁扫描同行可能触发风控，请控制频率'),
    ).toBeInTheDocument()
    expect(await screen.findByText('acme 同行')).toBeInTheDocument()
    expect(screen.getByText('URL 模板未验证')).toBeInTheDocument()
  })

  it('adds a shop and opens its history', async () => {
    render(<CompetitorWatchPanel />)
    await screen.findByText('acme 同行')
    fireEvent.change(
      screen.getByPlaceholderText('粘贴店铺链接（建议"所有宝贝"页）或店铺 ID'),
      { target: { value: '123456' } },
    )
    fireEvent.click(screen.getByRole('button', { name: '添加' }))
    await waitFor(() => expect(mocks.addShop).toHaveBeenCalledWith('123456', ''))
    await waitFor(() => expect(mocks.listSnapshots).toHaveBeenCalledWith('shop-123456'))
  })

  it('runs a scan and renders the diff buckets', async () => {
    render(<CompetitorWatchPanel />)
    await screen.findByText('acme 同行')
    fireEvent.click(screen.getByRole('button', { name: '扫描' }))
    await waitFor(() => expect(mocks.scan).toHaveBeenCalled())
    expect(await screen.findByText('新上架（1）')).toBeInTheDocument()
    expect(screen.getByText('改价（1）')).toBeInTheDocument()
    expect(screen.getByText('对比范围提醒')).toBeInTheDocument()
    expect(screen.getByText('acme widget-007')).toBeInTheDocument()
  })

  it('shows the human pause and only resumes on an explicit click', async () => {
    mocks.listShops.mockResolvedValue({
      total: 1,
      risk_notice: '频繁扫描同行可能触发风控，请控制频率',
      items: [
        { ...SHOP, paused: true, pause_reason: '页面出现拦截/验证标记：安全验证' },
      ],
    })
    mocks.scan.mockResolvedValue(
      outcome({
        ok: false,
        kind: 'paused',
        diff: null,
        challenge: '页面出现拦截/验证标记：安全验证',
        error: '遇到滑块/验证/登录拦截，已暂停',
      }),
    )
    render(<CompetitorWatchPanel />)
    const resumeButton = await screen.findByRole('button', {
      name: '我已人工处理，恢复扫描',
    })
    expect(screen.getByText('已暂停 · 需人工处理')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '扫描' })).toBeDisabled()
    fireEvent.click(resumeButton)
    await waitFor(() => expect(mocks.resume).toHaveBeenCalledWith('shop-123456'))
  })

  it('uses the takeover card to open the stopped scan and retry on demand', async () => {
    const paused = { ...SHOP, paused: true, pause_reason: '安全验证' }
    mocks.listShops
      .mockResolvedValueOnce({ total: 1, items: [SHOP] })
      .mockResolvedValueOnce({ total: 1, items: [paused] })
    mocks.scan.mockResolvedValueOnce({
      ...outcome({ ok: false, kind: 'paused', diff: null }),
      human_required: true, access_status: 'verification_required',
      human_action_hint: '同行请求等待人工确认', takeover_id: 'acme-peer',
    })
    mocks.humanPage.mockResolvedValue({ focused: true })
    mocks.retry.mockResolvedValue(outcome())
    render(<CompetitorWatchPanel storeId="store-acme" />)
    fireEvent.click(await screen.findByRole('button', { name: '扫描' }))
    expect(await screen.findByText('需要页面验证')).toBeInTheDocument()
    expect(screen.getByText('同行请求等待人工确认')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '打开验证页' }))
    await waitFor(() => expect(mocks.humanPage).toHaveBeenCalledWith('acme-peer'))
    expect(mocks.retry).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '重试本次采集' }))
    await waitFor(() => expect(mocks.retry).toHaveBeenCalledWith('acme-peer'))
    expect(await screen.findByText('新上架（1）')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '打开验证页' })).toBeNull()
  })

  it('does not let the AI role confirm a saved pause', async () => {
    mocks.listShops.mockResolvedValue({
      total: 1, items: [{ ...SHOP, paused: true, pause_reason: '安全验证' }],
    })
    render(<CompetitorWatchPanel canTakeOver={false} />)
    expect(await screen.findByText('已暂停 · 需人工处理')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '我已人工处理，恢复扫描' })).toBeNull()
    expect(screen.queryByRole('button', { name: '打开验证页' })).toBeNull()
  })

  it('surfaces policy clamping notes', async () => {
    mocks.putPolicy.mockResolvedValue({
      policy: POLICY,
      notes: ['min_interval_s=1 超出安全范围，已调整为 30'],
    })
    render(<CompetitorWatchPanel />)
    await screen.findByText('acme 同行')
    fireEvent.change(screen.getByPlaceholderText('30'), {
      target: { value: '1' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    expect(
      await screen.findByText('min_interval_s=1 超出安全范围，已调整为 30'),
    ).toBeInTheDocument()
  })

  it('shows the collected public fields and marks a missing 上新时间', async () => {
    render(<CompetitorWatchPanel />)
    await screen.findByText('acme 同行')
    fireEvent.click(screen.getByRole('button', { name: '扫描' }))
    expect(await screen.findByText('月销 200+')).toBeInTheDocument()
    expect(screen.getAllByText('页面未提供').length).toBeGreaterThan(0)
  })
})

describe('CompetitorDiffTable', () => {
  it('switches to the price-change bucket and shows old → new plus delta', () => {
    render(<CompetitorDiffTable diff={DIFF} />)
    fireEvent.click(screen.getByRole('button', { name: '改价（1）' }))
    expect(screen.getByText('¥129.00')).toBeInTheDocument()
    expect(screen.getByText('¥99.00')).toBeInTheDocument()
    expect(screen.getByText('-30.00')).toBeInTheDocument()
  })

  it('renders an empty bucket message', () => {
    render(<CompetitorDiffTable diff={DIFF} />)
    fireEvent.click(screen.getByRole('button', { name: '下架（0）' }))
    expect(screen.getByText('这一类没有变化')).toBeInTheDocument()
  })
})