import type { ReactElement } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { CollectItemPane } from '../components/collect/CollectItemPane'
import { api, collectApi, publishApi, type PublishListingOptions } from '../api'
import { makeStore } from '../test/factories'
import type { CollectedItemDetail, CollectedItemSummary } from '../types'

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

const localListingOptions: PublishListingOptions = {
  category_id: '50010850',
  category_options: [],
  listing: {
    freight_template: {
      required: true,
      current: null,
      options: [{ value: '示例运费模板', label: '示例运费模板' }],
    },
    shelf_status: {
      current: 'onsale',
      options: [
        { value: 'instock', label: '放入仓库' },
        { value: 'onsale', label: '立即上架' },
      ],
    },
    shelf_time: { current: '0', options: [{ value: '0', label: '立即上架' }] },
  },
  sku: { groups: [], prop_options: [], values_by_pid: {} },
}

async function chooseFreightTemplate() {
  fireEvent.click(screen.getByRole('button', { name: '读取已选店铺的发布选项' }))
  fireEvent.change(await screen.findByLabelText('运费模板'), {
    target: { value: '示例运费模板' },
  })
}

describe('CollectItemPane with persisted records & store publish status', () => {
  const store1 = makeStore({ id: 'store-1', name: '淘宝一店', platforms: ['taobao'] })
  const store2 = makeStore({ id: 'store-2', name: '天猫二店', platforms: ['tmall'] })

  const sampleSummary: CollectedItemSummary = {
    id: 'rec-1',
    platform: 'taobao',
    item_id: '100000000001',
    source_url: 'https://item.taobao.com/item.htm?id=100000000001',
    canonical_url: 'https://item.taobao.com/item.htm?id=100000000001',
    collect_store_id: 'store-1',
    collect_store_name: '淘宝一店',
    title: '儿童纯棉内裤四条装',
    price: '36.9',
    origin_price: '39.9',
    category_id: '50010850',
    shop_name: '示范母婴店',
    seller_nick: 'demo_seller',
    images: ['https://img.alicdn.com/a.jpg'],
    images_3_4: ['https://img.alicdn.com/a_34.jpg'],
    sku_count: 1,
    raw_source: 'ice_ssr',
    collect_count: 1,
    collected_at: '2026-11-26T06:00:00Z',
    updated_at: '2026-11-26T06:00:00Z',
    published_stores: [
      {
        record_id: 'pub-1',
        store_id: 'store-1',
        store_name: '淘宝一店',
        status: 'published',
        target_platform: 'taobao',
        target_item_id: '888001122',
        published_at: '2026-11-26T06:10:00Z',
        updated_at: '2026-11-26T06:10:00Z',
      },
    ],
  }

  const sampleDetail: CollectedItemDetail = {
    ...sampleSummary,
    detail: {
      item_id: '100000000001',
      platform: 'taobao',
      title: '儿童纯棉内裤四条装',
      price: '36.9',
      origin_price: '39.9',
      category_id: '50010850',
      images: ['https://img.alicdn.com/a.jpg'],
      images_3_4: ['https://img.alicdn.com/a_34.jpg'],
      skus: [
        {
          skuId: '4691',
          propPath: '1627207:28320',
          price: '36.9',
          origin_price: '39.9',
          quantity: 200,
          logistics_time: '预计后天送达',
        },
      ],
      sku_props: [
        {
          pid: '1627207',
          name: '颜色分类',
          hasImage: 'true',
          values: [{ vid: '28320', name: '白色', image: '' }],
        },
      ],
      props: [{ name: '面料', values: ['纯棉'] }],
    },
    publish_records: [
      {
        id: 'pub-1',
        collected_item_id: 'rec-1',
        store_id: 'store-1',
        store_name: '淘宝一店',
        source_platform: 'taobao',
        source_item_id: '100000000001',
        source_url: 'https://item.taobao.com/item.htm?id=100000000001',
        canonical_url: 'https://item.taobao.com/item.htm?id=100000000001',
        target_platform: 'taobao',
        endpoint_mode: 'v2',
        target_item_id: '888001122',
        status: 'published',
        payload: { id: '100000000001_taobao' },
        created_at: '2026-11-26T06:10:00Z',
        updated_at: '2026-11-26T06:10:00Z',
      },
    ],
  }

  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('opens and retries the blocked product collection through its own handle', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({ total: 0, limit: 50, offset: 0, items: [] })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    const post = vi.spyOn(api, 'post')
      .mockResolvedValueOnce({
        ok: false, access_status: 'verification_required', human_required: true,
        human_action_hint: '商品页等待人工处理', takeover_id: 'item-demo',
      })
      .mockResolvedValueOnce({ focused: true })
      .mockResolvedValueOnce({ record_id: 'rec-1' })
    const onCollected = vi.fn()
    render(wrap(<CollectItemPane stores={[store1]} selectedStore={store1} onCollected={onCollected} />))
    fireEvent.change(screen.getAllByPlaceholderText('粘贴淘宝/天猫/1688/抖音链接或 ID')[0], {
      target: { value: '100000000099' },
    })
    fireEvent.click(screen.getAllByRole('button', { name: '开始采集' })[0])
    expect(await screen.findByText('商品页等待人工处理')).toBeInTheDocument()
    expect(post).toHaveBeenNthCalledWith(1, '/api/collect/item', {
      url: '100000000099', store_id: 'store-1', human_takeover: true,
    }, expect.any(Object))
    expect(onCollected).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '打开验证页' }))
    await waitFor(() => expect(post).toHaveBeenNthCalledWith(2, '/api/collect/takeovers/item-demo/human-page'))
    fireEvent.click(screen.getByRole('button', { name: '重试本次采集' }))
    await waitFor(() => expect(post).toHaveBeenNthCalledWith(3, '/api/collect/takeovers/item-demo/retry', undefined, expect.any(Object)))
    expect(onCollected).toHaveBeenCalledWith('rec-1')
    expect(screen.queryByRole('button', { name: '打开验证页' })).toBeNull()
  })

  it('keeps the category review with its item and store and requires a fresh preview after adoption', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({ total: 1, limit: 50, offset: 0, items: [sampleSummary] })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    const preview = vi.spyOn(publishApi, 'preview').mockImplementation(async body => {
      const config = body.fix_config?.categoryFallback as { selected_cat_id?: string } | undefined
      return {
        collected_item_id: sampleDetail.id, store_id: body.store_id, store_name: '',
        target_platform: 'taobao', endpoint_mode: 'v2', passed_filters: true,
        filter_reasons: [], dropped_sku_paths: [], applied_fixes: [], fix_warnings: [],
        payload: {}, validation: { ok: true, errors: [], warnings: [] },
        goods_state: config ? { categoryFallback: {
          applied: !!config.selected_cat_id, suggested: !config.selected_cat_id, authorized: false,
          rule: config.selected_cat_id ? 'confirmed' : 'suggest', replacement_cat_id: '1001',
          replacement_cat_name: '棉织品', original_cat_id: '2001', matched_keywords: ['纯棉'], unverified: [],
        } } : {},
      }
    })
    const execute = vi.spyOn(publishApi, 'execute')
    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store1} />))
    fireEvent.click(await screen.findByText(sampleDetail.title!))
    fireEvent.click(await screen.findByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('checkbox', { name: /启用类目核对/ }))
    fireEvent.change(screen.getByRole('textbox', { name: /授权白名单/ }), { target: { value: '1001,棉织品,1,,纯棉' } })
    const check = () => fireEvent.click(screen.getByRole('button', { name: /预检 &/ }))
    const submit = () => screen.getByRole('button', { name: /提交发布到选中的/ })
    check()
    fireEvent.click(await screen.findByRole('button', { name: /采纳此类目/ }))
    expect(submit()).toBeDisabled()
    check()
    await waitFor(() => expect(submit()).toBeEnabled())
    expect(preview.mock.lastCall?.[0].fix_config?.categoryFallback).toMatchObject({ selected_cat_id: '1001' })
    fireEvent.click(screen.getByRole('checkbox', { name: /天猫二店/ }))
    expect(submit()).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: /淘宝一店/ }))
    expect(screen.getByRole('checkbox', { name: /启用类目核对/ })).not.toBeChecked()
    check()
    await waitFor(() => expect(preview.mock.lastCall?.[0].store_id).toBe(store2.id))
    expect(preview.mock.lastCall?.[0].fix_config).not.toHaveProperty('categoryFallback')
    expect(execute).not.toHaveBeenCalled()
  })

  it('lists persisted collect records, shows published stores, previews and executes publish', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    const preview = vi.spyOn(publishApi, 'preview').mockResolvedValue({
      collected_item_id: 'rec-1',
      store_id: 'store-2',
      store_name: '天猫二店',
      target_platform: 'tmall',
      endpoint_mode: 'default',
      passed_filters: true,
      filter_reasons: [],
      dropped_sku_paths: [],
      applied_fixes: [{ fix: 'FixTitle' }],
      fix_warnings: [],
      goods_state: {},
      payload: {
        id: '100000000001_tmall',
        baseInfo: { title: '儿童纯棉内裤四条装', params: '{"面料":"纯棉"}' },
        descInfo: { image: '[]' },
        videoInfo: null,
      },
      validation: { ok: true, errors: [], warnings: [] },
    })
    const listingOptionsSpy = vi
      .spyOn(publishApi, 'listingOptions')
      .mockResolvedValue(localListingOptions)
    const execSpy = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: 'rec-1',
      results: [
        {
          id: 'pub-2',
          collected_item_id: 'rec-1',
          store_id: 'store-2',
          store_name: '天猫二店',
          source_platform: 'taobao',
          source_item_id: '100000000001',
          source_url: 'https://item.taobao.com/item.htm?id=100000000001',
          canonical_url: 'https://item.taobao.com/item.htm?id=100000000001',
          target_platform: 'tmall',
          endpoint_mode: 'default',
          target_item_id: '999000111',
          status: 'published',
          payload: { listing: { shelf_status: 'instock' } },
          created_at: '2026-11-26T06:20:00Z',
          updated_at: '2026-11-26T06:20:00Z',
        },
      ],
      published_stores: [
        ...sampleSummary.published_stores,
        {
          record_id: 'pub-2',
          store_id: 'store-2',
          store_name: '天猫二店',
          status: 'published',
          target_platform: 'tmall',
          target_item_id: '999000111',
        },
      ],
    })

    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store2} />))

    await waitFor(() => {
      expect(screen.getByText('儿童纯棉内裤四条装')).toBeInTheDocument()
    })
    expect(screen.getByText(/淘宝一店: 已发布/)).toBeInTheDocument()

    fireEvent.click(screen.getByText('儿童纯棉内裤四条装'))

    await waitFor(() => {
      expect(screen.getByText('预计后天送达')).toBeInTheDocument()
    })
    expect(screen.getByText('#888001122')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    await chooseFreightTemplate()
    fireEvent.click(screen.getByRole('button', { name: '预检 & 预览五段 Payload' }))
    await screen.findByText('过滤规则通过')
    expect(preview).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      store_id: 'store-2', target_platform: 'tmall', shelf_status: 'instock',
    }))

    fireEvent.change(screen.getByDisplayValue('淘宝 (item.upload.taobao.com)'), {
      target: { value: 'tmall' },
    })
    await chooseFreightTemplate()
    expect(screen.getByRole('combobox', { name: '上架状态' })).toHaveValue('instock')
    expect(listingOptionsSpy).toHaveBeenCalledTimes(2)
    for (const [body] of listingOptionsSpy.mock.calls) {
      expect(body).toEqual(expect.objectContaining({
        collected_item_id: 'rec-1', store_id: 'store-2', target_platform: 'tmall',
      }))
    }

    fireEvent.click(screen.getByRole('button', { name: /提交发布到选中的 1 家店铺/ }))
    await waitFor(() => {
      expect(execSpy).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
        collected_item_id: 'rec-1',
        store_ids: ['store-2'],
        channel: 'local',
        target_platform: 'tmall',
        listing_by_store: { 'store-2': { freight_template: '示例运费模板', shelf_status: 'instock' } },
      }))
    })
    expect(screen.getByText(/新商品 ID: 999000111/)).toBeInTheDocument()
    expect(screen.getByText('上架状态: 放入仓库')).toBeInTheDocument()
  })


  it('sends the complete evidenced filter configuration without trimming fields', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    const preview = vi.spyOn(publishApi, 'preview').mockResolvedValue({
      collected_item_id: 'rec-1',
      store_id: 'store-2',
      store_name: '天猫二店',
      target_platform: 'taobao',
      endpoint_mode: 'v2',
      passed_filters: true,
      filter_reasons: [],
      dropped_sku_paths: [],
      applied_fixes: [],
      fix_warnings: [],
      goods_state: {},
      payload: { baseInfo: { title: 't' }, descInfo: { image: '[]' } },
      validation: { ok: true, errors: [], warnings: [] },
    })

    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store2} />))
    fireEvent.click(await screen.findByText('儿童纯棉内裤四条装'))
    fireEvent.click(await screen.findByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('button', { name: '展开高级过滤' }))

    fireEvent.click(screen.getByRole('checkbox', { name: '过滤所有违规商品' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '春季' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '冬季' }))
    fireEvent.change(screen.getByLabelText('类目过滤（每行一个）'), {
      target: { value: '内衣\n家居' },
    })
    fireEvent.change(screen.getByLabelText('品牌过滤（每行一个）'), {
      target: { value: '品牌A\n品牌B' },
    })
    fireEvent.change(screen.getByLabelText('店铺过滤（每行一个）'), {
      target: { value: '店铺A' },
    })
    fireEvent.change(screen.getByLabelText('标题过滤（每行一个）'), {
      target: { value: '违禁词' },
    })
    fireEvent.change(screen.getByLabelText('描述过滤（每行一个）'), {
      target: { value: '描述词' },
    })
    fireEvent.change(screen.getByLabelText('SKU 过滤词（每行一个）'), {
      target: { value: '瑕疵' },
    })
    fireEvent.change(screen.getByLabelText('SKU 过滤范围'), {
      target: { value: 'goods' },
    })
    fireEvent.change(screen.getByLabelText('黑名单（标题和 SKU，每行一个）'), {
      target: { value: '黑名单词' },
    })
    for (const [label, value] of [
      ['商品最低价', '10'],
      ['商品最高价', '88'],
      ['总库存下限', '5'],
      ['SKU 最低价（小于等于过滤）', '12'],
      ['SKU 最高价（大于等于过滤）', '66'],
      ['SKU 库存下限（小于等于过滤）', '3'],
      ['销量下限', '9'],
      ['详情图数量下限', '4'],
      ['标题英文字母上限', '20'],
    ] as const) {
      fireEvent.change(screen.getByLabelText(label), { target: { value } })
    }

    fireEvent.click(screen.getByRole('button', { name: '预检 & 预览五段 Payload' }))
    await waitFor(() => expect(preview).toHaveBeenCalledTimes(1))
    expect(preview.mock.calls[0][0].filter_config).toEqual({
      noSku: false,
      notBaoYou: false,
      type: ['all'],
      jiJie: ['chun', 'dong'],
      cat: ['内衣', '家居'],
      brand: '品牌A\n品牌B',
      seller: '店铺A',
      title: '违禁词',
      desc: '描述词',
      sku: '瑕疵',
      skuOption: 'goods',
      price: { min: 10, max: 88 },
      kuCun: { min: 5 },
      skuPrice: { min: 12, max: 66 },
      skuKuCun: { min: 3 },
      sale: { min: 9 },
      detailImg: { min: 4 },
      titleEng: { max: 20 },
      black: '黑名单词',
    })
  })

  it('reuses the selected category when correcting a missing attribute after a refresh', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1, limit: 50, offset: 0, items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockImplementation(async () => structuredClone(sampleDetail))
    vi.spyOn(publishApi, 'listingOptions').mockResolvedValue({ ...localListingOptions, category_id: '20002' })
    const prop = {
      name: 'p-2', label: '示例场景', field: '示例场景 (p-2)', multiple: true,
      reason: 'choose_required', options: [{ text: 'A B', value: 21 }, { text: 'C', value: 22 }],
    }
    const execute = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: sampleDetail.id, published_stores: [],
      results: [
        { ...sampleDetail.publish_records![0], status: 'failed', target_item_id: null,
          fix_log: [{ missing_props: JSON.stringify([prop]) }] },
        { ...sampleDetail.publish_records![0], id: 'second-result', store_id: store2.id,
          store_name: store2.name, status: 'published' },
      ],
    })
    const save = vi.spyOn(publishApi, 'saveCategoryProps').mockResolvedValue({
      category_id: '20002', store_id: store1.id, props: { 'p-2': ['A B'] },
    })
    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store1} />))
    fireEvent.click(await screen.findByText(sampleSummary.title))
    fireEvent.click(await screen.findByRole('button', { name: '发布到店铺' }))
    fireEvent.change(screen.getByDisplayValue(sampleSummary.category_id!), { target: { value: '20002' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /天猫二店/ }))
    fireEvent.click(screen.getByRole('button', { name: '读取已选店铺的发布选项' }))
    for (const select of await screen.findAllByLabelText('运费模板')) {
      fireEvent.change(select, { target: { value: '示例运费模板' } })
    }
    fireEvent.click(screen.getByRole('button', { name: /提交发布到选中的 2 家店铺/ }))
    const field = await screen.findByRole('listbox', { name: prop.label })
    expect(execute.mock.calls[0][0].store_ids).toEqual([store1.id, store2.id])
    expect(execute.mock.calls[0][0].overrides).not.toHaveProperty('paramsArr')
    fireEvent.change(field, { target: { value: 'A B' } })
    fireEvent.click(screen.getByRole('button', { name: '保存为该店该类目默认值' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith(store1.id, '20002', { 'p-2': ['A B'] }, { merge: true }))
    fireEvent.click(screen.getByRole('button', { name: '填好了，重试发布' }))
    await waitFor(() => expect(execute).toHaveBeenCalledTimes(2))
    expect(execute.mock.calls[1][0]).toMatchObject({
      store_ids: [store1.id], overrides: { cateId: '20002' },
      cat_prop_by_store: { [store1.id]: { 'p-2': ['A B'] } },
    })
  })

  it('offers a publish channel selector, defaults to local, and sends the chosen channel', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    vi.spyOn(publishApi, 'preview').mockResolvedValue({
      collected_item_id: 'rec-1',
      store_id: 'store-2',
      store_name: '天猫二店',
      target_platform: 'taobao',
      endpoint_mode: 'v2',
      passed_filters: true,
      filter_reasons: [],
      dropped_sku_paths: [],
      applied_fixes: [],
      fix_warnings: [],
      goods_state: {},
      payload: { baseInfo: { title: 't' }, descInfo: { image: '[]' } },
      validation: { ok: true, errors: [], warnings: [] },
    })
    const execSpy = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: 'rec-1',
      results: [],
      published_stores: sampleSummary.published_stores,
    })

    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store2} />))
    await waitFor(() => {
      expect(screen.getByText('儿童纯棉内裤四条装')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByText('儿童纯棉内裤四条装'))
    await waitFor(() => {
      expect(screen.getByText('预计后天送达')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))

    const select = screen.getByLabelText('发布通道') as HTMLSelectElement
    expect(select.value).toBe('local')
    const labels = Array.from(select.options).map(o => o.textContent)
    expect(labels.some(l => l?.includes('本地千牛'))).toBe(true)
    expect(labels.some(l => l?.includes('店淘通道2'))).toBe(true)
    expect(labels.some(l => l?.includes('厂商云中转'))).toBe(true)

    // The relay inputs are hidden until the cloud channel is picked.
    expect(screen.queryByText(/VIBE_RELAY_SESSION/)).not.toBeInTheDocument()
    fireEvent.change(select, { target: { value: 'cloud' } })
    expect(screen.getByText(/VIBE_RELAY_SESSION/)).toBeInTheDocument()
    expect(screen.getByText(/请求体字段名尚未逆向确认/)).toBeInTheDocument()

    fireEvent.change(screen.getByPlaceholderText('https://relay.example.com'), {
      target: { value: 'https://relay.example.com' },
    })
    fireEvent.change(
      screen.getByPlaceholderText('留空则读服务端环境变量'),
      { target: { value: 'sess-1' } },
    )

    fireEvent.click(screen.getByRole('button', { name: /提交发布到选中的 1 家店铺/ }))
    await waitFor(() => {
      expect(execSpy).toHaveBeenCalledTimes(1)
    })
    const body = execSpy.mock.calls[0][0]
    expect(body.channel).toBe('cloud')
    expect(body.relay_base).toBe('https://relay.example.com')
    expect(body.relay_session).toBe('sess-1')
    expect('relay_token' in body).toBe(false)
  })

  it('sends channel=local when the selector is left alone', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    const listingOptionsSpy = vi
      .spyOn(publishApi, 'listingOptions')
      .mockResolvedValue(localListingOptions)
    const execSpy = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: 'rec-1',
      results: [],
      published_stores: sampleSummary.published_stores,
    })

    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store2} />))
    await waitFor(() => {
      expect(screen.getByText('儿童纯棉内裤四条装')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByText('儿童纯棉内裤四条装'))
    await waitFor(() => {
      expect(screen.getByText('预计后天送达')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    fireEvent.change(screen.getByDisplayValue('淘宝 (item.upload.taobao.com)'), {
      target: { value: 'tmall' },
    })
    await chooseFreightTemplate()
    expect(listingOptionsSpy).toHaveBeenCalledOnce()
    fireEvent.change(screen.getByRole('combobox', { name: '上架状态' }), {
      target: { value: 'onsale' },
    })
    fireEvent.click(screen.getByRole('button', { name: /提交发布到选中的 1 家店铺/ }))
    await waitFor(() => {
      expect(execSpy).toHaveBeenCalledTimes(1)
    })
    expect(execSpy.mock.calls[0][0].channel).toBe('local')
    expect(execSpy.mock.calls[0][0].listing_by_store).toEqual({
      'store-2': { freight_template: '示例运费模板', shelf_status: 'onsale' },
    })
  })

  it('loads platform-specific options before publishing to a mixed batch', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1, limit: 50, offset: 0, items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    const listingOptions = vi.spyOn(publishApi, 'listingOptions').mockResolvedValue(localListingOptions)
    const execute = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: 'rec-1', results: [], published_stores: sampleSummary.published_stores,
    })
    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store1} />))
    fireEvent.click(await screen.findByText('儿童纯棉内裤四条装'))
    fireEvent.click(await screen.findByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('checkbox', { name: /天猫二店/ }))
    fireEvent.click(screen.getByRole('button', { name: '读取已选店铺的发布选项' }))
    const freight = await screen.findAllByLabelText('运费模板')
    expect(freight).toHaveLength(2)
    for (const select of freight) fireEvent.change(select, { target: { value: '示例运费模板' } })
    expect(listingOptions).toHaveBeenCalledTimes(2)
    expect(listingOptions.mock.calls.map(([body]) => [body.store_id, body.target_platform])).toEqual([
      ['store-1', 'taobao'], ['store-2', 'tmall'],
    ])
    const submit = screen.getByRole('button', { name: /提交发布到选中的 2 家店铺/ })
    fireEvent.click(submit)
    await screen.findByText('本次发布执行结果')
    expect(execute).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      channel: 'local', target_platform: 'taobao', store_ids: ['store-1', 'store-2'],
      listing_by_store: {
        'store-1': { freight_template: '示例运费模板', shelf_status: 'instock' },
        'store-2': { freight_template: '示例运费模板', shelf_status: 'instock' },
      },
    }))
  })

  it('does not silently list the item when the store has no warehouse option', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1, limit: 50, offset: 0, items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    vi.spyOn(publishApi, 'listingOptions').mockResolvedValue({
      ...localListingOptions,
      listing: {
        ...localListingOptions.listing,
        shelf_status: { current: 'onsale', options: [{ value: 'onsale', label: '立即上架' }] },
      },
    })
    const execute = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: 'rec-1', results: [], published_stores: sampleSummary.published_stores,
    })
    render(wrap(<CollectItemPane stores={[store1]} selectedStore={store1} />))
    fireEvent.click(await screen.findByText('儿童纯棉内裤四条装'))
    fireEvent.click(await screen.findByRole('button', { name: '发布到店铺' }))
    await chooseFreightTemplate()
    expect(screen.getByRole('combobox', { name: '上架状态' })).toHaveValue('')
    fireEvent.click(screen.getByRole('button', { name: /提交发布到选中的 1 家店铺/ }))
    expect(screen.getByText(/发布页没有默认入仓选项/)).toBeInTheDocument()
    expect(execute).not.toHaveBeenCalled()
  })

  it('blocks publish with the Chinese hint when listing options were never read', async () => {
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(sampleDetail)
    const listingOptionsSpy = vi.spyOn(publishApi, 'listingOptions').mockResolvedValue(localListingOptions)
    const execSpy = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: 'rec-1',
      results: [],
      published_stores: sampleSummary.published_stores,
    })

    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store2} />))
    await waitFor(() => {
      expect(screen.getByText('儿童纯棉内裤四条装')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByText('儿童纯棉内裤四条装'))
    await waitFor(() => {
      expect(screen.getByText('预计后天送达')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    fireEvent.change(screen.getByDisplayValue('淘宝 (item.upload.taobao.com)'), {
      target: { value: 'tmall' },
    })

    const submit = screen.getByRole('button', { name: /提交发布到选中的 1 家店铺/ })
    const hint = '请先读取目标店铺发布选项，再选择运费模板并核对 SKU。'
    expect(submit).toBeEnabled()
    expect(screen.queryByText(hint)).not.toBeInTheDocument()
    fireEvent.click(submit)

    expect(screen.getByText(hint)).toBeInTheDocument()
    expect(listingOptionsSpy).not.toHaveBeenCalled()
    expect(execSpy).not.toHaveBeenCalled()
  })

  it('displays extended collected fields, service guarantees, specs_list, and diagnoseInfoV2', async () => {
    const extendedDetail: CollectedItemDetail = {
      ...sampleDetail,
      detail: {
        ...sampleDetail.detail,
        goods_name: '别名商品 widget-006',
        sell_total: '4500',
        sold_total_count: '4800',
        more_quantity: 'true',
        up_shelf_date_m: '2026-10-15',
        price_title: '活动价',
        price_tail: '起',
        price_color: '#FF5000',
        sug_prom: '满减券',
        sort_order: '3',
        basic_service: {
          id: 'bs1',
          name: '基础保障',
          services: [{ serviceId: '7d', name: '7天无理由' }],
        },
        service_protection: {
          items: [{ serviceId: 'freight', name: '运费险' }],
        },
        guarantee_item_float: {
          services: [{ serviceCode: 'S1', name: '极速退款' }],
        },
        delivery_service: [{ name: '48小时发货' }],
        origin_service: [{ name: '正品保障' }],
        old_float_service: [{ name: '假一赔四' }],
        specs_list: [{ pid: '1', name: '颜色', values: [{ vid: '2', name: '白色' }] }],
        diagnose_info_v2: { qualityScore: 92.5, qualityGrade: 2 },
      },
    }
    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 1,
      limit: 50,
      offset: 0,
      items: [sampleSummary],
    })
    vi.spyOn(collectApi, 'getRecord').mockResolvedValue(extendedDetail)

    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store2} />))
    await waitFor(() => {
      expect(screen.getByText('儿童纯棉内裤四条装')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByText('儿童纯棉内裤四条装'))

    await waitFor(() => {
      expect(screen.getByText('别名商品 widget-006')).toBeInTheDocument()
    })
    expect(screen.getByText('4500')).toBeInTheDocument()
    expect(screen.getByText('7天无理由')).toBeInTheDocument()
    expect(screen.getByText('运费险')).toBeInTheDocument()
    expect(screen.getByText('极速退款')).toBeInTheDocument()
    expect(screen.getByText(/质量分: 92.5/)).toBeInTheDocument()
  })
})
