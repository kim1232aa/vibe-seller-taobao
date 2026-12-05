import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { CollectItemPane } from '../components/collect/CollectItemPane'
import { CollectedItemDetailPanel } from '../components/collect/CollectedItemDetailPanel'
import { collectApi, publishApi, type PublishListingOptions } from '../api'
import { makeStore } from '../test/factories'
import type { CollectedItemDetail, CollectedItemSummary, PublishPreviewResponse } from '../types'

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

function makeItem(id: string, title: string, categoryId: string, collectedAt: string): CollectedItemDetail {
  return {
    id,
    platform: 'taobao',
    item_id: id === 'rec-a' ? '100000000001' : '100000000002',
    source_url: `https://example.com/item?id=${id}`,
    canonical_url: `https://example.com/item?id=${id}`,
    collect_store_id: 'store-1',
    collect_store_name: '示例淘宝一店',
    title,
    price: '39.9',
    origin_price: '59.9',
    category_id: categoryId,
    shop_name: 'acme',
    seller_nick: 'demo_seller',
    images: ['https://example.com/a.jpg'],
    images_3_4: [],
    sku_count: 1,
    raw_source: 'ice_ssr',
    collect_count: 1,
    collected_at: collectedAt,
    updated_at: collectedAt,
    published_stores: [],
    detail: {
      item_id: id === 'rec-a' ? '100000000001' : '100000000002',
      platform: 'taobao',
      title,
      price: '39.9',
      category_id: categoryId,
      images: ['https://example.com/a.jpg'],
      skus: [{ skuId: 'sku-1', propPath: '1:1', price: '39.9', quantity: 10 }],
      props: [{ name: '材质', values: ['纯棉'] }],
    },
    publish_records: [],
  }
}

function makePreviewResponse(params: {
  recordId: string
  storeId: string
  selectedCatId?: string | null
  replacementCatId?: string
  replacementCatName?: string
  originalCatId?: string
  hasFallback?: boolean
}): PublishPreviewResponse {
  return {
    collected_item_id: params.recordId,
    store_id: params.storeId,
    store_name: '',
    target_platform: 'taobao',
    endpoint_mode: 'v2',
    passed_filters: true,
    filter_reasons: [],
    dropped_sku_paths: [],
    applied_fixes: [],
    fix_warnings: [],
    payload: { baseInfo: { cateId: params.selectedCatId || params.originalCatId || '50012345' } },
    validation: { ok: true, errors: [], warnings: [] },
    goods_state: params.hasFallback
      ? {
          categoryFallback: {
            applied: Boolean(params.selectedCatId),
            suggested: !params.selectedCatId,
            authorized: false,
            rule: params.selectedCatId ? 'confirmed' : 'suggest',
            replacement_cat_id: params.replacementCatId ?? '1001',
            replacement_cat_name: params.replacementCatName ?? '棉织品',
            original_cat_id: params.originalCatId ?? '50012345',
            matched_keywords: ['纯棉'],
            unverified: [],
          },
        }
      : {},
  }
}

const localOptions: PublishListingOptions = {
  category_id: '1001',
  category_options: [],
  listing: {
    freight_template: {
      required: true,
      current: null,
      options: [{ value: '示例运费模板', label: '示例运费模板' }],
    },
    shelf_status: {
      current: 'instock',
      options: [{ value: 'instock', label: '放入仓库' }],
    },
  },
  sku: { groups: [], prop_options: [], values_by_pid: {} },
}

describe('Collect category fallback review isolation, async guards, and channels', () => {
  const store1 = makeStore({ id: 'store-1', name: '示例淘宝一店', platforms: ['taobao'] })
  const store2 = makeStore({ id: 'store-2', name: '示例淘宝二店', platforms: ['taobao'] })

  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('isolates category fallback state across items and invalidates preview when item is re-collected', async () => {
    const itemA = makeItem('rec-a', '示例纯棉半身裙', '50012345', '2026-12-01T01:00:00Z')
    const itemARefreshed = makeItem('rec-a', '示例纯棉半身裙', '50012345', '2026-12-01T02:00:00Z')
    const itemB = makeItem('rec-b', '示例不锈钢螺丝', '50099999', '2026-12-01T01:00:00Z')

    const summaryA: CollectedItemSummary = { ...itemA }
    const summaryB: CollectedItemSummary = { ...itemB }

    vi.spyOn(collectApi, 'listRecords').mockResolvedValue({
      total: 2,
      limit: 50,
      offset: 0,
      items: [summaryA, summaryB],
    })
    vi.spyOn(collectApi, 'getRecord').mockImplementation(async id =>
      id === 'rec-a' ? itemA : itemB,
    )
    const preview = vi.spyOn(publishApi, 'preview').mockImplementation(async body => {
      const fb = body.fix_config?.categoryFallback as { selected_cat_id?: string | null } | undefined
      return makePreviewResponse({
        recordId: body.collected_item_id,
        storeId: body.store_id,
        selectedCatId: fb?.selected_cat_id,
        hasFallback: Boolean(fb),
      })
    })

    render(wrap(<CollectItemPane stores={[store1, store2]} selectedStore={store1} />))

    fireEvent.click(await screen.findByText('示例纯棉半身裙'))
    fireEvent.click(await screen.findByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('checkbox', { name: /启用类目核对/ }))
    fireEvent.change(screen.getByRole('textbox', { name: /授权白名单/ }), {
      target: { value: '1001,棉织品,1,,纯棉' },
    })

    const submit = () => screen.getByRole('button', { name: /提交发布到选中的/ })
    const check = () => fireEvent.click(screen.getByRole('button', { name: /预检 &/ }))
    expect(submit()).toBeDisabled()

    check()
    fireEvent.click(await screen.findByRole('button', { name: /采纳此类目/ }))
    expect(submit()).toBeDisabled()
    check()
    await waitFor(() => expect(submit()).toBeEnabled())

    // Switch to item B: category fallback must be unchecked and completely isolated
    fireEvent.click(screen.getByText('示例不锈钢螺丝'))
    await waitFor(() => expect(screen.getByDisplayValue('50099999')).toBeInTheDocument())
    expect(screen.getByRole('checkbox', { name: /启用类目核对/ })).not.toBeChecked()
    expect(submit()).toBeEnabled()
    check()
    await waitFor(() =>
      expect(preview.mock.lastCall?.[0]).toMatchObject({
        collected_item_id: 'rec-b',
        store_id: 'store-1',
      }),
    )
    expect(preview.mock.lastCall?.[0].fix_config).not.toHaveProperty('categoryFallback')

    // Switch back to item A: keeps its isolated config, and stays valid for same collected_at
    fireEvent.click(screen.getByText('示例纯棉半身裙'))
    await waitFor(() => expect(screen.getByDisplayValue('50012345')).toBeInTheDocument())
    expect(screen.getByRole('checkbox', { name: /启用类目核对/ })).toBeChecked()
    expect(submit()).toBeEnabled()

    // Now test re-collecting item A (collected_at changes) -> invalidates prior preview
    const { rerender } = render(
      wrap(
        <CollectedItemDetailPanel
          record={itemA}
          stores={[store1, store2]}
          selectedStore={store1}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    const panels = screen.getAllByRole('button', { name: '发布到店铺' })
    fireEvent.click(panels[panels.length - 1])
    const toggles = screen.getAllByRole('checkbox', { name: /启用类目核对/ })
    fireEvent.click(toggles[toggles.length - 1])
    const whitelists = screen.getAllByRole('textbox', { name: /授权白名单/ })
    fireEvent.change(whitelists[whitelists.length - 1], {
      target: { value: '1001,棉织品,1,,纯棉' },
    })
    const checks = screen.getAllByRole('button', { name: /预检 &/ })
    fireEvent.click(checks[checks.length - 1])
    await waitFor(() => {
      const submits = screen.getAllByRole('button', { name: /提交发布到选中的/ })
      expect(submits[submits.length - 1]).toBeEnabled()
    })

    rerender(
      wrap(
        <CollectedItemDetailPanel
          record={itemARefreshed}
          stores={[store1, store2]}
          selectedStore={store1}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )
    const submitsAfterRefresh = screen.getAllByRole('button', { name: /提交发布到选中的/ })
    expect(submitsAfterRefresh[submitsAfterRefresh.length - 1]).toBeDisabled()
  })

  it('ignores stale out-of-order async preview responses across store switches and edits', async () => {
    const itemA = makeItem('rec-a', '示例纯棉半身裙', '50012345', '2026-12-01T01:00:00Z')
    const p1 = createDeferred<PublishPreviewResponse>()
    const p2 = createDeferred<PublishPreviewResponse>()
    const p3 = createDeferred<PublishPreviewResponse>()

    vi.spyOn(publishApi, 'preview')
      .mockReturnValueOnce(p1.promise)
      .mockReturnValueOnce(p2.promise)
      .mockReturnValueOnce(p3.promise)

    render(
      wrap(
        <CollectedItemDetailPanel
          record={itemA}
          stores={[store1, store2]}
          selectedStore={store1}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('checkbox', { name: /启用类目核对/ }))
    fireEvent.change(screen.getByRole('textbox', { name: /授权白名单/ }), {
      target: { value: '1001,旧候选棉品,1,,纯棉' },
    })

    const check = () => fireEvent.click(screen.getByRole('button', { name: /预检 &/ }))
    const submit = () => screen.getByRole('button', { name: /提交发布到选中的/ })

    // 1. Trigger slow preview on store1
    check()

    // Edit whitelist before p1 returns, then trigger faster p2
    fireEvent.change(screen.getByRole('textbox', { name: /授权白名单/ }), {
      target: { value: '1002,新候选棉织裙,1,,纯棉' },
    })
    check()

    p2.resolve(
      makePreviewResponse({
        recordId: 'rec-a',
        storeId: 'store-1',
        replacementCatId: '1002',
        replacementCatName: '新候选棉织裙',
        hasFallback: true,
      }),
    )
    await waitFor(() => expect(screen.getByText(/核对结论：.*新候选棉织裙/)).toBeInTheDocument())
    expect(submit()).toBeEnabled()

    // Late p1 arrives with stale '旧候选棉品' -> MUST be ignored
    p1.resolve(
      makePreviewResponse({
        recordId: 'rec-a',
        storeId: 'store-1',
        replacementCatId: '1001',
        replacementCatName: '旧候选棉品',
        hasFallback: true,
      }),
    )
    await waitFor(() => expect(screen.getByText(/核对结论：.*新候选棉织裙/)).toBeInTheDocument())
    expect(screen.queryByText(/核对结论：.*旧候选棉品/)).not.toBeInTheDocument()

    // 2. Trigger p3 on store1, switch to store2 before p3 settles -> p3 MUST be ignored for store2
    fireEvent.change(screen.getByRole('textbox', { name: /授权白名单/ }), {
      target: { value: '1003,又改了白名单,1,,纯棉' },
    })
    check()
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝二店/ }))
    fireEvent.click(screen.getByRole('checkbox', { name: /示例淘宝一店/ }))

    p3.resolve(
      makePreviewResponse({
        recordId: 'rec-a',
        storeId: 'store-1',
        replacementCatId: '1003',
        replacementCatName: '又改了白名单',
        hasFallback: true,
      }),
    )
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: /启用类目核对/ })).not.toBeChecked(),
    )
    expect(screen.queryByText(/核对结论：.*又改了白名单/)).not.toBeInTheDocument()
  })

  it('sends confirmed categoryFallback in listingOptions and execute without altering channels', async () => {
    const itemA = makeItem('rec-a', '示例纯棉半身裙', '50012345', '2026-12-01T01:00:00Z')
    vi.spyOn(publishApi, 'preview').mockImplementation(async body => {
      const fb = body.fix_config?.categoryFallback as { selected_cat_id?: string | null } | undefined
      return makePreviewResponse({
        recordId: body.collected_item_id,
        storeId: body.store_id,
        selectedCatId: fb?.selected_cat_id,
        hasFallback: Boolean(fb),
      })
    })
    const listingSpy = vi.spyOn(publishApi, 'listingOptions').mockResolvedValue(localOptions)
    const execSpy = vi.spyOn(publishApi, 'execute').mockResolvedValue({
      collected_item_id: 'rec-a',
      results: [],
      published_stores: [],
    })

    render(
      wrap(
        <CollectedItemDetailPanel
          record={itemA}
          stores={[store1, store2]}
          selectedStore={store1}
          onRefreshCollect={vi.fn()}
          onRecordUpdated={vi.fn()}
        />,
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '发布到店铺' }))
    fireEvent.click(screen.getByRole('checkbox', { name: /启用类目核对/ }))
    fireEvent.change(screen.getByRole('textbox', { name: /授权白名单/ }), {
      target: { value: '1001,棉织品,1,,纯棉' },
    })

    const check = () => fireEvent.click(screen.getByRole('button', { name: /预检 &/ }))
    const submit = () => screen.getByRole('button', { name: /提交发布到选中的/ })

    check()
    fireEvent.click(await screen.findByRole('button', { name: /采纳此类目/ }))
    expect(submit()).toBeDisabled()
    check()
    await waitFor(() => expect(submit()).toBeEnabled())

    // Editing overrides.cateId invalidates the preview again
    fireEvent.change(screen.getByDisplayValue('50012345'), { target: { value: '50012346' } })
    expect(submit()).toBeDisabled()
    check()
    await waitFor(() => expect(submit()).toBeEnabled())

    // Local channel reading options passes the store's confirmed categoryFallback
    fireEvent.click(screen.getByRole('button', { name: '读取已选店铺的发布选项' }))
    fireEvent.change(await screen.findByLabelText('运费模板'), {
      target: { value: '示例运费模板' },
    })
    expect(listingSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        store_id: 'store-1',
        fix_config: expect.objectContaining({
          categoryFallback: expect.objectContaining({
            enabled: true,
            selected_cat_id: '1001',
          }),
        }),
      }),
    )

    fireEvent.click(submit())
    await waitFor(() => expect(execSpy).toHaveBeenCalledTimes(1))
    expect(execSpy.mock.calls[0][0]).toMatchObject({
      channel: 'local',
      store_ids: ['store-1'],
      fix_config: expect.objectContaining({
        categoryFallback: expect.objectContaining({
          enabled: true,
          selected_cat_id: '1001',
        }),
      }),
    })

    // Switching to cloud channel preserves existing channel & categoryFallback requirement
    fireEvent.change(screen.getByLabelText('发布通道'), { target: { value: 'cloud' } })
    fireEvent.click(submit())
    await waitFor(() => expect(execSpy).toHaveBeenCalledTimes(2))
    expect(execSpy.mock.calls[1][0]).toMatchObject({
      channel: 'cloud',
      store_ids: ['store-1'],
      fix_config: expect.objectContaining({
        categoryFallback: expect.objectContaining({
          enabled: true,
          selected_cat_id: '1001',
        }),
      }),
    })
  })
})
