import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { materialCenterApi, type MaterialPreset } from '../materialCenterApi'
import { MaterialCenterWorkbench } from '../views/MaterialCenterWorkbench'
import zh from '../i18n/locales/zh/translation.json'
import { makeStore } from '../test/factories'

const FACTORY_PRESETS: MaterialPreset[] = [
  {
    slot_id: 'main_01',
    kind: 'main',
    index: 1,
    title: '主图01_营销爆款首图',
    desc: '极简纯净高光台面',
    template:
      '商业爆款首图，{prod_name}生活垫居中展示，生活垫表面高光通透，适合{style}风格的极致清爽商业摄影大片构图参考。Commercial e-commerce hero packshot, ultra-clean studio backdrop.',
    is_custom: false,
  },
  {
    slot_id: 'main_02',
    kind: 'main',
    index: 2,
    title: '主图02_核心机能特写',
    desc: '微距表面纹理',
    template: '微距特写{prod_name}材质细节，{selling_str}',
    is_custom: true,
  },
  {
    slot_id: 'detail_01',
    kind: 'detail',
    index: 1,
    title: '详情01_首屏海报',
    desc: '顶部留白排版',
    template: '详情首屏海报，{prod_name}生活垫融入{primary_scene}',
    is_custom: false,
  },
  {
    slot_id: 'sku_01',
    kind: 'sku',
    index: 1,
    title: 'SKU_01_花色规格图',
    desc: '1:1白底平铺',
    template: '纯白背景SKU规格图，展示{prod_name}',
    is_custom: false,
  },
]

async function setupI18n() {
  const i18n = createInstance()
  await i18n.use(initReactI18next).init({
    lng: 'zh',
    resources: { zh: { translation: zh } },
    interpolation: { escapeValue: false },
  })
  return i18n
}

async function openBatchModal(initialPresets: MaterialPreset[] = FACTORY_PRESETS) {
  const i18n = await setupI18n()
  let presets = initialPresets.map(p => ({ ...p }))

  vi.spyOn(materialCenterApi, 'getAiModels').mockResolvedValue({
    generation_models: ['nano/gemini-nano-banana-2.1'],
    review_models: ['auto/qwen4-max'],
    default_generation_model: 'nano/gemini-nano-banana-2.1',
    default_review_model: 'auto/qwen4-max',
    provider_names: {},
    model_labels: {},
  })
  vi.spyOn(materialCenterApi, 'getItems').mockResolvedValue({
    items: [],
    total: 0,
    counts: {
      total: 0,
      missing_white_bg: 0,
      missing_transparent: 0,
      missing_scene: 0,
      missing_copy: 0,
      pending_human_review: 0,
      ready: 0,
      done: 0,
    },
    last_synced_at: null,
  })
  const getPresetsSpy = vi.spyOn(materialCenterApi, 'getPresets').mockImplementation(async () => ({
    presets: presets.map(p => ({ ...p })),
    style_presets: { 自然光: '窗边拍摄' },
  }))
  const savePresetSpy = vi.spyOn(materialCenterApi, 'savePreset').mockImplementation(async (_storeId, edit) => {
    const existing = presets.find(p => p.slot_id === edit.slot_id)
    if (!existing) throw new Error(`unknown slot ${edit.slot_id}`)
    const saved: MaterialPreset = { ...existing, template: edit.template, kind: edit.kind, is_custom: true }
    presets = presets.map(p => (p.slot_id === edit.slot_id ? saved : p))
    return { preset: saved }
  })
  const savePresetsSpy = vi.spyOn(materialCenterApi, 'savePresets').mockImplementation(async (_storeId, edits) => {
    const map = new Map(edits.map(e => [e.slot_id, e]))
    presets = presets.map(p => {
      const edit = map.get(p.slot_id)
      return edit ? { ...p, template: edit.template, kind: edit.kind, is_custom: true } : p
    })
    return { presets: presets.map(p => ({ ...p })) }
  })
  const resetPresetsSpy = vi.spyOn(materialCenterApi, 'resetPresets').mockImplementation(async (_storeId, slotId) => {
    presets = presets.map((p, idx) =>
      slotId === 'all' || p.slot_id === slotId ? { ...FACTORY_PRESETS[idx] } : p,
    )
    return { presets: presets.map(p => ({ ...p })) }
  })

  const store = makeStore({ id: 'store-tb', name: 'Tb', platforms: ['taobao'] })
  render(
    <I18nextProvider i18n={i18n}>
      <MaterialCenterWorkbench store={store} />
    </I18nextProvider>,
  )

  fireEvent.click(screen.getByText(/场景图高级选项/))
  await screen.findByRole('option', { name: '主图01_营销爆款首图' })
  fireEvent.click(screen.getByText('编辑预设模板'))
  fireEvent.click(screen.getByTestId('mc-preset-batch-open-btn'))

  const dialog = await screen.findByTestId('mp-batch-dialog')
  return { dialog, getPresetsSpy, savePresetSpy, savePresetsSpy, resetPresetsSpy }
}

afterEach(() => vi.restoreAllMocks())

describe('MaterialPresetBatchModal', () => {
  it('renders full preset overview with slot_id, kind, title, custom badge, and prompt summary', async () => {
    const { dialog } = await openBatchModal()
    const d = within(dialog)

    for (const preset of FACTORY_PRESETS) {
      const row = d.getByTestId(`mp-row-${preset.slot_id}`)
      expect(within(row).getByTestId(`mp-slot-id-${preset.slot_id}`)).toHaveTextContent(preset.slot_id)
      expect(within(row).getByText(preset.title)).toBeInTheDocument()
    }

    const rowMain1 = d.getByTestId('mp-row-main_01')
    expect(within(rowMain1).getByText('主图 #1')).toBeInTheDocument()
    const longSummary = within(rowMain1).getByTestId('mp-summary-main_01').textContent ?? ''
    expect(longSummary).toMatch(/^提示词摘要：.+…$/)
    expect(longSummary.length).toBeLessThan(110)

    const rowSku = d.getByTestId('mp-row-sku_01')
    expect(within(rowSku).getByText('SKU #1')).toBeInTheDocument()
    expect(within(rowSku).getByTestId('mp-summary-sku_01')).toHaveTextContent('提示词摘要：纯白背景SKU规格图，展示{prod_name}')

    const rowMain2 = d.getByTestId('mp-row-main_02')
    expect(within(rowMain2).getByText('已存默认')).toBeInTheDocument()
    expect(within(d.getByTestId('mp-row-detail_01')).getByText('详情 #1')).toBeInTheDocument()
  })

  it('filters presets by kind tabs and keyword across slot_id, title, and template', async () => {
    const { dialog } = await openBatchModal()
    const d = within(dialog)

    fireEvent.click(d.getByRole('button', { name: '主图 (2)' }))
    expect(d.getByTestId('mp-row-main_01')).toBeInTheDocument()
    expect(d.getByTestId('mp-row-main_02')).toBeInTheDocument()
    expect(d.queryByTestId('mp-row-detail_01')).toBeNull()
    expect(d.queryByTestId('mp-row-sku_01')).toBeNull()

    fireEvent.click(d.getByRole('button', { name: '详情 (1)' }))
    expect(d.getByTestId('mp-row-detail_01')).toBeInTheDocument()
    expect(d.queryByTestId('mp-row-main_01')).toBeNull()

    fireEvent.click(d.getByRole('button', { name: '全部 (4)' }))
    fireEvent.change(d.getByTestId('mp-keyword-input'), { target: { value: 'sku_01' } })
    expect(d.getByTestId('mp-row-sku_01')).toBeInTheDocument()
    expect(d.queryByTestId('mp-row-main_01')).toBeNull()

    fireEvent.change(d.getByTestId('mp-keyword-input'), { target: { value: '生活垫' } })
    expect(d.getByTestId('mp-row-main_01')).toBeInTheDocument()
    expect(d.getByTestId('mp-row-detail_01')).toBeInTheDocument()
    expect(d.queryByTestId('mp-row-main_02')).toBeNull()

    fireEvent.change(d.getByTestId('mp-keyword-input'), { target: { value: '不存在的关键词xyz' } })
    expect(d.getByText('没有匹配当前筛选条件的预设卡位。')).toBeInTheDocument()
  })

  it('previews affected count, requires confirmation, and executes a single batch PUT for global find-and-replace', async () => {
    const { dialog, savePresetSpy, savePresetsSpy } = await openBatchModal()
    const d = within(dialog)

    fireEvent.change(d.getByTestId('mp-find-input'), { target: { value: '生活垫' } })
    fireEvent.change(d.getByTestId('mp-replace-input'), { target: { value: '硅藻泥咖啡垫' } })

    expect(d.getByTestId('mp-replace-preview')).toHaveTextContent('预计将影响 2 个卡位（当前筛选共 4 个，匹配 3 处）')
    expect(d.getByTestId('mp-replace-trigger-btn')).toHaveTextContent('查找替换（影响 2 条）')
    expect(within(d.getByTestId('mp-row-main_01')).getByText('命中查找')).toBeInTheDocument()
    expect(within(d.getByTestId('mp-row-detail_01')).getByText('命中查找')).toBeInTheDocument()
    expect(within(d.getByTestId('mp-row-main_02')).queryByText('命中查找')).toBeNull()

    fireEvent.click(d.getByTestId('mp-replace-trigger-btn'))
    expect(savePresetsSpy).not.toHaveBeenCalled()
    expect(savePresetSpy).not.toHaveBeenCalled()

    const confirmBox = d.getByTestId('mp-replace-confirm')
    expect(confirmBox).toHaveTextContent('确认在 2 个卡位中将「生活垫」替换为「硅藻泥咖啡垫」')

    fireEvent.click(d.getByTestId('mp-replace-confirm-btn'))

    await waitFor(() => {
      expect(savePresetsSpy).toHaveBeenCalledTimes(1)
    })
    expect(savePresetSpy).not.toHaveBeenCalled()
    expect(savePresetsSpy).toHaveBeenCalledWith('store-tb', [
      {
        slot_id: 'main_01',
        kind: 'main',
        template:
          '商业爆款首图，{prod_name}硅藻泥咖啡垫居中展示，硅藻泥咖啡垫表面高光通透，适合{style}风格的极致清爽商业摄影大片构图参考。Commercial e-commerce hero packshot, ultra-clean studio backdrop.',
      },
      {
        slot_id: 'detail_01',
        kind: 'detail',
        template: '详情首屏海报，{prod_name}硅藻泥咖啡垫融入{primary_scene}',
      },
    ])
    expect(await d.findByRole('status')).toHaveTextContent('已在 2 个卡位中将「生活垫」替换为「硅藻泥咖啡垫」')
    expect(d.getByTestId('mp-textarea-main_01')).toHaveValue(
      '商业爆款首图，{prod_name}硅藻泥咖啡垫居中展示，硅藻泥咖啡垫表面高光通透，适合{style}风格的极致清爽商业摄影大片构图参考。Commercial e-commerce hero packshot, ultra-clean studio backdrop.',
    )
    expect(d.getByTestId('mp-textarea-detail_01')).toHaveValue('详情首屏海报，{prod_name}硅藻泥咖啡垫融入{primary_scene}')
  })

  it('scopes find-and-replace to the filtered list and blocks empty replacement results locally', async () => {
    const { dialog, savePresetsSpy } = await openBatchModal()
    const d = within(dialog)

    // Filter to main only: detail_01 should NOT be touched
    fireEvent.click(d.getByRole('button', { name: '主图 (2)' }))
    fireEvent.change(d.getByTestId('mp-find-input'), { target: { value: '生活垫' } })
    fireEvent.change(d.getByTestId('mp-replace-input'), { target: { value: '吸水垫' } })
    expect(d.getByTestId('mp-replace-preview')).toHaveTextContent('预计将影响 1 个卡位（当前筛选共 2 个，匹配 2 处）')

    fireEvent.click(d.getByTestId('mp-replace-trigger-btn'))
    fireEvent.click(d.getByTestId('mp-replace-confirm-btn'))
    await waitFor(() => expect(savePresetsSpy).toHaveBeenCalledTimes(1))
    expect(savePresetsSpy.mock.lastCall?.[1]).toEqual([
      expect.objectContaining({ slot_id: 'main_01', kind: 'main' }),
    ])

    // Switch to SKU and try replacing entire template with empty string -> blocked locally
    fireEvent.click(d.getByRole('button', { name: 'SKU (1)' }))
    fireEvent.change(d.getByTestId('mp-find-input'), { target: { value: '纯白背景SKU规格图，展示{prod_name}' } })
    fireEvent.change(d.getByTestId('mp-replace-input'), { target: { value: '' } })
    fireEvent.click(d.getByTestId('mp-replace-trigger-btn'))

    expect(await d.findByRole('alert')).toHaveTextContent('模板将为空')
    expect(savePresetsSpy).toHaveBeenCalledTimes(1)
  })

  it('supports single-row save, batch save for edited drafts, and save-all-filtered as default', async () => {
    const { dialog, savePresetSpy, savePresetsSpy } = await openBatchModal()
    const d = within(dialog)

    fireEvent.change(d.getByTestId('mp-textarea-sku_01'), { target: { value: '  新SKU提示词 {prod_name}  ' } })
    fireEvent.click(d.getByTestId('mp-save-one-sku_01'))
    await waitFor(() => {
      expect(savePresetSpy).toHaveBeenCalledWith('store-tb', {
        slot_id: 'sku_01',
        kind: 'sku',
        template: '新SKU提示词 {prod_name}',
      })
    })
    expect(await d.findByRole('status')).toHaveTextContent('已将「SKU_01_花色规格图」保存为默认模板')

    fireEvent.change(d.getByTestId('mp-textarea-main_01'), { target: { value: '主图1新内容' } })
    fireEvent.change(d.getByTestId('mp-textarea-detail_01'), { target: { value: '详情1新内容' } })
    fireEvent.click(d.getByTestId('mp-save-dirty-btn'))
    await waitFor(() => {
      expect(savePresetsSpy).toHaveBeenCalledWith('store-tb', [
        { slot_id: 'main_01', kind: 'main', template: '主图1新内容' },
        { slot_id: 'detail_01', kind: 'detail', template: '详情1新内容' },
      ])
    })

    fireEvent.click(d.getByRole('button', { name: '主图 (2)' }))
    fireEvent.click(d.getByTestId('mp-save-all-default-btn'))
    await waitFor(() => {
      expect(savePresetsSpy).toHaveBeenLastCalledWith('store-tb', [
        { slot_id: 'main_01', kind: 'main', template: '主图1新内容' },
        { slot_id: 'main_02', kind: 'main', template: '微距特写{prod_name}材质细节，{selling_str}' },
      ])
    })
  })

  it('resets one preset via DELETE and requires secondary confirmation before resetting all', async () => {
    const { dialog, resetPresetsSpy } = await openBatchModal()
    const d = within(dialog)

    // Single reset works directly via DELETE /presets/{slot_id}
    fireEvent.change(d.getByTestId('mp-textarea-main_02'), { target: { value: '临时未保存草稿' } })
    fireEvent.click(d.getByTestId('mp-reset-one-main_02'))
    await waitFor(() => {
      expect(resetPresetsSpy).toHaveBeenCalledWith('store-tb', 'main_02')
    })
    expect(d.getByTestId('mp-textarea-main_02')).toHaveValue(FACTORY_PRESETS[1].template)

    // Reset all requires secondary confirmation
    fireEvent.change(d.getByTestId('mp-textarea-main_01'), { target: { value: '另一条未保存草稿' } })
    fireEvent.click(d.getByTestId('mp-reset-all-btn'))
    const resetConfirm = d.getByTestId('mp-reset-all-confirm')
    expect(resetConfirm).toHaveTextContent('确定将所有店铺共用的全部预设恢复出厂')
    expect(resetPresetsSpy).toHaveBeenCalledTimes(1)

    // Canceling does not call DELETE /presets/all
    fireEvent.click(within(resetConfirm).getByRole('button', { name: '取消' }))
    expect(d.queryByTestId('mp-reset-all-confirm')).toBeNull()
    expect(resetPresetsSpy).toHaveBeenCalledTimes(1)

    // Confirming calls DELETE /presets/all and clears drafts
    fireEvent.click(d.getByTestId('mp-reset-all-btn'))
    fireEvent.click(d.getByTestId('mp-reset-all-confirm-btn'))
    await waitFor(() => {
      expect(resetPresetsSpy).toHaveBeenCalledWith('store-tb', 'all')
    })
    expect(d.getByTestId('mp-textarea-main_01')).toHaveValue(FACTORY_PRESETS[0].template)
    expect(await d.findByRole('status')).toHaveTextContent('已将全部预设恢复为出厂模板')
  })

  it('preserves drafts on batch save failure and reports reload failure without repeating save', async () => {
    const { dialog, getPresetsSpy, savePresetsSpy } = await openBatchModal()
    const d = within(dialog)

    fireEvent.change(d.getByTestId('mp-find-input'), { target: { value: '生活垫' } })
    fireEvent.change(d.getByTestId('mp-replace-input'), { target: { value: '硅藻泥垫' } })
    fireEvent.click(d.getByTestId('mp-replace-trigger-btn'))

    savePresetsSpy.mockRejectedValueOnce(
      Object.assign(new Error('Request failed (500)'), { detail: { message: '磁盘写入失败' } }),
    )
    fireEvent.click(d.getByTestId('mp-replace-confirm-btn'))
    expect(await d.findByRole('alert')).toHaveTextContent('磁盘写入失败')
    expect(d.getByTestId('mp-textarea-main_01')).toHaveValue(FACTORY_PRESETS[0].template)

    // Retry succeeds on savePresets, but subsequent getPresets fails -> warn user not to re-save
    getPresetsSpy.mockRejectedValueOnce(new Error('刷新超时'))
    fireEvent.click(d.getByTestId('mp-replace-confirm-btn'))
    expect(await d.findByRole('alert')).toHaveTextContent(/服务器已接受修改.*无需再次保存/)
    expect(savePresetsSpy).toHaveBeenCalledTimes(2)
  })

  it('syncs saved templates back to MaterialPresetEditor and closes cleanly', async () => {
    const { dialog, savePresetsSpy } = await openBatchModal()
    const d = within(dialog)

    fireEvent.change(d.getByTestId('mp-find-input'), { target: { value: '生活垫' } })
    fireEvent.change(d.getByTestId('mp-replace-input'), { target: { value: '防滑垫' } })
    fireEvent.click(d.getByTestId('mp-replace-trigger-btn'))
    fireEvent.click(d.getByTestId('mp-replace-confirm-btn'))
    await waitFor(() => expect(savePresetsSpy).toHaveBeenCalledTimes(1))

    fireEvent.click(d.getByRole('button', { name: '完成并收起' }))
    expect(screen.queryByTestId('mp-batch-dialog')).toBeNull()

    fireEvent.change(screen.getByRole('combobox', { name: /构图预设/ }), { target: { value: 'detail_01' } })
    expect(screen.getByRole('textbox', { name: '模板全文' })).toHaveValue('详情首屏海报，{prod_name}防滑垫融入{primary_scene}')
  })
})
