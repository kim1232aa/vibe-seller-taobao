import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { CollectItemPane } from '../components/collect/CollectItemPane'
import { CollectedItemDetailPanel } from '../components/collect/CollectedItemDetailPanel'
import { publishStatusBadge } from '../components/collect/collectUiHelpers'
import { computeWarehouseEligibility } from '../components/collect/useWarehousePublish'
import { collectApi, publishApi } from '../api'
import { makeStore } from '../test/factories'
import type {
  CollectedItemDetail,
  CollectedItemSummary,
  WarehouseExecuteResponse,
  WarehousePrepareResponse,
} from '../types'

const testI18n = i18n.createInstance()
testI18n.use(initReactI18next).init({
  resources: {
    zh: { translation: zhTranslation },
    en: { translation: enTranslation },
  },
  lng: 'zh',
  fallbackLng: 'zh',
  interpolation: { escapeValue: false },
})

function wrap(ui: ReactElement) {
  return <I18nextProvider i18n={testI18n}>{ui}</I18nextProvider>
}

function createDeferred<T>() {
  let resolve!: (val: T) => void
  let reject!: (err: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function makeSampleRecord(overrides: Partial<CollectedItemDetail> = {}): CollectedItemDetail {
  return {
    id: 'rec-demo-1',
    platform: 'taobao',
    item_id: '100000000001',
    source_url: 'https://example.com/item?id=100000000001',
    canonical_url: 'https://example.com/item?id=100000000001',
    collect_store_id: 'store-alpha',
    collect_store_name: '示例淘宝一店',
    title: '示例纯棉短袖T恤',
    price: '39.9',
    origin_price: '59.9',
    category_id: '500001',
    shop_name: '示例店铺',
    seller_nick: 'demo_seller',
    images: ['https://example.com/img/main-1.jpg'],
    images_3_4: [],
    sku_count: 3,
    raw_source: 'ice_ssr',
    collect_count: 1,
    collected_at: '2026-11-26T08:00:00Z',
    updated_at: '2026-11-26T08:00:00Z',
    published_stores: [],
    detail: {
      item_id: '100000000001',
      platform: 'taobao',
      title: '示例纯棉短袖T恤',
      price: '39.9',
      category_id: '500001',
      images: ['https://example.com/img/main-1.jpg'],
      skus: [{ skuId: 'sku-1', propPath: '1:1', price: '39.9', quantity: 10 }],
      props: [{ name: '材质', values: ['纯棉'] }],
    },
    publish_records: [],
    ...overrides,
  }
}

function makePreparePayload(
  overrides: Partial<WarehousePrepareResponse> = {},
): WarehousePrepareResponse {
  return {
    store_id: 'store-alpha',
    source_item_id: '100000000001',
    title: '卖家页最新示例纯棉短袖T恤',
    category_id: '500001',
    sku_count: 4,
    image_count: 5,
    freight_template: '默认包邮模板',
    freight_options: ['默认包邮模板', '偏远地区模板'],
    ship_from: '浙江省杭州市',
    weight_kg: '0.35',
    dispatch_time: '48小时内发货',
    record_id: 'wh-prep-1',
    ...overrides,
  }
}

describe('WarehousePublishPanel & Collect warehouse UI', () => {
  const storeAlpha = makeStore({
    id: 'store-alpha',
    name: '示例淘宝一店',
    platforms: ['taobao'],
  })
  const storeBeta = makeStore({
    id: 'store-beta',
    name: '示例淘宝二店',
    platforms: ['taobao'],
  })

  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('calls exact warehouse API endpoints through publishApi', async () => {
    const fetchMock = vi.fn<
      () => Promise<{ ok: boolean; status: number; json: () => Promise<unknown> }>
    >(async () => ({
      ok: true,
      status: 200,
      json: async () => makePreparePayload(),
    }))
    vi.stubGlobal('fetch', fetchMock)

    await publishApi.prepareWarehouse({
      collected_item_id: 'rec-demo-1',
      store_id: 'store-alpha',
    })
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/publish/warehouse/prepare',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          collected_item_id: 'rec-demo-1',
          store_id: 'store-alpha',
        }),
      }),
    )

    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        status: 'warehoused',
        record_id: 'wh-rec-1',
        target_item_id: '200000000001',
        message: '已放入仓库',
      }),
    })

    await publishApi.executeWarehouse({
      collected_item_id: 'rec-demo-1',
      store_id: 'store-alpha',
      freight_template: '默认包邮模板',
    })
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/publish/warehouse/execute',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          collected_item_id: 'rec-demo-1',
          store_id: 'store-alpha',
          freight_template: '默认包邮模板',
        }),
      }),
    )
  })

  it('sends the freight and manual SKU mapping chosen for the target store', async () => {
    const record = makeSampleRecord()
    const updated = vi.fn()
    const options = vi.spyOn(publishApi, 'listingOptions').mockResolvedValue({
      category_id: '500001',
      category_options: [],
      listing: {
        freight_template: {
          required: true, current: null,
          options: [{ value: '示例运费', label: '示例运费' }],
        },
        shelf_status: {
          current: 'onsale',
          options: [
            { value: 'onsale', label: '立即上架' },
            { value: 'instock', label: '放入仓库' },
          ],
        },
      },
      sku: {
        groups: [{ pid: '1', name: '颜色', dst_pid: '2', values: [{ vid: '1', name: '旧色', dst_vid: null }] }],
        prop_options: [{ id: '2', name: '颜色分类' }],
        values_by_pid: { '2': [{ id: '3', name: '新色' }] },
      },
    })
    const execute = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: record.id, results: [], published_stores: [],
    })
    render(wrap(<CollectedItemDetailPanel
      record={record}
      stores={[storeAlpha]}
      selectedStore={storeAlpha}
      onRefreshCollect={vi.fn()}
      onRecordUpdated={updated}
    />))
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    const submit = screen.getByRole('button', { name: /提交发布到选中的/ })
    fireEvent.click(submit)
    expect(execute).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '读取已选店铺的发布选项' }))
    fireEvent.change(await screen.findByLabelText('运费模板'), { target: { value: '示例运费' } })
    fireEvent.change(screen.getByLabelText('旧色'), { target: { value: '3' } })
    fireEvent.click(screen.getByLabelText('不传无线详情'))
    fireEvent.click(submit)
    await waitFor(() => expect(updated).toHaveBeenCalledWith(record.id, []))
    expect(options).toHaveBeenCalledWith(expect.objectContaining({ store_id: 'store-alpha' }))
    expect(execute).toHaveBeenCalledWith(expect.objectContaining({
      channel: 'local',
      listing_by_store: { 'store-alpha': { freight_template: '示例运费', shelf_status: 'instock' } },
      sku_mapping_by_store: { 'store-alpha': { '1': { 'vid:1': '3' } } },
      fix_config: expect.objectContaining({ release_images: { NoAppPic: true } }),
    }))
  })

  it('only overrides the goods fields edited before publish', async () => {
    const sample = makeSampleRecord()
    const record = makeSampleRecord({ detail: {
      ...sample.detail, outer_id: 'WIDGET-006', notes: '原关键词',
      shopCateName: '原店铺分类', editWeight: { long: 200, width: 150, height: 40, weight: 0.3 },
    } })
    vi.spyOn(publishApi, 'listingOptions').mockResolvedValue({
      category_id: '500001', category_options: [], listing: {
        freight_template: {
          required: true, current: null,
          options: [{ value: '示例运费', label: '示例运费' }],
        },
        shelf_status: { current: 'instock', options: [{ value: 'instock', label: '放入仓库' }] },
      },
      sku: { groups: [], prop_options: [], values_by_pid: {} },
    })
    const execute = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: record.id, results: [], published_stores: [],
    })
    render(wrap(<CollectedItemDetailPanel record={record} stores={[storeAlpha]}
      selectedStore={storeAlpha} onRefreshCollect={vi.fn()} onRecordUpdated={vi.fn()} />))
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('button', { name: '读取已选店铺的发布选项' }))
    fireEvent.change(await screen.findByLabelText('运费模板'), { target: { value: '示例运费' } })
    fireEvent.click(screen.getByRole('button', { name: /提交发布到选中的/ }))
    await waitFor(() => expect(execute).toHaveBeenCalledWith(expect.objectContaining({ overrides: {} })))
  })

  it('removes only the chosen default for the selected store and category', async () => {
    const record = makeSampleRecord()
    vi.spyOn(publishApi, 'listingOptions').mockResolvedValue({
      category_id: '500001', category_options: [], listing: {},
      sku: { groups: [], prop_options: [], values_by_pid: {} },
    })
    vi.spyOn(publishApi, 'getCategoryProps').mockResolvedValue({
      store_id: 'store-alpha', category_id: '500001',
      props: { 'p-1': '棉', 'p-2': '家用' },
    })
    const update = vi.spyOn(publishApi, 'saveCategoryProps').mockResolvedValue({
      store_id: 'store-alpha', category_id: '500001', props: { 'p-2': '家用' },
    })
    render(wrap(<CollectedItemDetailPanel record={record} stores={[storeAlpha]}
      selectedStore={storeAlpha} onRefreshCollect={vi.fn()} onRecordUpdated={vi.fn()} />))
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('button', { name: '读取已选店铺的发布选项' }))
    fireEvent.click(await screen.findByRole('button', { name: '查看已保存的默认值' }))
    fireEvent.click(await screen.findByRole('button', { name: '移除默认值 p-1' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: '移除默认值 p-1' })).not.toBeInTheDocument())
    expect(update).toHaveBeenCalledWith('store-alpha', '500001', { 'p-1': null }, { merge: true })
    expect(screen.getByRole('button', { name: '移除默认值 p-2' })).toBeInTheDocument()
  })

  it('records the operator check for an uncertain submission without publishing again', async () => {
    const record = makeSampleRecord()
    const attempt: NonNullable<CollectedItemDetail['publish_records']>[number] = {
      id: 'submit-check', collected_item_id: record.id, store_id: storeAlpha.id,
      store_name: storeAlpha.name, source_platform: 'taobao',
      source_item_id: record.item_id, source_url: record.source_url,
      canonical_url: record.canonical_url, target_platform: 'taobao',
      endpoint_mode: 'v2', status: 'awaiting_verification', target_item_id: null,
      payload: {}, created_at: record.collected_at, updated_at: record.updated_at,
    }
    record.publish_records = [attempt]
    const confirm = vi.spyOn(publishApi, 'confirmNotCreated').mockResolvedValue({
      ...attempt, status: 'confirmed_not_created',
    })
    const execute = vi.spyOn(publishApi, 'execute')
    render(wrap(<CollectedItemDetailPanel record={record} stores={[storeAlpha]}
      selectedStore={storeAlpha} onRefreshCollect={vi.fn()} onRecordUpdated={vi.fn()} />))
    fireEvent.click(screen.getByRole('button', { name: '发布记录 (1)' }))
    expect(screen.getByText('待核查发布结果')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '已在目标店铺核查，确认未建品' }))
    expect(await screen.findByText('已核查未建品')).toBeInTheDocument()
    expect(confirm).toHaveBeenCalledWith(attempt.id)
    expect(execute).not.toHaveBeenCalled()
  })

  it('checks a receipt ID against its original shop and offers detail backfill', async () => {
    const record = makeSampleRecord()
    const attempt = { id: 'check-id', collected_item_id: record.id, store_id: storeAlpha.id, store_name: storeAlpha.name,
      source_platform: 'taobao', source_item_id: record.item_id, source_url: record.source_url, canonical_url: record.canonical_url,
      target_platform: 'taobao', endpoint_mode: 'v2', target_item_id: '200000000008', status: 'awaiting_verification', payload: {},
      created_at: record.collected_at, updated_at: record.updated_at }
    record.publish_records = [attempt]
    const confirm = vi.spyOn(publishApi, 'confirmCreated').mockResolvedValue({ ...attempt, status: 'needs_desc_backfill' })
    const execute = vi.spyOn(publishApi, 'execute').mockResolvedValue({ collected_item_id: record.id, results: [], published_stores: [] })
    render(wrap(<CollectedItemDetailPanel record={record} stores={[storeAlpha]} selectedStore={storeAlpha} onRefreshCollect={vi.fn()} onRecordUpdated={vi.fn()} />))
    fireEvent.click(screen.getByRole('button', { name: '发布记录 (1)' }))
    fireEvent.click(screen.getByRole('button', { name: /确认已建品/ }))
    fireEvent.click(await screen.findByRole('button', { name: '继续补详情' }))
    expect(confirm).toHaveBeenCalledWith('check-id', '200000000008')
    expect(execute).toHaveBeenCalledWith(expect.objectContaining({ store_ids: [storeAlpha.id], target_platform: 'taobao', resume_description: true }))
  })

  it('supports xwb channel quota check and execute payload', async () => {
    const record = makeSampleRecord()
    const updated = vi.fn()
    const statusSpy = vi.spyOn(publishApi, 'xwbStatus').mockResolvedValue({
      base_url: 'http://c-topapi.xiaoweibao.net',
      vendor_store_name: 'acme',
      is_tmall: false,
      ok: true,
      publish_count: 9,
      count_result: { ok: true, code: 200, status: 200, message: 'ok' },
      cookie_check: null,
    })
    const executeSpy = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: record.id,
      results: [],
      published_stores: [],
    })
    render(wrap(<CollectedItemDetailPanel
      record={record}
      stores={[storeAlpha]}
      selectedStore={storeAlpha}
      onRefreshCollect={vi.fn()}
      onRecordUpdated={updated}
    />))

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    fireEvent.change(screen.getByLabelText('发布通道'), { target: { value: 'xwb' } })
    expect(screen.getByRole('option', { name: '店淘云线路(厂商代提交)' })).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('厂商侧店铺名 (name)'), { target: { value: 'acme' } })
    fireEvent.click(screen.getByRole('button', { name: '查询厂商发布额度/状态' }))
    expect(await screen.findByText(/GetPublishCount: 9/)).toBeInTheDocument()
    expect(statusSpy).toHaveBeenCalledWith(expect.objectContaining({
      store_id: 'store-alpha',
      xwb_store_name: 'acme',
      check_cookie: false,
    }))

    fireEvent.click(screen.getByRole('button', { name: /提交发布到选中的/ }))
    await waitFor(() => expect(updated).toHaveBeenCalledWith(record.id, []))
    expect(executeSpy).toHaveBeenCalledWith(expect.objectContaining({
      channel: 'xwb',
      xwb_store_name: 'acme',
    }))
  })

  it('renders bounded warehouse panel with clear non-override copy and keeps existing controls intact', () => {
    render(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord()}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))

    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })
    expect(panel).toBeInTheDocument()
    expect(within(panel).getByText(/卖家编辑页当前资料/)).toBeInTheDocument()
    expect(within(panel).getByText(/在售原品不修改/)).toBeInTheDocument()
    expect(within(panel).getByText(/不读取「2\. 编辑五段发布字段」/)).toBeInTheDocument()

    // Existing controls remain present and usable
    expect(screen.getByLabelText('发布通道')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '预检 & 预览五段 Payload' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /提交发布到选中的 1 家店铺/ })).toBeInTheDocument()

    // Before prepare, execute is disabled
    expect(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' })).toBeEnabled()
    expect(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })).toBeDisabled()
  })

  it('enforces single-store + source=taobao + target=taobao + channel=local eligibility rules', () => {
    const { rerender } = render(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord()}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })
    const prepareBtn = () =>
      within(panel).getByRole('button', { name: /读取卖家上架资料/ })
    const executeBtn = () =>
      within(panel).getByRole('button', { name: /放入仓库/ })

    expect(prepareBtn()).toBeEnabled()

    // Multi-store selection disables warehouse panel
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝二店/ }))
    expect(within(panel).getByText(/当前已勾选 2 家店铺/)).toBeInTheDocument()
    expect(prepareBtn()).toBeDisabled()
    expect(executeBtn()).toBeDisabled()

    // Back to single store, then switch channel to duotao/cloud -> disabled
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝二店/ }))
    expect(prepareBtn()).toBeEnabled()
    fireEvent.change(screen.getByLabelText('发布通道'), { target: { value: 'duotao' } })
    expect(within(panel).getByText(/仅支持本地千牛通道/)).toBeInTheDocument()
    expect(prepareBtn()).toBeDisabled()
    expect(executeBtn()).toBeDisabled()

    fireEvent.change(screen.getByLabelText('发布通道'), { target: { value: 'cloud' } })
    expect(prepareBtn()).toBeDisabled()

    // Back to local, switch target platform to tmall -> disabled
    fireEvent.change(screen.getByLabelText('发布通道'), { target: { value: 'local' } })
    expect(prepareBtn()).toBeEnabled()
    const targetPlatSelect = screen.getByDisplayValue('淘宝 (item.upload.taobao.com)')
    fireEvent.change(targetPlatSelect, { target: { value: 'tmall' } })
    expect(within(panel).getByText(/仅支持淘宝（target=taobao）/)).toBeInTheDocument()
    expect(prepareBtn()).toBeDisabled()

    // Back to taobao target, rerender with non-taobao source -> disabled
    fireEvent.change(targetPlatSelect, { target: { value: 'taobao' } })
    rerender(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord({ platform: '1688' })}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    expect(within(panel).getByText(/仅支持淘宝商品（source=taobao）/)).toBeInTheDocument()
    expect(prepareBtn()).toBeDisabled()
    expect(executeBtn()).toBeDisabled()
  })

  it('prepares seller data, displays all fields including empty dispatch_time, restricts freight_template to select list, and executes warehoused flow', async () => {
    const prepareSpy = vi.spyOn(publishApi, 'prepareWarehouse').mockResolvedValue(
      makePreparePayload({ dispatch_time: '' }),
    )
    const executeSpy = vi.spyOn(publishApi, 'executeWarehouse').mockResolvedValue({
      status: 'warehoused',
      record_id: 'wh-rec-1',
      target_item_id: '200000000001',
      message: '已复制 1 件商品到仓库',
    })
    const onRecordUpdated = vi.fn()

    render(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord()}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={onRecordUpdated}
        />,
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))

    // Edit 5-part title override to prove warehouse flow ignores it
    const titleInput = screen.getByDisplayValue('示例纯棉短袖T恤')
    fireEvent.change(titleInput, { target: { value: '五段覆盖标题不应传入入仓' } })

    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })
    fireEvent.click(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' }))

    await waitFor(() => {
      expect(prepareSpy).toHaveBeenCalledTimes(1)
    })
    expect(prepareSpy).toHaveBeenCalledWith({
      collected_item_id: 'rec-demo-1',
      store_id: 'store-alpha',
    })
    expect(onRecordUpdated).toHaveBeenCalledWith('rec-demo-1')

    expect(within(panel).getByText('卖家页最新示例纯棉短袖T恤')).toBeInTheDocument()
    expect(within(panel).getByText('浙江省杭州市')).toBeInTheDocument()
    expect(within(panel).getByText('0.35')).toBeInTheDocument()
    expect(within(panel).getByText('未设置')).toBeInTheDocument()
    expect(within(panel).getByText('4')).toBeInTheDocument()
    expect(within(panel).getByText('5')).toBeInTheDocument()

    // Freight template uses select only (no text input) and defaults to source template
    expect(within(panel).queryByRole('textbox')).not.toBeInTheDocument()
    const templateSelect = within(panel).getByLabelText('入仓运费模板') as HTMLSelectElement
    expect(templateSelect.value).toBe('默认包邮模板')
    fireEvent.change(templateSelect, { target: { value: '偏远地区模板' } })
    expect(templateSelect.value).toBe('偏远地区模板')

    const executeBtn = within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })
    expect(executeBtn).toBeEnabled()
    fireEvent.click(executeBtn)

    await waitFor(() => {
      expect(executeSpy).toHaveBeenCalledTimes(1)
    })
    expect(executeSpy).toHaveBeenCalledWith({
      collected_item_id: 'rec-demo-1',
      store_id: 'store-alpha',
      freight_template: '偏远地区模板',
    })
    expect(onRecordUpdated).toHaveBeenCalledTimes(2)

    expect(within(panel).getByText('已入仓')).toBeInTheDocument()
    expect(within(panel).getByText(/200000000001/)).toBeInTheDocument()
    expect(within(panel).getByText('已复制 1 件商品到仓库')).toBeInTheDocument()
    // Locked after completion to prevent duplicate submission
    expect(executeBtn).toBeDisabled()
  })

  it.each(['not_created', 'warehoused'] as const)('resolves a pending warehouse attempt after reopening (%s)', async outcome => {
    const fetchMock = vi.fn(async (path: string, init?: RequestInit) => ({
      ok: true, status: 200, json: async () => path.endsWith('/confirm')
        ? { status: outcome === 'warehoused' ? 'warehoused' : 'precheck_failed', record_id: 'wh-1', message: '核查结果已保存' }
        : { status: 'awaiting_verification', record_id: 'wh-1', message: '等待人工核查', updated_at: 'revision-1' },
      sent: init,
    }))
    vi.stubGlobal('fetch', fetchMock)
    render(wrap(<CollectedItemDetailPanel record={makeSampleRecord()} stores={[storeAlpha]} selectedStore={storeAlpha} onRefreshCollect={vi.fn()} onRecordUpdated={vi.fn()} />))
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    const panel = within(screen.getByRole('region', { name: '本店商品放入仓库' }))
    fireEvent.click(panel.getByRole('button', { name: /读取卖家上架资料/ }))
    if (outcome === 'warehoused') {
      fireEvent.change(await panel.findByLabelText('核查到的新商品 ID'), { target: { value: '200000000009' } })
    }
    fireEvent.click(await panel.findByRole('button', { name: outcome === 'warehoused' ? '确认已入仓' : '确认仓库未建品' }))
    expect(await panel.findByText('核查结果已保存')).toBeInTheDocument()
    const requests = fetchMock.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body || '{}'))])
    expect(requests).toContainEqual(['/api/publish/warehouse/confirm', expect.objectContaining({ collected_item_id: 'rec-demo-1', store_id: 'store-alpha', outcome, ...(outcome === 'warehoused' ? { target_item_id: '200000000009' } : {}) })])
    expect(requests.some(([path]) => path.endsWith('/execute'))).toBe(false)
  })

  it('cannot execute when prepare returns no freight templates, and requires explicit pick if source template is absent from options', async () => {
    const prepSpy = vi
      .spyOn(publishApi, 'prepareWarehouse')
      .mockResolvedValueOnce(makePreparePayload({ freight_template: '', freight_options: [] }))
      .mockResolvedValueOnce(
        makePreparePayload({
          freight_template: '源模板不存在',
          freight_options: ['可选模板A', '可选模板B'],
        }),
      )

    render(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord()}
          stores={[storeAlpha]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })
    fireEvent.click(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' }))

    await waitFor(() => {
      expect(within(panel).getByText(/未返回可用运费模板列表/)).toBeInTheDocument()
    })
    expect(within(panel).getByLabelText('入仓运费模板')).toBeDisabled()
    expect(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })).toBeDisabled()

    // Second prepare: options exist but source template not in list -> must pick manually
    fireEvent.click(within(panel).getByRole('button', { name: '重新读取卖家上架资料' }))
    await waitFor(() => {
      expect(prepSpy).toHaveBeenCalledTimes(2)
    })
    const sel = within(panel).getByLabelText('入仓运费模板') as HTMLSelectElement
    expect(sel.value).toBe('')
    expect(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })).toBeDisabled()
    fireEvent.change(sel, { target: { value: '可选模板B' } })
    expect(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })).toBeEnabled()
  })

  it('prevents double-click on prepare and execute and does not auto-retry on errors or outcomes', async () => {
    const prepDef = createDeferred<WarehousePrepareResponse>()
    const execDef = createDeferred<WarehouseExecuteResponse>()
    const prepareSpy = vi.spyOn(publishApi, 'prepareWarehouse').mockReturnValueOnce(prepDef.promise)
    const executeSpy = vi.spyOn(publishApi, 'executeWarehouse').mockReturnValueOnce(execDef.promise)

    render(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord()}
          stores={[storeAlpha]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })
    const prepBtn = within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' })

    // Synchronous double click while in-flight
    fireEvent.click(prepBtn)
    fireEvent.click(prepBtn)
    expect(prepareSpy).toHaveBeenCalledTimes(1)

    prepDef.resolve(makePreparePayload())
    await waitFor(() => {
      expect(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })).toBeEnabled()
    })

    const execBtn = within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })
    fireEvent.click(execBtn)
    fireEvent.click(execBtn)
    expect(executeSpy).toHaveBeenCalledTimes(1)

    execDef.resolve({
      status: 'awaiting_verification',
      record_id: 'wh-rec-await',
      target_item_id: '200000000002',
      message: '提交结果待确认，请核查仓库',
    })

    await waitFor(() => {
      expect(within(panel).getByText('待核查仓库')).toBeInTheDocument()
    })
    expect(within(panel).getByText(/请勿重复提交/)).toBeInTheDocument()
    expect(executeSpy).toHaveBeenCalledTimes(1)
    expect(execBtn).toBeDisabled()
  })

  it('handles already_warehoused, precheck_failed, and rejected execute error cleanly without retry', async () => {
    const prepareSpy = vi.spyOn(publishApi, 'prepareWarehouse').mockResolvedValue(makePreparePayload())
    const executeSpy = vi
      .spyOn(publishApi, 'executeWarehouse')
      .mockResolvedValueOnce({
        status: 'precheck_failed',
        record_id: 'wh-rec-precheck',
        message: '在售状态校验未通过',
      })
      .mockResolvedValueOnce({
        status: 'already_warehoused',
        record_id: 'wh-rec-already',
        target_item_id: '200000000003',
        message: '仓库中已存在该商品副本',
      })
      .mockRejectedValueOnce(new Error('会话已失效'))

    const onRecordUpdated = vi.fn()
    render(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord()}
          stores={[storeAlpha]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={onRecordUpdated}
        />,
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })

    // 1. precheck_failed
    fireEvent.click(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' }))
    await waitFor(() => expect(prepareSpy).toHaveBeenCalledTimes(1))
    fireEvent.click(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' }))
    await waitFor(() => {
      expect(within(panel).getByText('预检未通过')).toBeInTheDocument()
      expect(within(panel).getByText('在售状态校验未通过')).toBeInTheDocument()
    })
    expect(executeSpy).toHaveBeenCalledTimes(1)
    expect(onRecordUpdated).toHaveBeenCalledTimes(2)

    // 2. re-prepare -> already_warehoused
    fireEvent.click(within(panel).getByRole('button', { name: '重新读取卖家上架资料' }))
    await waitFor(() => expect(prepareSpy).toHaveBeenCalledTimes(2))
    fireEvent.click(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' }))
    await waitFor(() => {
      expect(within(panel).getByText('已在仓库')).toBeInTheDocument()
      expect(within(panel).getByText('仓库中已存在该商品副本')).toBeInTheDocument()
      expect(within(panel).getByText(/200000000003/)).toBeInTheDocument()
    })
    expect(executeSpy).toHaveBeenCalledTimes(2)
    expect(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })).toBeDisabled()

    // 3. re-prepare -> network/API error
    fireEvent.click(within(panel).getByRole('button', { name: '重新读取卖家上架资料' }))
    await waitFor(() => expect(prepareSpy).toHaveBeenCalledTimes(3))
    fireEvent.click(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' }))
    await waitFor(() => {
      expect(within(panel).getByText(/入仓执行失败：会话已失效/)).toBeInTheDocument()
    })
    expect(executeSpy).toHaveBeenCalledTimes(3)
  })

  it('clears old prepare state when target changes and ignores stale out-of-order prepare responses', async () => {
    const slowStoreAlphaPrep = createDeferred<WarehousePrepareResponse>()
    const fastStoreBetaPrep = createDeferred<WarehousePrepareResponse>()

    vi.spyOn(publishApi, 'prepareWarehouse')
      .mockImplementationOnce(() => slowStoreAlphaPrep.promise)
      .mockImplementationOnce(() => fastStoreBetaPrep.promise)

    const { rerender } = render(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord({ collect_store_id: 'store-alpha' })}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })

    // Start slow prepare on store-alpha
    fireEvent.click(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' }))

    // Switch store from store-alpha -> store-beta before store-alpha resolves
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝二店/ }))
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝一店/ }))

    rerender(wrap(<CollectedItemDetailPanel record={makeSampleRecord({ id: 'rec-beta', collect_store_id: 'store-beta' })}
      stores={[storeAlpha, storeBeta]} selectedStore={storeAlpha} onRefreshCollect={vi.fn()} onRecordUpdated={vi.fn()} />))
    // Start fast prepare on store-beta
    fireEvent.click(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' }))
    fastStoreBetaPrep.resolve(
      makePreparePayload({
        store_id: 'store-beta',
        title: '二店最新标题',
        freight_template: '二店模板',
        freight_options: ['二店模板'],
      }),
    )

    await waitFor(() => {
      expect(within(panel).getByText('二店最新标题')).toBeInTheDocument()
    })

    // Now stale store-alpha response arrives late -> MUST be ignored
    slowStoreAlphaPrep.resolve(
      makePreparePayload({
        store_id: 'store-alpha',
        title: '一店过期标题',
        freight_template: '一店过期模板',
        freight_options: ['一店过期模板'],
      }),
    )

    await waitFor(() => {
      expect(within(panel).getByText('二店最新标题')).toBeInTheDocument()
    })
    expect(within(panel).queryByText('一店过期标题')).not.toBeInTheDocument()

    // Switching back to store-alpha clears store-beta's prepareData
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝一店/ }))
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝二店/ }))
    expect(within(panel).queryByText('二店最新标题')).not.toBeInTheDocument()
    expect(within(panel).queryByText('一店过期标题')).not.toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' })).toBeDisabled()

    rerender(wrap(<CollectedItemDetailPanel record={makeSampleRecord()}
      stores={[storeAlpha, storeBeta]} selectedStore={storeAlpha} onRefreshCollect={vi.fn()} onRecordUpdated={vi.fn()} />))
    // Same record.id with refreshed detail keeps current prepare; changing record.id clears it
    vi.spyOn(publishApi, 'prepareWarehouse').mockResolvedValueOnce(
      makePreparePayload({ title: '一店新读取标题' }),
    )
    fireEvent.click(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' }))
    await waitFor(() => {
      expect(within(panel).getByText('一店新读取标题')).toBeInTheDocument()
    })

    // Update detail/collected_at for same record.id (simulating prepare refresh) -> stays visible
    rerender(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord({ collected_at: '2026-11-26T08:05:00Z' })}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    expect(within(panel).getByText('一店新读取标题')).toBeInTheDocument()

    // Switch to another collected record -> clears prepareData
    rerender(
      wrap(
        <CollectedItemDetailPanel
          record={makeSampleRecord({ id: 'rec-demo-2', item_id: '100000000009' })}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    expect(within(panel).queryByText('一店新读取标题')).not.toBeInTheDocument()
  })

  it('maps warehouse history statuses to Chinese, keeps drafts/failures out of 「已发布店铺」 bar, and preserves main list short badges', async () => {
    expect(publishStatusBadge('warehoused').label).toBe('已入仓')
    expect(publishStatusBadge('already_warehoused').label).toBe('已在仓库')
    expect(publishStatusBadge('awaiting_verification').label).toBe('待核查仓库')
    expect(publishStatusBadge('prepared').label).toBe('已预备(待入仓)')
    expect(publishStatusBadge('precheck_failed').label).toBe('预检未通过')

    const summaryDraftOnly: CollectedItemSummary = {
      ...makeSampleRecord(),
      id: 'rec-draft-only',
      title: '仅预备未入仓商品',
      published_stores: [
        {
          record_id: 'pub-prep',
          store_id: 'store-alpha',
          store_name: '示例淘宝一店',
          status: 'prepared',
          target_platform: 'taobao',
          updated_at: '2026-11-26T08:10:00Z',
        },
      ],
    }

    const detailMixed: CollectedItemDetail = {
      ...makeSampleRecord(),
      id: 'rec-draft-only',
      title: '仅预备未入仓商品',
      published_stores: [
        {
          record_id: 'pub-prep',
          store_id: 'store-alpha',
          store_name: '示例淘宝一店',
          status: 'prepared',
          target_platform: 'taobao',
          updated_at: '2026-11-26T08:10:00Z',
        },
        {
          record_id: 'pub-wh',
          store_id: 'store-beta',
          store_name: '示例淘宝二店',
          status: 'warehoused',
          target_platform: 'taobao',
          target_item_id: '200000000088',
          published_at: '2026-11-26T08:12:00Z',
          updated_at: '2026-11-26T08:12:00Z',
        },
      ],
      publish_records: [
        {
          id: 'pub-wh',
          collected_item_id: 'rec-draft-only',
          store_id: 'store-beta',
          store_name: '示例淘宝二店',
          source_platform: 'taobao',
          source_item_id: '100000000001',
          source_url: 'https://example.com/item?id=100000000001',
          canonical_url: 'https://example.com/item?id=100000000001',
          target_platform: 'taobao',
          endpoint_mode: 'warehouse_copy',
          target_item_id: '200000000088',
          status: 'warehoused',
          payload: {},
          created_at: '2026-11-26T08:12:00Z',
          updated_at: '2026-11-26T08:12:00Z',
        },
        {
          id: 'pub-prep',
          collected_item_id: 'rec-draft-only',
          store_id: 'store-alpha',
          store_name: '示例淘宝一店',
          source_platform: 'taobao',
          source_item_id: '100000000001',
          source_url: 'https://example.com/item?id=100000000001',
          canonical_url: 'https://example.com/item?id=100000000001',
          target_platform: 'taobao',
          endpoint_mode: 'warehouse_copy',
          status: 'prepared',
          payload: {},
          created_at: '2026-11-26T08:10:00Z',
          updated_at: '2026-11-26T08:10:00Z',
        },
      ],
    }

    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [summaryDraftOnly],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(detailMixed)

    render(wrap(<CollectItemPane stores={[storeAlpha, storeBeta]} selectedStore={storeAlpha} />))

    await waitFor(() => {
      expect(screen.getByText('仅预备未入仓商品')).toBeInTheDocument()
    })
    // Main list short badge shows Chinese status
    expect(screen.getByText(/示例淘宝一店: 已预备\(待入仓\)/)).toBeInTheDocument()

    // Open detail
    fireEvent.click(screen.getByText('仅预备未入仓商品'))
    await waitFor(() => {
      expect(screen.getByText('已发布店铺：')).toBeInTheDocument()
    })

    // 「已发布店铺：」 contains ONLY succeeded store-beta (已入仓), NOT store-alpha (已预备)
    const publishedBar = screen.getByText('已发布店铺：').parentElement!
    expect(within(publishedBar).getByText('示例淘宝二店')).toBeInTheDocument()
    expect(within(publishedBar).getByText(/已入仓/)).toBeInTheDocument()
    expect(within(publishedBar).queryByText('示例淘宝一店')).not.toBeInTheDocument()

    // 「发布记录：」 bar holds the draft/unsuccessful store-alpha entry
    const attemptBar = screen.getByText('发布记录：').parentElement!
    expect(within(attemptBar).getByText('示例淘宝一店')).toBeInTheDocument()
    expect(within(attemptBar).getByText(/已预备\(待入仓\)/)).toBeInTheDocument()

    // Also verify when there are zero succeeded stores (only draft/prepared), 「已发布店铺：」 shows empty hint
    const detailOnlyDraft: CollectedItemDetail = {
      ...detailMixed,
      published_stores: [detailMixed.published_stores[0]],
    }
    const { unmount } = render(
      wrap(
        <CollectedItemDetailPanel
          record={detailOnlyDraft}
          stores={[storeAlpha, storeBeta]}
          selectedStore={storeAlpha}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    expect(screen.getByText('暂无任何店铺发布过此链接')).toBeInTheDocument()
    unmount()

    // Check history tab Chinese status & endpoint mode label
    fireEvent.click(screen.getByRole('button', { name: '发布记录 (2)' }))
    expect(screen.getAllByText(/本店入仓 \(warehouse_copy\)/).length).toBe(2)
  })

  it('refreshes main list and history tab end-to-end inside CollectItemPane after warehouse execute', async () => {
    const initialSummary: CollectedItemSummary = {
      ...makeSampleRecord(),
      published_stores: [],
    }
    const preparedSummary: CollectedItemSummary = {
      ...initialSummary,
      published_stores: [
        {
          record_id: 'wh-prep-1',
          store_id: 'store-alpha',
          store_name: '示例淘宝一店',
          status: 'prepared',
          target_platform: 'taobao',
          updated_at: '2026-11-26T08:05:00Z',
        },
      ],
    }
    const warehousedSummary: CollectedItemSummary = {
      ...initialSummary,
      published_stores: [
        {
          record_id: 'wh-rec-99',
          store_id: 'store-alpha',
          store_name: '示例淘宝一店',
          status: 'warehoused',
          target_platform: 'taobao',
          target_item_id: '200000000099',
          published_at: '2026-11-26T08:10:00Z',
          updated_at: '2026-11-26T08:10:00Z',
        },
      ],
    }

    const initialDetail = makeSampleRecord()
    const preparedDetail: CollectedItemDetail = {
      ...initialDetail,
      collected_at: '2026-11-26T08:05:00Z',
      published_stores: preparedSummary.published_stores,
      publish_records: [
        {
          id: 'wh-prep-1',
          collected_item_id: 'rec-demo-1',
          store_id: 'store-alpha',
          store_name: '示例淘宝一店',
          source_platform: 'taobao',
          source_item_id: '100000000001',
          source_url: 'https://example.com/item?id=100000000001',
          canonical_url: 'https://example.com/item?id=100000000001',
          target_platform: 'taobao',
          endpoint_mode: 'warehouse_copy',
          status: 'prepared',
          payload: {},
          created_at: '2026-11-26T08:05:00Z',
          updated_at: '2026-11-26T08:05:00Z',
        },
      ],
    }
    const warehousedDetail: CollectedItemDetail = {
      ...initialDetail,
      collected_at: '2026-11-26T08:05:00Z',
      published_stores: warehousedSummary.published_stores,
      publish_records: [
        {
          id: 'wh-rec-99',
          collected_item_id: 'rec-demo-1',
          store_id: 'store-alpha',
          store_name: '示例淘宝一店',
          source_platform: 'taobao',
          source_item_id: '100000000001',
          source_url: 'https://example.com/item?id=100000000001',
          canonical_url: 'https://example.com/item?id=100000000001',
          target_platform: 'taobao',
          endpoint_mode: 'warehouse_copy',
          target_item_id: '200000000099',
          status: 'warehoused',
          payload: {},
          error: '已入仓 1 件不在售',
          published_at: '2026-11-26T08:10:00Z',
          created_at: '2026-11-26T08:10:00Z',
          updated_at: '2026-11-26T08:10:00Z',
        },
      ],
    }

    vi.spyOn(collectApi, 'listRecords')
      .mockResolvedValueOnce({ total: 1, limit: 50, offset: 0, items: [initialSummary] })
      .mockResolvedValueOnce({ total: 1, limit: 50, offset: 0, items: [preparedSummary] })
      .mockResolvedValue({ total: 1, limit: 50, offset: 0, items: [warehousedSummary] })

    vi.spyOn(collectApi, 'getRecord')
      .mockResolvedValueOnce(initialDetail)
      .mockResolvedValueOnce(preparedDetail)
      .mockResolvedValue(warehousedDetail)

    vi.spyOn(publishApi, 'prepareWarehouse').mockResolvedValue(makePreparePayload())
    vi.spyOn(publishApi, 'executeWarehouse').mockResolvedValue({
      status: 'warehoused',
      record_id: 'wh-rec-99',
      target_item_id: '200000000099',
      message: '已入仓 1 件不在售',
    })

    render(wrap(<CollectItemPane stores={[storeAlpha]} selectedStore={storeAlpha} />))

    await waitFor(() => {
      expect(screen.getByText('示例纯棉短袖T恤')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByText('示例纯棉短袖T恤'))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: '发布到店铺' })).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))

    const panel = screen.getByRole('region', { name: '本店商品放入仓库' })
    fireEvent.click(within(panel).getByRole('button', { name: '读取卖家上架资料（预备入仓）' }))

    await waitFor(() => {
      expect(screen.getByText(/示例淘宝一店: 已预备\(待入仓\)/)).toBeInTheDocument()
    })
    // Unsuccessful prepared draft stays out of 「已发布店铺：」 bar
    expect(screen.getByText('暂无任何店铺发布过此链接')).toBeInTheDocument()

    // Execute warehouse
    fireEvent.click(within(panel).getByRole('button', { name: '放入仓库（1件·不上架）' }))
    await waitFor(() => {
      expect(screen.getByText(/示例淘宝一店: 已入仓/)).toBeInTheDocument()
    })
    const publishedBar = screen.getByText('已发布店铺：').parentElement!
    expect(within(publishedBar).getByText('示例淘宝一店')).toBeInTheDocument()
    expect(within(publishedBar).getByText(/#200000000099/)).toBeInTheDocument()

    // History tab updated and shows positive note instead of error prefix
    fireEvent.click(screen.getByRole('button', { name: '发布记录 (1)' }))
    expect(screen.getByText(/说明: 已入仓 1 件不在售/)).toBeInTheDocument()
  })
})

describe('computeWarehouseEligibility same-store guard', () => {
  const base = {
    sourcePlatform: 'taobao',
    targetPlatform: 'taobao' as const,
    publishChannel: 'local' as const,
  }
  it('requires evidence of the collecting store for same-store copy', () => {
    const result = computeWarehouseEligibility({ ...base, selectedStores: [makeStore({ id: 's1' })], collectStoreId: null })
    expect(result.eligible).toBe(false)
    expect(result.reasons.join(' ')).toContain('采集店铺')
  })
  it('is eligible when the selected store is the collecting store', () => {
    const store = makeStore({ id: 's1', platforms: ['taobao'] })
    const result = computeWarehouseEligibility({
      ...base, selectedStores: [store], collectStoreId: 's1',
    })
    expect(result.eligible).toBe(true)
    expect(result.reasons).toEqual([])
  })
  it('is not eligible when the selected store differs from the collecting store', () => {
    const store = makeStore({ id: 's2', platforms: ['taobao'] })
    const result = computeWarehouseEligibility({
      ...base, selectedStores: [store], collectStoreId: 's1',
    })
    expect(result.eligible).toBe(false)
    expect(result.reasons.some(r => r.includes('采集店铺'))).toBe(true)
  })
})
