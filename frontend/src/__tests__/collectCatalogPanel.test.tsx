/**
 * CollectCatalogPanel: the authorization notice, the truthful source statuses
 * (missing upstream recipe stays visible), metric browsing with export, and the
 * per-store coverage plan.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import type {
  CatalogPayload,
  CoveragePlan,
  CoverageSummary,
} from '../components/collectCatalog/types'

const mocks = vi.hoisted(() => ({
  getCatalog: vi.fn(),
  execute: vi.fn(),
  humanPage: vi.fn(),
  retry: vi.fn(),
  validate: vi.fn(),
  getCoverage: vi.fn(),
  planCoverage: vi.fn(),
  importCoverage: vi.fn(),
  queryCoverageRecords: vi.fn(),
  catalogExportUrl: vi.fn(),
  coverageExportUrl: vi.fn(),
  downloadFile: vi.fn(),
}))

vi.mock('../components/collectCatalog/collectCatalogApi', () => ({
  collectCatalogApi: {
    getCatalog: mocks.getCatalog,
    execute: mocks.execute,
    humanPage: mocks.humanPage,
    retry: mocks.retry,
    validate: mocks.validate,
    getCoverage: mocks.getCoverage,
    planCoverage: mocks.planCoverage,
    importCoverage: mocks.importCoverage,
    queryCoverageRecords: mocks.queryCoverageRecords,
    catalogExportUrl: mocks.catalogExportUrl,
    coverageExportUrl: mocks.coverageExportUrl,
    getCatalogExportUrl: mocks.catalogExportUrl,
  },
  downloadFile: mocks.downloadFile,
}))

import { CollectCatalogPanel } from '../components/collectCatalog'

const DOMAINS = [
  {
    id: '经营总览',
    label: '经营总览',
    allowed_for_collection: true,
    metric_count: 28,
    verified_metric_count: 0,
    unverified_metric_count: 0,
    missing_recipe_metric_count: 28,
    recipe_count: 2,
    verified_recipe_count: 1,
    unverified_recipe_count: 1,
  },
  {
    id: '商品供给',
    label: '商品供给',
    allowed_for_collection: true,
    metric_count: 165,
    verified_metric_count: 134,
    unverified_metric_count: 0,
    missing_recipe_metric_count: 31,
    recipe_count: 13,
    verified_recipe_count: 11,
    unverified_recipe_count: 2,
  },
]

const PAYLOAD: CatalogPayload = {
  platform: 'taobao',
  info: {
    ready: true,
    version: 1,
    note: '目录说明',
    total_metrics: 1853,
    platforms: {
      taobao: {
        label: '淘宝',
        metric_count: 933,
        assigned_metric_count: 861,
        unassigned_metric_count: 72,
        excluded_extra_domain_metrics: { 竞争洞察: 78 },
        source_count: 30,
        recipe_count: 16,
        verified_recipe_count: 13,
        unverified_recipe_count: 3,
        source_status_counts: {
          verified: 13,
          unverified: 1,
          missing_upstream_recipe: 15,
          manual_only: 1,
        },
        domains: DOMAINS,
      },
    },
  },
  domains: DOMAINS,
  sources: [
    {
      src_id: 'rpa_tb_shop_overview',
      platform: 'taobao',
      name: '淘宝生意参谋店铺概览30天趋势',
      type: 'rpa',
      origin: 'upstream_catalog',
      recipe_id: 'tb_shop_overview',
      recipe_exists: true,
      verified: true,
      needs_params: false,
      has_download: false,
      status: 'verified',
      status_label: '已校准可用',
      metric_count: 61,
      domains: ['经营总览'],
    },
    {
      src_id: 'rpa_tb_shop_core_daily',
      platform: 'taobao',
      name: 'SYCM 30-day store statistic table download',
      type: 'rpa',
      origin: 'upstream_catalog',
      recipe_id: 'tb_shop_core_daily',
      recipe_exists: false,
      verified: false,
      needs_params: false,
      has_download: false,
      status: 'missing_upstream_recipe',
      status_label: '上游缺配方（闭源）',
      metric_count: 60,
      domains: ['经营总览'],
    },
    {
      src_id: 'taobao_product_product_monitoring',
      platform: 'taobao',
      name: '淘宝公开商品监控（手动导入）',
      type: 'manual',
      origin: 'upstream_catalog',
      recipe_id: null,
      recipe_exists: false,
      verified: false,
      needs_params: false,
      has_download: false,
      status: 'manual_only',
      status_label: '仅人工导入',
      metric_count: 0,
      domains: [],
    },
  ],
  total: 1,
  returned: 1,
  offset: 0,
  limit: 50,
  truncated: false,
  metrics: [
    {
      metric_id: 'tb_store_日报_支付金额',
      platform: 'taobao',
      name: '店铺支付金额',
      domain: '经营总览',
      measure: 'amount',
      time: 'day',
      fields: ['store_id', 'biz_date'],
      src: 'rpa_tb_shop_core_daily',
      scope: 'internal',
      source_name: 'SYCM 30-day store statistic table download',
      recipe_id: 'tb_shop_core_daily',
      recipe_exists: false,
      verified: false,
      source_status: 'missing_upstream_recipe',
      status_label: '上游缺配方（闭源）',
      has_metadata: true,
    },
  ],
}

const COVERAGE: CoverageSummary = {
  store_id: 'store-acme',
  store_name: 'acme 淘宝店',
  platform: 'taobao',
  updated_at: '2026-12-01T00:00:00Z',
  total_records: 2,
  domains: [
    {
      domain: '经营总览',
      ranges: [{ start: '2026-11-01', end: '2026-11-07' }],
      covered_days: 7,
      record_count: 2,
      catalog_metric_count: 28,
      verified_recipe_count: 1,
    },
  ],
  recent_imports: [],
}

const PLAN: CoveragePlan = {
  status: 'COLLECTION_REQUIRED',
  store_id: 'store-acme',
  store_name: 'acme 淘宝店',
  platform: 'taobao',
  requested: {
    start: '2026-11-01',
    end: '2026-11-30',
    days: 30,
    domains: ['经营总览'],
  },
  awaitCollect: [
    {
      domain: '经营总览',
      platform: 'taobao',
      missing: [{ start: '2026-11-08', end: '2026-11-30' }],
      missingDays: 23,
      metricCount: 28,
      recipeCount: 2,
      verifiedRecipeCount: 1,
    },
  ],
}

const STORES = [
  {
    id: 'store-acme',
    name: 'acme 淘宝店',
    browser_backend: 'chrome',
    browser_config: {},
    ziniao_account_id: null,
    browser_oauth: null,
    platforms: ['taobao'],
    countries: ['CN'],
    platform_countries: {},
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
  {
    id: 'store-other',
    name: 'Other marketplace',
    browser_backend: 'chrome',
    browser_config: {},
    ziniao_account_id: null,
    browser_oauth: null,
    platforms: ['amazon'],
    countries: ['US'],
    platform_countries: {},
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
]

beforeEach(() => {
  vi.clearAllMocks()
  mocks.getCatalog.mockResolvedValue(PAYLOAD)
  mocks.getCoverage.mockResolvedValue(COVERAGE)
  mocks.planCoverage.mockResolvedValue(PLAN)
  mocks.queryCoverageRecords.mockResolvedValue({
    store_id: 'store-acme',
    platform: 'taobao',
    count: 0,
    returned: 0,
    truncated: false,
    rows: [],
  })
  mocks.catalogExportUrl.mockReturnValue('/api/collect/catalog/export?format=csv')
  mocks.coverageExportUrl.mockReturnValue('/api/collect/coverage/export?format=csv')
  mocks.downloadFile.mockResolvedValue(undefined)
})

describe('recipe takeover from the catalog', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('zh')
    mocks.humanPage.mockResolvedValue({ focused: true })
    mocks.retry.mockResolvedValue({
      ok: true, recipe_id: 'tb_shop_overview', access_status: 'ok',
      human_required: false, human_action_hint: '', takeover_id: null,
    })
  })

  it('shows the classified status and retries only the original blocked run', async () => {
    mocks.execute.mockResolvedValue({
      ok: false, recipe_id: 'tb_shop_overview', access_status: 'verification_required',
      human_required: true, human_action_hint: '请手动完成本次验证', takeover_id: 'acme-run',
    })
    render(<CollectCatalogPanel stores={STORES} storeId="store-acme" />)
    fireEvent.click(await screen.findByRole('button', { name: '执行配方' }))
    expect(mocks.execute).toHaveBeenCalledWith(expect.objectContaining({
      recipe_id: 'tb_shop_overview', store_id: 'store-acme',
    }))
    expect(await screen.findByText('需要页面验证')).toBeInTheDocument()
    expect(screen.getByText('请手动完成本次验证')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '打开验证页' }))
    await waitFor(() => expect(mocks.humanPage).toHaveBeenCalledWith('acme-run'))
    expect(mocks.retry).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '重试本次采集' }))
    await waitFor(() => expect(mocks.retry).toHaveBeenCalledWith('acme-run'))
    expect(await screen.findByText('采集成功')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '打开验证页' })).toBeNull()
    expect(screen.queryByRole('button', { name: '重试本次采集' })).toBeNull()
  })

  it('never offers either takeover action to the AI role', async () => {
    mocks.execute.mockResolvedValue({
      ok: false, recipe_id: 'tb_shop_overview', access_status: 'login_required',
      human_required: true, human_action_hint: '请手动登录', takeover_id: 'acme-run',
    })
    render(<CollectCatalogPanel stores={STORES} storeId="store-acme" canTakeOver={false} />)
    fireEvent.click(await screen.findByRole('button', { name: '执行配方' }))
    expect(await screen.findByText('需要登录')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '打开验证页' })).toBeNull()
    expect(screen.queryByRole('button', { name: '重试本次采集' })).toBeNull()
  })
})

describe('CollectCatalogPanel', () => {
  it('states the read-only authorization boundary', async () => {
    render(<CollectCatalogPanel stores={STORES} storeId="store-acme" />)
    expect(
      screen.getByText(/只读目录 · 授权经营/),
    ).toBeInTheDocument()
    expect(await screen.findByText(/不采集受保护字段/)).toBeInTheDocument()
  })

  it('keeps a missing upstream recipe visible instead of hiding it', async () => {
    render(<CollectCatalogPanel stores={STORES} storeId="store-acme" />)
    await waitFor(() => expect(mocks.getCatalog).toHaveBeenCalled())
    expect(await screen.findByText('上游缺配方（闭源）')).toBeInTheDocument()
    expect(screen.getAllByText('配方缺失').length).toBeGreaterThan(0)
    expect(screen.getByText('仅人工导入')).toBeInTheDocument()
  })

  it('browses metrics with the truthful source status and exports', async () => {
    render(<CollectCatalogPanel stores={STORES} storeId="store-acme" />)
    fireEvent.click(await screen.findByText('指标目录'))
    expect(await screen.findByText('店铺支付金额')).toBeInTheDocument()
    expect(screen.getByText('tb_store_日报_支付金额')).toBeInTheDocument()

    fireEvent.click(screen.getByText('导出 CSV（GB18030）'))
    await waitFor(() => expect(mocks.downloadFile).toHaveBeenCalled())
    expect(mocks.catalogExportUrl).toHaveBeenCalledWith(
      expect.objectContaining({ format: 'csv', encoding: 'gb18030' }),
    )
  })

  it('computes coverage gaps for the selected authorized store', async () => {
    render(<CollectCatalogPanel stores={STORES} storeId="store-acme" />)
    fireEvent.click(await screen.findByText('店铺台账'))
    expect(await screen.findByText('acme 淘宝店')).toBeInTheDocument()
    expect(screen.getByText('2026-11-01~2026-11-07')).toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox', { name: '采集域' }), {
      target: { value: '经营总览' },
    })
    fireEvent.click(screen.getByText('计算缺口'))
    await waitFor(() => expect(mocks.planCoverage).toHaveBeenCalledWith(
      expect.objectContaining({ store_id: 'store-acme', domains: ['经营总览'] }),
    ))
    expect(
      await screen.findByText('COLLECTION_REQUIRED'),
    ).toBeInTheDocument()
    expect(screen.getByText('2026-11-08~2026-11-30')).toBeInTheDocument()
  })

  it('warns when no authorized catalog store is selected', async () => {
    render(<CollectCatalogPanel stores={STORES} storeId="store-other" />)
    expect(
      await screen.findByText(/未选择已授权的店铺/),
    ).toBeInTheDocument()
    expect(mocks.getCoverage).not.toHaveBeenCalled()
  })
})
