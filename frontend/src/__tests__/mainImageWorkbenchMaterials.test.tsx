import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'
import { QianniuMaterialEntries } from '../components/mainImageWorkbench/QianniuMaterialEntries'
import zh from '../i18n/locales/zh/translation.json'

const root = '/api/stores/store-example/main-3-4'
const image = 'https://img.alicdn.com/example/widget.jpg'
const image2 = 'https://img.alicdn.com/example/white.jpg'
const image3 = 'https://img.alicdn.com/example/m34.jpg'
const item = {
  item_id: '100000000001',
  title: 'Example widget',
  status: '出售中',
  cover_url: image,
  materials: [{ url: image, kind: '主图', status: null }],
  summaries: [
    {
      group: '素材表单',
      name: 'sellPoint1',
      label: '卖点1',
      status: '审核通过',
      text: 'Breathable cotton',
      count: null,
      image_url: null,
    },
    {
      group: '白底图',
      name: 'itemWhiteImg',
      label: '白底图',
      status: '审核通过',
      text: null,
      count: null,
      image_url: image2,
    },
  ],
  tags: [],
}

async function openEntries(storeId = 'store-example') {
  const i18n = createInstance()
  await i18n.use(initReactI18next).init({
    lng: 'zh',
    resources: { zh: { translation: zh } },
    interpolation: { escapeValue: false },
  })
  return render(
    <I18nextProvider i18n={i18n}>
      <QianniuMaterialEntries key={storeId} storeId={storeId} />
    </I18nextProvider>,
  )
}

function page(items: unknown[], currentPage = 1, total = 1, pageSize = 10) {
  return { items, current_page: currentPage, page_size: pageSize, total, fetched_at: '2026-01-01T00:00:00Z' }
}

afterEach(() => vi.restoreAllMocks())

describe('Qianniu read-only material entries', () => {
  it('opens materials on demand, renders structured summaries, paginates, and shows ordered slots', async () => {
    const get = vi.spyOn(api, 'get')
      .mockResolvedValueOnce(page([item], 1, 15, 10))
      .mockResolvedValueOnce(page([item], 2, 15, 10))
      .mockResolvedValueOnce({
        item_id: item.item_id,
        square: [null, image, null, null, null],
        portrait: [image3, null, null, null, null],
      })
    const post = vi.spyOn(api, 'post')
    await openEntries()
    expect(get).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '素材中心' }))
    await screen.findByText(item.title)
    expect(screen.getByText('出售中')).toBeInTheDocument()
    expect(screen.getByText(/Breathable cotton/)).toBeInTheDocument()
    expect(screen.getByText('白底图')).toBeInTheDocument()
    expect(get).toHaveBeenNthCalledWith(1, `${root}/material-entries/center?page=1`, expect.anything())
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    await screen.findByText('第 2 页 · 共 15 条')
    expect(get).toHaveBeenNthCalledWith(2, `${root}/material-entries/center?page=2`, expect.anything())
    expect(screen.getByRole('button', { name: '下一页' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '查看主图槽位' }))
    const slots = await screen.findByRole('region', { name: '主图槽位' })
    const square = within(slots).getByRole('group', { name: '1:1 主图' })
    const portrait = within(slots).getByRole('group', { name: '3:4 主图' })
    expect(within(square).getAllByRole('listitem')).toHaveLength(5)
    expect(within(portrait).getAllByRole('listitem')).toHaveLength(5)
    expect(within(square).getByRole('img', { name: '第 2 槽' })).toHaveAttribute('src', image)
    expect(within(portrait).getByRole('img', { name: '第 1 槽' })).toHaveAttribute('src', image3)
    expect(get).toHaveBeenNthCalledWith(3, `${root}/materials/${item.item_id}/slots`, expect.anything())
    expect(post).not.toHaveBeenCalled()
  })

  it('shows feed tags and test experiments/empty-datalist rows; challenge handling is manual', async () => {
    const feedItem = {
      ...item,
      status: '上架',
      price: '10.8',
      summaries: [],
      tags: ['New Arrival'],
    }
    const get = vi.spyOn(api, 'get')
      .mockResolvedValueOnce(page([], 1, 0))
      .mockResolvedValueOnce(page([feedItem]))
      .mockResolvedValueOnce({ ...page([]), fetched_at: null })
      .mockResolvedValueOnce(page([
        {
          task_id: '90000001',
          item_id: item.item_id,
          title: 'Example image test',
          item_status: '出售中',
          status: '-1',
          origin_1_1_url: image,
          origin_3_4_url: image3,
          materials: [],
          experiments: [
            {
              task_id: '90000001',
              source: 'common_search',
              status: '-1',
              images_1_1: [image],
              images_3_4: [image3],
            },
          ],
        },
        {
          task_id: null,
          item_id: '100000000002',
          title: 'Untested widget',
          item_status: '出售中',
          status: null,
          materials: [],
          experiments: [],
        },
      ], 1, 2))
    const post = vi.spyOn(api, 'post')
      .mockRejectedValueOnce(Object.assign(new Error('Request failed (409)'), {
        detail: { code: 'human_required' },
      }))
      .mockResolvedValueOnce({})
    await openEntries()
    fireEvent.click(screen.getByRole('button', { name: '素材中心' }))
    await screen.findByText('暂无记录')
    fireEvent.click(screen.getByRole('button', { name: '搜推素材' }))
    await screen.findByText(feedItem.title)
    expect(screen.getByText('上架')).toBeInTheDocument()
    expect(screen.getByText('¥10.8')).toBeInTheDocument()
    expect(screen.getByText('New Arrival')).toBeInTheDocument()
    expect(get).toHaveBeenNthCalledWith(2, `${root}/material-entries/feeds?page=1`, expect.anything())
    fireEvent.click(screen.getByRole('button', { name: '素材测试' }))
    await screen.findByText('本页尚未入库，请点击刷新。')
    expect(post).not.toHaveBeenCalled()
    const refresh = screen.getByRole('button', { name: '刷新' })
    fireEvent.click(refresh)
    expect(await screen.findByRole('alert')).toHaveTextContent('请在已绑定的浏览器手动完成')
    expect(get).toHaveBeenCalledTimes(3)
    expect(screen.queryByText(feedItem.title)).not.toBeInTheDocument()
    fireEvent.click(refresh)
    await screen.findByText('Example image test')
    expect(screen.getByText('common_search')).toBeInTheDocument()
    expect(screen.getByRole('group', { name: '1:1 对照图' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: '3:4 对照图' })).toBeInTheDocument()
    expect(screen.getByText('Untested widget')).toBeInTheDocument()
    expect(screen.getByText('未开测图')).toBeInTheDocument()
    expect(get).toHaveBeenLastCalledWith(`${root}/material-entries/tests?page=1`, expect.anything())
    expect(post).toHaveBeenCalledTimes(2)
    expect(post).toHaveBeenLastCalledWith(`${root}/material-entries/tests/refresh?page=1`, {})
  })

  it('discards a prior entry response when the user switches entries', async () => {
    let resolveMaterials!: (value: ReturnType<typeof page>) => void
    const get = vi.spyOn(api, 'get')
      .mockImplementationOnce(() => new Promise(resolve => { resolveMaterials = resolve }))
      .mockResolvedValueOnce(page([], 1, 0))
    await openEntries()
    fireEvent.click(screen.getByRole('button', { name: '素材中心' }))
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole('button', { name: '素材测试' }))
    await screen.findByText('暂无记录')
    const previousSignal = get.mock.calls[0][1]?.signal
    expect(previousSignal?.aborted).toBe(true)
    await act(async () => resolveMaterials(page([item])))
    expect(screen.queryByText(item.title)).not.toBeInTheDocument()
  })
})
