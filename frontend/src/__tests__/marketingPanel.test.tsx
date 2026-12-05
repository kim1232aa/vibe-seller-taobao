/**
 * 营销面板与错放类目开关：离线渲染（mock 全局 api，不触网）。
 * 组件文案用 t(key, '中文默认值')，空翻译资源下应显示中文默认值。
 */
import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'

const mockApi = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
  patch: vi.fn(),
}))
vi.mock('../api', () => ({ api: mockApi }))

import { MarketingPanel } from '../components/marketing/MarketingPanel'
import {
  CategoryFallbackSettings,
  type CategoryFallbackDecision,
} from '../components/marketing/CategoryFallbackSettings'

const testI18n = i18n.createInstance()
testI18n.use(initReactI18next).init({
  resources: { zh: { translation: {} } },
  lng: 'zh',
  fallbackLng: 'zh',
  interpolation: { escapeValue: false },
})

function wrap(ui: ReactElement) {
  return <I18nextProvider i18n={testI18n}>{ui}</I18nextProvider>
}

const draft = {
  id: 'draft-1',
  store_id: 'store-1',
  kind: 'coupon',
  name: '示例满减券',
  start_at: '2026-12-10T00:00',
  end_at: '2026-12-12T00:00',
  scope: { mode: 'include', item_ids: ['100000000001'] },
  coupon: { amount_off: '10', threshold: '100', total_count: 100 },
  discount: null,
  notes: '',
  status: 'draft',
  preview: null,
  results: [],
  task_id: null,
  created_at: '2026-12-03T00:00:00+00:00',
  updated_at: '2026-12-03T00:00:00+00:00',
  confirmed_at: null,
  confirmed_by: null,
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.get.mockImplementation((url: string) => {
    if (url === '/api/stores') {
      return Promise.resolve([{ id: 'store-1', name: 'acme' }])
    }
    if (url.startsWith('/api/marketing/drafts')) {
      return Promise.resolve({ drafts: [] })
    }
    return Promise.resolve({})
  })
  mockApi.post.mockResolvedValue({ draft })
})

describe('MarketingPanel', () => {
  it('renders the risk notice and store picker', async () => {
    render(wrap(<MarketingPanel />))
    expect(
      screen.getByText(/营销写操作（发券\/折扣\/活动）直接影响线上店铺/),
    ).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByRole('option', { name: 'acme' })).toBeInTheDocument()
    })
  })

  it('creates a coupon draft through the API', async () => {
    render(wrap(<MarketingPanel initialStoreId="store-1" />))
    await waitFor(() => {
      expect(mockApi.get).toHaveBeenCalledWith('/api/stores')
    })
    fireEvent.change(screen.getByLabelText('名称'), {
      target: { value: '示例满减券' },
    })
    fireEvent.change(screen.getByLabelText('开始时间'), {
      target: { value: '2026-12-10T00:00' },
    })
    fireEvent.change(screen.getByLabelText('结束时间'), {
      target: { value: '2026-12-12T00:00' },
    })
    fireEvent.change(screen.getByLabelText('商品 ID（逗号或换行分隔）'), {
      target: { value: '100000000001' },
    })
    fireEvent.click(screen.getByRole('button', { name: '创建草稿' }))
    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith(
        '/api/marketing/drafts',
        expect.objectContaining({
          store_id: 'store-1',
          kind: 'coupon',
          name: '示例满减券',
          coupon: expect.objectContaining({ amount_off: '10' }),
        }),
      )
    })
  })
})

describe('CategoryFallbackSettings', () => {
  it('is off by default and forbids misplacement', () => {
    const onChange = vi.fn()
    render(wrap(
      <CategoryFallbackSettings value={null} onChange={onChange} />,
    ))
    expect(
      screen.getByText(/不会把商品改报为不相干类目来绕过授权/),
    ).toBeInTheDocument()
    const toggle = screen.getByRole('checkbox')
    expect(toggle).not.toBeChecked()
    fireEvent.click(toggle)
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ enabled: true }),
    )
  })

  it('parses whitelist rows into the config', () => {
    const onChange = vi.fn()
    render(wrap(
      <CategoryFallbackSettings value={null} onChange={onChange} />,
    ))
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.change(screen.getByLabelText('授权白名单'), {
      target: { value: '50008888,半身裙,1,,裙;半身裙\n50009999,女包,0,' },
    })
    const last = onChange.mock.calls.at(-1)?.[0]
    expect(last.whitelist).toEqual([
      expect.objectContaining({
        cat_id: '50008888', leaf: true, keywords: ['裙', '半身裙'],
      }),
      expect.objectContaining({ cat_id: '50009999', leaf: false }),
    ])
  })

  it('shows a compliant suggestion and adopts it after human check', () => {
    const onChange = vi.fn()
    const decision: CategoryFallbackDecision = {
      applied: false,
      suggested: true,
      authorized: false,
      rule: 'suggest',
      original_cat_id: '50012345',
      original_cat_name: '连衣裙',
      replacement_cat_id: '50008888',
      replacement_cat_name: '半身裙',
      replacement_cat_name_path: '女装/半身裙',
      reason: '目标类目未获授权；在已授权且匹配商品属性的类目中建议 半身裙，请人工确认后采纳或纠正',
      guidance: '采纳建议前请确认商品确实属于该类目；不符请纠正或申请授权',
      error_code: null,
      candidate_count: 1,
      matched_keywords: ['半身裙'],
      unverified: [],
    }
    render(wrap(
      <CategoryFallbackSettings
        value={{ enabled: true, whitelist: [], presets: [] }}
        onChange={onChange}
        decision={decision}
      />,
    ))
    expect(screen.getByText(/核对结论：/)).toBeInTheDocument()
    expect(screen.getByText(/请人工确认后采纳或纠正/)).toBeInTheDocument()
    expect(screen.getByText(/采纳建议前请确认商品确实属于该类目/)).toBeInTheDocument()
    fireEvent.click(
      screen.getByRole('button', { name: /采纳此类目/ }),
    )
    const last = onChange.mock.calls.at(-1)?.[0]
    expect(last.selected_cat_id).toBe('50008888')
  })
})