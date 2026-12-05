/**
 * TDD coverage for PDD report catalog reachability, navigation, manual run /
 * trial-run, missing-source manual-import guidance, official export import,
 * protected-glyph guard, and PDD external CDP attachment.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { I18nextProvider } from 'react-i18next'
import i18n from '../i18n'
import type {
  CatalogPayload,
  CoverageImportResult,
  CoverageSummary,
} from '../components/collectCatalog/types'
import type { Store } from '../types'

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
  navigate: vi.fn(),
}))

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => mocks.navigate,
  useRouterState: ({ select }: { select: (s: { location: { hash: string; search: Record<string, unknown> } }) => unknown }) =>
    select({ location: { hash: '', search: {} } }),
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
import { SellerNavigation } from '../components/assistant/SellerNavigation'
import { StoreForm } from '../components/StoreForm'
import { SellerToolsView } from '../views/SellerToolsView'

const PDD_STORE: Store = {
  id: 'store-pdd-acme',
  name: 'acme 拼多多店',
  browser_backend: 'chrome',
  browser_config: {},
  ziniao_account_id: null,
  browser_oauth: null,
  platforms: ['pdd'],
  countries: ['CN'],
  platform_countries: { pdd: ['CN'] },
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const AMZ_STORE: Store = {
  id: 'store-amz-acme',
  name: 'acme Amazon',
  browser_backend: 'chrome',
  browser_config: {},
  ziniao_account_id: null,
  browser_oauth: null,
  platforms: ['amazon'],
  countries: ['US'],
  platform_countries: { amazon: ['US'] },
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
}

const PDD_DOMAINS = [
  {
    id: '经营总览',
    label: '经营总览',
    allowed_for_collection: true,
    metric_count: 8,
    verified_metric_count: 8,
    unverified_metric_count: 0,
    missing_recipe_metric_count: 0,
    recipe_count: 2,
    verified_recipe_count: 2,
    unverified_recipe_count: 0,
  },
  {
    id: '运营推广',
    label: '运营推广',
    allowed_for_collection: true,
    metric_count: 90,
    verified_metric_count: 0,
    unverified_metric_count: 0,
    missing_recipe_metric_count: 90,
    recipe_count: 2,
    verified_recipe_count: 1,
    unverified_recipe_count: 1,
  },
]

const PDD_PAYLOAD: CatalogPayload = {
  platform: 'pdd',
  info: {
    ready: true,
    version: 1,
    note: '目录说明',
    total_metrics: 2006,
    platforms: {
      pdd: {
        label: '拼多多',
        metric_count: 153,
        assigned_metric_count: 131,
        unassigned_metric_count: 22,
        excluded_extra_domain_metrics: {},
        source_count: 15,
        recipe_count: 11,
        verified_recipe_count: 8,
        unverified_recipe_count: 3,
        source_status_counts: {
          verified: 7,
          unverified: 3,
          missing_upstream_recipe: 5,
          manual_only: 0,
        },
        domains: PDD_DOMAINS,
      },
    },
  },
  domains: PDD_DOMAINS,
  sources: [
    {
      src_id: 'rpa_pdd_shop_overview',
      platform: 'pdd',
      name: 'PDD-后台首页-页面采集',
      type: 'rpa',
      origin: 'upstream_catalog',
      recipe_id: 'pdd_shop_overview',
      recipe_exists: true,
      verified: true,
      needs_params: false,
      has_download: false,
      status: 'verified',
      status_label: '已校准可用',
      metric_count: 4,
      domains: ['经营总览'],
    },
    {
      src_id: 'rpa_pdd_product_list',
      platform: 'pdd',
      name: 'PDD-昨日商品明细-动态全分页',
      type: 'rpa',
      origin: 'upstream_catalog',
      recipe_id: 'pdd_product_list',
      recipe_exists: true,
      verified: false,
      needs_params: false,
      has_download: false,
      status: 'unverified',
      status_label: '未校准（可试跑）',
      metric_count: 8,
      domains: ['商品供给'],
    },
    {
      src_id: 'rpa_pdd_ads_product_daily',
      platform: 'pdd',
      name: '拼多多广告-商品推广-分天数据',
      type: 'rpa',
      origin: 'upstream_catalog',
      recipe_id: 'pdd_ads_product_daily',
      recipe_exists: false,
      verified: false,
      needs_params: false,
      has_download: false,
      status: 'missing_upstream_recipe',
      status_label: '上游缺配方（闭源）',
      metric_count: 25,
      domains: ['运营推广'],
    },
  ],
  total: 1,
  returned: 1,
  offset: 0,
  limit: 50,
  truncated: false,
  metrics: [
    {
      metric_id: 'pdd_ads_product_daily__总花费(元)',
      platform: 'pdd',
      name: '拼多多广告商品推广花费(元)',
      domain: '运营推广',
      measure: 'single_numeric',
      time: 'day',
      fields: ['store_id'],
      src: 'rpa_pdd_ads_product_daily',
      scope: 'internal',
      source_name: '拼多多广告-商品推广-分天数据',
      recipe_id: 'pdd_ads_product_daily',
      recipe_exists: false,
      verified: false,
      source_status: 'missing_upstream_recipe',
      status_label: '上游缺配方（闭源）',
      has_metadata: true,
    },
  ],
}

const PDD_COVERAGE: CoverageSummary = {
  store_id: 'store-pdd-acme',
  store_name: 'acme 拼多多店',
  platform: 'pdd',
  updated_at: null,
  total_records: 0,
  domains: [
    {
      domain: '经营总览',
      ranges: [],
      covered_days: 0,
      record_count: 0,
      catalog_metric_count: 8,
      verified_recipe_count: 2,
    },
    {
      domain: '运营推广',
      ranges: [],
      covered_days: 0,
      record_count: 0,
      catalog_metric_count: 90,
      verified_recipe_count: 1,
    },
  ],
  recent_imports: [],
}

beforeEach(async () => {
  vi.clearAllMocks()
  await i18n.changeLanguage('zh')
  mocks.getCatalog.mockResolvedValue(PDD_PAYLOAD)
  mocks.getCoverage.mockResolvedValue(PDD_COVERAGE)
  mocks.queryCoverageRecords.mockResolvedValue({
    store_id: 'store-pdd-acme',
    platform: 'pdd',
    count: 0,
    returned: 0,
    truncated: false,
    rows: [],
  })
})

describe('PDD navigation and SellerToolsView reachability', () => {
  it('exposes collect-catalog in SellerNavigation for PDD stores while hiding Taobao tools', () => {
    const openTool = vi.fn()
    render(
      <I18nextProvider i18n={i18n}>
        <SellerNavigation
          actions={{
            tool: null,
            recent: [],
            loading: false,
            currentTask: null,
            scheduled: false,
            newChat: vi.fn(),
            openTool,
            openTask: vi.fn(),
            openSchedules: vi.fn(),
          }}
          store={PDD_STORE}
          stores={[PDD_STORE, AMZ_STORE]}
          chooseStore={vi.fn()}
          chooseAll={vi.fn()}
          addStore={vi.fn()}
          creation={null}
          workspace={false}
          openWorkspace={vi.fn()}
          settings={false}
        />
      </I18nextProvider>,
    )

    // PDD should see Reports & Metrics directly without needing Taobao tools.
    expect(screen.queryByTestId('nav-tool-main-image')).toBeNull()
    expect(screen.queryByTestId('nav-tool-items')).toBeNull()

    const catalogBtn = screen.getByRole('button', { name: '报表与指标目录' })
    fireEvent.click(catalogBtn)
    expect(openTool).toHaveBeenCalledWith('collect-catalog')
  })

  it('keeps collect-catalog hidden for Amazon-only stores', () => {
    render(
      <I18nextProvider i18n={i18n}>
        <SellerNavigation
          actions={{
            tool: null,
            recent: [],
            loading: false,
            currentTask: null,
            scheduled: false,
            newChat: vi.fn(),
            openTool: vi.fn(),
            openTask: vi.fn(),
            openSchedules: vi.fn(),
          }}
          store={AMZ_STORE}
          stores={[PDD_STORE, AMZ_STORE]}
          chooseStore={vi.fn()}
          chooseAll={vi.fn()}
          addStore={vi.fn()}
          creation={null}
          workspace={false}
          openWorkspace={vi.fn()}
          settings={false}
        />
      </I18nextProvider>,
    )
    fireEvent.click(screen.getByTestId('nav-seller-tools'))
    expect(screen.queryByRole('button', { name: '报表与指标目录' })).toBeNull()
  })

  it('renders CollectCatalogPanel for PDD stores in SellerToolsView and blocks Taobao-only tools', async () => {
    const { rerender } = render(
      <I18nextProvider i18n={i18n}>
        <SellerToolsView
          tool="collect-catalog"
          storeId={PDD_STORE.id}
          stores={[PDD_STORE, AMZ_STORE]}
          mobile={false}
          openNav={vi.fn()}
          startSkill={vi.fn()}
          currentUser={{ id: 'u1', role: 'admin' }}
        />
      </I18nextProvider>,
    )

    await waitFor(() =>
      expect(mocks.getCatalog).toHaveBeenCalledWith(
        expect.objectContaining({ platform: 'pdd' }),
      ),
    )
    expect(await screen.findByText('PDD-后台首页-页面采集')).toBeInTheDocument()

    // Taobao-only workbench remains gated for PDD stores.
    rerender(
      <I18nextProvider i18n={i18n}>
        <SellerToolsView
          tool="main-image"
          storeId={PDD_STORE.id}
          stores={[PDD_STORE, AMZ_STORE]}
          mobile={false}
          openNav={vi.fn()}
          startSkill={vi.fn()}
          currentUser={{ id: 'u1', role: 'admin' }}
        />
      </I18nextProvider>,
    )
    expect(screen.getByText('请从左侧选择要操作的淘宝或天猫店铺。')).toBeInTheDocument()
  })
})

describe('CollectCatalogPanel PDD support, manual run, and official export import', () => {
  it('allows executing verified and trial-running unverified PDD recipes, and guides missing sources to manual import', async () => {
    mocks.execute.mockResolvedValue({
      ok: true,
      recipe_id: 'pdd_shop_overview',
      store_id: PDD_STORE.id,
      access_status: 'ok',
      human_required: false,
      human_action_hint: '',
      takeover_id: null,
    })

    render(
      <I18nextProvider i18n={i18n}>
        <CollectCatalogPanel stores={[PDD_STORE]} storeId={PDD_STORE.id} />
      </I18nextProvider>,
    )

    expect(await screen.findByRole('option', { name: '拼多多' })).toBeInTheDocument()
    // Missing upstream source clearly prompts official export + manual import.
    expect(await screen.findByText(/导出官方报表.*手动导入/)).toBeInTheDocument()

    // Verified recipe executes via button.
    fireEvent.click(screen.getByRole('button', { name: '执行配方' }))
    await waitFor(() =>
      expect(mocks.execute).toHaveBeenCalledWith(
        expect.objectContaining({
          recipe_id: 'pdd_shop_overview',
          store_id: PDD_STORE.id,
        }),
      ),
    )

    // Unverified recipe offers trial run ("试跑").
    fireEvent.click(screen.getByRole('button', { name: '试跑' }))
    await waitFor(() =>
      expect(mocks.execute).toHaveBeenCalledWith(
        expect.objectContaining({
          recipe_id: 'pdd_product_list',
          store_id: PDD_STORE.id,
        }),
      ),
    )
  })

  it('imports official JSON records into store ledger and refuses protected private-use glyphs', async () => {
    const impOk: CoverageImportResult = {
      ok: true,
      batchId: 'imp_pdd_01',
      imported: 1,
      duplicates: 0,
      rejected: [],
      warnings: [],
      coverageRecorded: true,
      coverage: [{ start: '2026-11-01', end: '2026-11-01' }],
      store_id: PDD_STORE.id,
      platform: 'pdd',
    }
    mocks.importCoverage.mockResolvedValue(impOk)

    render(
      <I18nextProvider i18n={i18n}>
        <CollectCatalogPanel stores={[PDD_STORE]} storeId={PDD_STORE.id} />
      </I18nextProvider>,
    )

    // Quick jump from missing-source guidance to coverage ledger tab.
    fireEvent.click(await screen.findByRole('button', { name: '去手动导入' }))
    expect(await screen.findByText('acme 拼多多店')).toBeInTheDocument()

    const payloadBox = screen.getByLabelText('导入记录 JSON')
    // Protected private-use glyph value must be rejected client-side before API call.
    fireEvent.change(payloadBox, {
      target: {
        value: JSON.stringify([
          {
            metricId: 'pdd_ads_product_daily__总花费(元)',
            bizDate: '2026-11-01',
            value: '\ue001\ue002',
          },
        ]),
      },
    })
    fireEvent.click(screen.getByRole('button', { name: '导入台账' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/受保护/)
    expect(mocks.importCoverage).not.toHaveBeenCalled()

    // Valid numeric export succeeds and updates lastImport status.
    fireEvent.change(payloadBox, {
      target: {
        value: JSON.stringify([
          {
            metricId: 'pdd_ads_product_daily__总花费(元)',
            bizDate: '2026-11-01',
            value: 120.5,
          },
        ]),
      },
    })
    fireEvent.click(screen.getByRole('button', { name: '导入台账' }))
    await waitFor(() =>
      expect(mocks.importCoverage).toHaveBeenCalledWith(
        expect.objectContaining({
          store_id: PDD_STORE.id,
          platform: 'pdd',
        }),
      ),
    )
    expect(await screen.findByText('导入完成')).toBeInTheDocument()
  })

  it('shows external browser CDP section for PDD stores in StoreForm', () => {
    render(
      <I18nextProvider i18n={i18n}>
        <StoreForm
          mode="edit"
          initialValues={PDD_STORE}
          onSubmit={vi.fn()}
          onCancel={vi.fn()}
        />
      </I18nextProvider>,
    )
    expect(screen.getByLabelText('接入已打开的浏览器（调试端口）')).toBeInTheDocument()
  })
})
