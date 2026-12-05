/**
 * TDD tests for domestic store operating benchmark (BenchmarkComparePanel & PeersWorkbench).
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import type { Store } from '../types'
import type {
  BenchmarkCatalogResponse,
  BenchmarkImportResult,
  BenchmarkInspectResult,
  BenchmarkRecordsResponse,
} from '../components/competitor/benchmarkTypes'

const mocks = vi.hoisted(() => ({
  getCatalog: vi.fn(),
  fetchSampleCsvText: vi.fn(),
  sampleCsvUrl: vi.fn(),
  inspectCsv: vi.fn(),
  importData: vi.fn(),
  getRecords: vi.fn(),
  exportUrl: vi.fn(),
  downloadFile: vi.fn(),
}))

const peerWatchMocks = vi.hoisted(() => ({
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

vi.mock('../components/competitor/benchmarkApi', () => ({
  benchmarkApi: {
    getCatalog: mocks.getCatalog,
    fetchSampleCsvText: mocks.fetchSampleCsvText,
    sampleCsvUrl: mocks.sampleCsvUrl,
    inspectCsv: mocks.inspectCsv,
    importData: mocks.importData,
    getRecords: mocks.getRecords,
    exportUrl: mocks.exportUrl,
  },
  downloadBenchmarkFile: mocks.downloadFile,
}))

vi.mock('../components/competitor/competitorApi', () => ({
  competitorApi: peerWatchMocks,
}))

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  useRouterState: ({ select }: { select: (s: { location: { hash: string; search: Record<string, unknown> } }) => unknown }) =>
    select({ location: { hash: '', search: {} } }),
}))

import { BenchmarkComparePanel } from '../components/competitor/BenchmarkComparePanel'
import { PeersWorkbench } from '../components/competitor/PeersWorkbench'
import { SellerToolsView } from '../views/SellerToolsView'

const STORES: Store[] = [
  {
    id: 'store-tb',
    name: '淘宝测试店',
    browser_backend: 'chrome',
    browser_config: {},
    ziniao_account_id: null,
    browser_oauth: null,
    platforms: ['taobao'],
    countries: ['CN'],
    platform_countries: { taobao: ['CN'] },
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
  {
    id: 'store-pdd',
    name: '拼多多测试店',
    browser_backend: 'chrome',
    browser_config: {},
    ziniao_account_id: null,
    browser_oauth: null,
    platforms: ['pdd'],
    countries: ['CN'],
    platform_countries: { pdd: ['CN'] },
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
  {
    id: 'store-amz',
    name: 'Amazon Store',
    browser_backend: 'chrome',
    browser_config: {},
    ziniao_account_id: null,
    browser_oauth: null,
    platforms: ['amazon'],
    countries: ['US'],
    platform_countries: { amazon: ['US'] },
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
]

const TB_CATALOG: BenchmarkCatalogResponse = {
  platform: 'taobao',
  label: '淘宝',
  has_catalog: true,
  custom_columns_only: false,
  auto_peer_available: false,
  catalog_count: 78,
  overview_count: 61,
  traffic_count: 17,
  total: 2,
  returned: 2,
  offset: 0,
  limit: 200,
  items: [
    {
      metric_id: 'tb_store_概览_支付金额',
      name: '店铺支付金额（本店与同行对标）',
      short_name: '店铺支付金额',
      domain: '竞争洞察',
      measure: 'amount',
      time: 'day',
      fields: ['store_id', 'biz_date'],
      src: 'rpa_tb_shop_overview',
      source_name: '淘宝生意参谋店铺概览30天趋势',
      source_status: 'verified',
      status_label: '已校准可用',
      group: 'overview',
      suggested_unit: '元',
    },
    {
      metric_id: 'tb_traffic_店铺_访客数环比',
      name: '店铺流量来源访客数环比',
      short_name: '店铺流量来源访客数环比',
      domain: '竞争洞察',
      measure: 'change_rate',
      time: 'day',
      fields: ['store_id', 'biz_date'],
      src: 'rpa_tb_traffic_peer_ranking',
      source_name: '单日流量来源Excel下载',
      source_status: 'missing_upstream_recipe',
      status_label: '上游缺配方（闭源）',
      group: 'traffic',
      suggested_unit: '%',
    },
  ],
  notes: [
    '淘宝目录包含 78 项「竞争洞察」（61 项店铺概览对标 + 17 项流量来源同行环比）。',
    '店铺概览配方仅采集本店趋势，不自动产出同行均值。',
  ],
}

const PDD_CATALOG: BenchmarkCatalogResponse = {
  platform: 'pdd',
  label: '拼多多',
  has_catalog: false,
  custom_columns_only: true,
  auto_peer_available: false,
  catalog_count: 0,
  overview_count: 0,
  traffic_count: 0,
  total: 0,
  returned: 0,
  offset: 0,
  limit: 200,
  items: [],
  notes: [
    '拼多多（pdd）在参考目录中不含 78 项「竞争洞察」域（0 项），也不得接入淘宝公开页抓取。',
    '请使用商家自己导出的同口径对标数据表。',
  ],
}

const INSPECT_LONG: BenchmarkInspectResult = {
  encoding: 'utf-8-sig',
  delimiter: ',',
  file_sha256: 'abc123',
  headers: ['日期', '指标名称', '本店值', '同行基准值', '同行来源', '单位'],
  row_count: 3,
  preview_rows: [
    { 日期: '2026-12-01', 指标名称: '店铺支付金额（本店与同行对标）', 本店值: '18600', 同行基准值: '15000', 同行来源: '同行均值', 单位: '元' },
  ],
  suggested_mapping: {
    layout: 'long',
    date_column: '日期',
    metric_column: '指标名称',
    metric_id_column: '',
    own_value_column: '本店值',
    peer_value_column: '同行基准值',
    peer_source_column: '同行来源',
    unit_column: '单位',
    platform_column: '',
    note_column: '',
  },
  notes: ['列映射建议仅基于表头字面特征。'],
}

const RECORDS_WITH_EDGES: BenchmarkRecordsResponse = {
  store_id: 'store-tb',
  store_name: '淘宝测试店',
  platform: 'taobao',
  platform_info: {
    platform: 'taobao',
    label: '淘宝',
    has_catalog: true,
    custom_columns_only: false,
    auto_peer_available: false,
    catalog_count: 78,
    overview_count: 61,
    traffic_count: 17,
    notes: TB_CATALOG.notes,
  },
  summary: {
    total_rows: 3,
    comparable_count: 1,
    zero_denominator_count: 1,
    missing_own_count: 0,
    missing_peer_count: 1,
    missing_both_count: 0,
    above_peer_count: 2,
    below_peer_count: 0,
    equal_peer_count: 0,
    catalog_matched_count: 2,
    custom_metric_count: 1,
    date_range: { start: '2026-12-01', end: '2026-12-02' },
    peer_sources: [{ source: 'peer_avg', label: '同行均值', count: 3 }],
    units: ['元', '%'],
    unit_warnings: [],
  },
  total: 3,
  returned: 3,
  truncated: false,
  records: [
    {
      record_id: 'bm_1',
      platform: 'taobao',
      biz_date: '2026-12-01',
      metric_key: 'tb_store_概览_支付金额',
      metric_id: 'tb_store_概览_支付金额',
      metric_name: '店铺支付金额（本店与同行对标）',
      catalog_matched: true,
      catalog_src: 'rpa_tb_shop_overview',
      catalog_group: 'overview',
      own_value: 18600,
      peer_value: 15000,
      own_raw: '18600',
      peer_raw: '15000',
      own_source: 'merchant_export',
      own_source_label: '商家导出文件',
      peer_source: 'peer_avg',
      peer_source_label: '同行均值',
      unit: '元',
      caliber_note: '',
      abs_diff: 3600,
      pct_diff: 24,
      pct_formula: '(本店值 - 同行基准值) / |同行基准值| × 100%',
      status: 'comparable',
      status_label: '可对标',
      batch_id: 'bm_b1',
      imported_at: '2026-12-05T00:00:00Z',
    },
    {
      record_id: 'bm_2',
      platform: 'taobao',
      biz_date: '2026-12-01',
      metric_key: 'tb_store_概览_客单价',
      metric_id: 'tb_store_概览_客单价',
      metric_name: '店铺客单价（本店与同行对标）',
      catalog_matched: true,
      catalog_src: 'rpa_tb_shop_overview',
      catalog_group: 'overview',
      own_value: 128,
      peer_value: 0,
      own_raw: '128',
      peer_raw: '0',
      own_source: 'merchant_export',
      own_source_label: '商家导出文件',
      peer_source: 'peer_avg',
      peer_source_label: '同行均值',
      unit: '元',
      caliber_note: '',
      abs_diff: 128,
      pct_diff: null,
      pct_formula: '(本店值 - 同行基准值) / |同行基准值| × 100%',
      status: 'zero_denominator',
      status_label: '零分母（同行=0）',
      batch_id: 'bm_b1',
      imported_at: '2026-12-05T00:00:00Z',
    },
    {
      record_id: 'bm_3',
      platform: 'taobao',
      biz_date: '2026-12-02',
      metric_key: '店铺自定义退货率',
      metric_id: '',
      metric_name: '店铺自定义退货率',
      catalog_matched: false,
      catalog_src: '',
      catalog_group: 'custom',
      own_value: 2.5,
      peer_value: null,
      own_raw: '2.5%',
      peer_raw: '-',
      own_source: 'merchant_export',
      own_source_label: '商家导出文件',
      peer_source: 'peer_avg',
      peer_source_label: '同行均值',
      unit: '%',
      caliber_note: '',
      abs_diff: null,
      pct_diff: null,
      pct_formula: '(本店值 - 同行基准值) / |同行基准值| × 100%',
      status: 'missing_peer',
      status_label: '同行缺值',
      batch_id: 'bm_b1',
      imported_at: '2026-12-05T00:00:00Z',
    },
  ],
  batches: [
    {
      batch_id: 'bm_b1',
      imported_at: '2026-12-05T00:00:00Z',
      imported_by: 'u-admin',
      store_id: 'store-tb',
      platform: 'taobao',
      layout: 'long',
      source_name: 'sample.csv',
      file_sha256: 'abc123',
      on_duplicate: 'skip',
      reimport_detected: false,
      imported: 3,
      updated: 0,
      unchanged_duplicates: 0,
      conflicts: 0,
      rejected: 0,
      missing_count: 1,
      zero_denominator_count: 1,
    },
  ],
}

const IMPORT_RESULT: BenchmarkImportResult = {
  ok: true,
  batch_id: 'bm_b2',
  store_id: 'store-tb',
  store_name: '淘宝测试店',
  platform: 'taobao',
  reimport_detected: true,
  on_duplicate: 'skip',
  imported: 0,
  updated: 0,
  unchanged_duplicates: 3,
  conflicts: [],
  rejected: [],
  warnings: ['检测到与历史批次相同的文件指纹（重导文件），已按去重策略处理'],
  missing_count: 1,
  zero_denominator_count: 1,
}

beforeEach(async () => {
  await i18n.changeLanguage('zh')
  vi.clearAllMocks()
  mocks.getCatalog.mockImplementation(async ({ platform }) =>
    platform === 'pdd' ? PDD_CATALOG : TB_CATALOG,
  )
  mocks.getRecords.mockResolvedValue(RECORDS_WITH_EDGES)
  mocks.fetchSampleCsvText.mockResolvedValue('日期,指标名称,本店值,同行基准值,同行来源,单位\n2026-12-01,店铺支付金额（本店与同行对标）,18600,15000,同行均值,元')
  mocks.sampleCsvUrl.mockReturnValue('/api/competitor/benchmark/sample-csv')
  mocks.inspectCsv.mockResolvedValue(INSPECT_LONG)
  mocks.importData.mockResolvedValue(IMPORT_RESULT)
  mocks.exportUrl.mockReturnValue('/api/competitor/benchmark/export')
  mocks.downloadFile.mockResolvedValue(undefined)

  peerWatchMocks.getPolicy.mockResolvedValue({
    policy: {
      min_interval_s: 30,
      max_pages: 3,
      page_gap_s: 10,
      challenge_cooldown_s: 1800,
      min_interval_floor_s: 30,
      max_pages_cap: 10,
      page_gap_floor_s: 5,
    },
    risk_notice: '频繁扫描同行可能触发风控',
    env: {},
  })
  peerWatchMocks.listShops.mockResolvedValue({ total: 0, risk_notice: '频繁扫描同行可能触发风控', items: [] })
})

describe('BenchmarkComparePanel', () => {
  it('shows Taobao 78-item catalog (61 overview + 17 traffic) and renders diff/zero-denom/missing states', async () => {
    render(<BenchmarkComparePanel stores={STORES} storeId="store-tb" />)

    expect(await screen.findByText(/78 项「竞争洞察」/)).toBeInTheDocument()
    expect(screen.getByText('店铺支付金额（本店与同行对标）')).toBeInTheDocument()
    expect(screen.getByText('+3600.00')).toBeInTheDocument()
    expect(screen.getByText('+24.00%')).toBeInTheDocument()
    expect(screen.getAllByText('零分母（同行=0）').length).toBeGreaterThan(0)
    expect(screen.getAllByText('同行缺值').length).toBeGreaterThan(0)

    fireEvent.click(screen.getByRole('button', { name: /查看 78 项/ }))
    expect(await screen.findByText('tb_traffic_店铺_访客数环比')).toBeInTheDocument()
    expect(screen.getByText('上游缺配方（闭源）')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '导出结果 CSV' }))
    await waitFor(() => expect(mocks.downloadFile).toHaveBeenCalled())
    expect(mocks.exportUrl).toHaveBeenCalledWith(expect.objectContaining({
      store_id: 'store-tb', platform: 'taobao', encoding: 'utf-8-sig',
    }))
  })

  it('honestly shows PDD has 0 catalog items and only allows custom comparable columns', async () => {
    render(<BenchmarkComparePanel stores={STORES} storeId="store-pdd" />)

    expect(await screen.findByText(/不含 78 项「竞争洞察」域（0 项）/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /查看 78 项/ })).toBeNull()
    const platSelect = screen.getByLabelText('所属平台') as HTMLSelectElement
    expect(Array.from(platSelect.options).map(o => o.value)).toEqual(['pdd'])
  })

  it('loads sample CSV, inspects columns, prevents same own/peer column, and imports with reimport receipt', async () => {
    render(<BenchmarkComparePanel stores={STORES} storeId="store-tb" />)
    await screen.findByText(/78 项「竞争洞察」/)

    fireEvent.click(screen.getByRole('button', { name: '载入样例 CSV（长表）' }))
    await waitFor(() => expect(mocks.fetchSampleCsvText).toHaveBeenCalledWith('taobao', 'long'))
    await waitFor(() => expect(mocks.inspectCsv).toHaveBeenCalled())

    // Selecting the same column for own and peer triggers explicit inline warning and blocks import
    fireEvent.change(screen.getByLabelText('同行基准值列'), { target: { value: '本店值' } })
    expect(screen.getByText(/禁止将本店指标冒作同行基准/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '确认映射并导入分析' })).toBeDisabled()

    // Restore valid peer column and import
    fireEvent.change(screen.getByLabelText('同行基准值列'), { target: { value: '同行基准值' } })
    fireEvent.click(screen.getByRole('button', { name: '确认映射并导入分析' }))
    await waitFor(() => expect(mocks.importData).toHaveBeenCalled())
    expect(await screen.findByText(/检测到与历史批次相同的文件指纹/)).toBeInTheDocument()
  })

  it('blocks overseas-only store with an honest domestic platform notice', async () => {
    render(<BenchmarkComparePanel stores={STORES} storeId="store-amz" />)
    expect(await screen.findByText(/未授权国内经营平台/)).toBeInTheDocument()
    expect(mocks.getCatalog).not.toHaveBeenCalled()
  })
})

describe('PeersWorkbench platform routing', () => {
  it('keeps PDD out of Taobao public shop scraping while allowing Taobao stores to switch tabs', async () => {
    const { rerender } = render(<PeersWorkbench stores={STORES} storeId="store-pdd" />)
    expect(await screen.findByText(/不含 78 项「竞争洞察」域/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '同行店铺公开监控' })).toBeNull()
    expect(peerWatchMocks.listShops).not.toHaveBeenCalled()

    rerender(<PeersWorkbench stores={STORES} storeId="store-tb" />)
    const watchTab = await screen.findByRole('button', { name: '同行店铺公开监控' })
    fireEvent.click(watchTab)
    expect(await screen.findByText('频繁扫描同行可能触发风控')).toBeInTheDocument()
  })

  it('routes SellerToolsView peers branch by store platform without exposing Taobao scraping to PDD', async () => {
    render(
      <SellerToolsView
        tool="peers"
        storeId="store-pdd"
        stores={STORES}
        mobile={false}
        openNav={() => {}}
        startSkill={() => {}}
        currentUser={{ id: 'u-member', role: 'member' }}
      />,
    )
    expect(await screen.findByText(/不含 78 项「竞争洞察」域/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '同行店铺公开监控' })).toBeNull()
  })
})
