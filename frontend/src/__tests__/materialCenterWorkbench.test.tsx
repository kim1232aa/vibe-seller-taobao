import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { materialCenterApi } from '../materialCenterApi'
import { MaterialCenterWorkbench } from '../views/MaterialCenterWorkbench'
import { TasksView, type TasksViewProps } from '../views/TasksView'
import zh from '../i18n/locales/zh/translation.json'
import type { MaterialBatchSlotType, MaterialCenterItem, MaterialTypeKey } from '../materialCenterTypes'
import type { Store } from '../types'
import { makeStore } from '../test/factories'
import { createDraftStore } from '../lib/draftStore'

const BASE_TASKSVIEW_PROPS: TasksViewProps = {
  isMobile: false,
  onOpenNav: vi.fn(),
  taskPanelActive: true,
  taskPanelTitle: 'Test Store',
  tasks: [],
  tasksLoading: false,
  selectedTask: null,
  steps: [],
  screenshots: {},
  logs: [],
  agentMessages: [],
  todoItems: [],
  pendingQuestions: null,
  conversationItems: [],
  selectedAnswers: {},
  otherInputs: {},
  showOtherInput: {},
  chatDraft: createDraftStore(),
  chatAttachments: [],
  setChatAttachments: vi.fn(),
  sendChatMessage: vi.fn(),
  stopAgent: vi.fn(),
  retryTask: vi.fn(),
  continueTask: vi.fn(),
  deleteTask: vi.fn(),
  debugMode: false,
  setDebugMode: vi.fn(),
  selectTask: vi.fn(),
  setSelectedTask: vi.fn(),
  setTasks: vi.fn(),
  selectAnswer: vi.fn(),
  setAnswer: vi.fn(),
  toggleOtherInput: vi.fn(),
  setOtherAnswer: vi.fn(),
  submitAllAnswers: vi.fn(),
  submitImageDecision: vi.fn(),
  profiles: [],
  setEditingProfile: vi.fn(),
  setShowProfileModal: vi.fn(),
  questionBannerRef: { current: null },
  currentUser: {
    id: 'u1',
    username: 'tester',
    email: null,
    role: 'admin',
    is_active: true,
    avatar_url: null,
    plan_mode_default: false,
    debug_mode: false,
    default_profile_id: 'default',
    sync_profile_to_schedules: false,
    created_at: '',
  },
  showAllTasks: false,
  openCreateModal: vi.fn(),
  taskSubTab: 'onetime',
  setTaskSubTab: vi.fn(),
  schedules: [],
  selectedSchedule: null,
  scheduleTasks: [],
  showCreateSchedule: false,
  setShowCreateSchedule: vi.fn(),
  selectSchedule: vi.fn(),
  deleteSchedule: vi.fn(),
  toggleSchedulePause: vi.fn(),
  triggerSchedule: vi.fn(),
  replanSchedule: vi.fn(),
  setSelectedSchedule: vi.fn(),
  closeSchedule: vi.fn(),
  onScheduleUpdated: vi.fn(),
  selectedStore: null,
  stores: [],
}

async function setupI18n() {
  const i18n = createInstance()
  await i18n.use(initReactI18next).init({
    lng: 'zh',
    resources: { zh: { translation: zh } },
    interpolation: { escapeValue: false },
  })
  return i18n
}

function makeSampleItem(overrides: Partial<MaterialCenterItem> = {}): MaterialCenterItem {
  return {
    id: 'mc-1',
    store_id: 'store-tb',
    item_id: '100000000001',
    title: 'Sample Serum Oil 15ml',
    price: '19.9',
    shelf_status: 'in_stock',
    cover_url: 'https://img.alicdn.com/example/s1.jpg',
    reference_images: [
      { slot: 1, url: 'https://img.alicdn.com/example/s1.jpg', kind: '1:1主图', recommended: true, is_text_heavy: false },
      { slot: 2, url: 'https://img.alicdn.com/example/s2.jpg', kind: '1:1主图', recommended: false, is_text_heavy: true },
    ],
    qianniu_assets: {
      main_count: 10,
      white_bg: { url: null, status: '待补充', issue: null },
      transparent: { url: null, status: null, issue: null },
      scene: { url: null, status: null, issue: null },
      video: { count: 0, status: null },
      activity: { count: 0, status: null },
      copy_fields: {
        sell_point_1: '',
        sell_point_2: '',
        short_title: '',
        item_title_8: '',
        recommend_reason: '',
      },
      quality_issues: [],
    },
    copy_draft: {
      sell_point_1: '',
      sell_point_2: '',
      short_title: '',
      item_title_8: '',
      recommend_reason: '',
    },
    status: 'synced',
    last_error: null,
    last_synced_at: '2026-12-02T08:00:00Z',
    candidates: [
      {
        candidate_id: 'cand-wb-1',
        item_id: '100000000001',
        material_type: 'white_bg',
        image_url: '/api/stores/store-tb/material-center/candidates/cand-wb-1/download?attachment=0',
        download_url: '/api/stores/store-tb/material-center/candidates/cand-wb-1/download?attachment=1',
        image_format: 'jpg',
        width: 800,
        height: 800,
        size_bytes: 120000,
        has_alpha: false,
        target_aspect: '1:1',
        model: 'nano/gemini-nano-banana-2.1',
        generation_method: 'ai',
        custom_prompt: null,
        generation_note: 'studio white bg',
        reference_images: ['https://img.alicdn.com/example/s1.jpg'],
        ai_review: {
          verdict: 'pass',
          reasons: [],
          checks: { same_product: true, pure_white_bg: true, no_human_parts: true },
          model: 'auto/qwen4-max',
        },
        human_review: null,
        created_at: '2026-12-02T08:05:00Z',
      },
    ],
    updated_at: '2026-12-02T08:05:00Z',
    ...overrides,
  }
}

afterEach(() => vi.restoreAllMocks())

describe('Independent MaterialCenterWorkbench', () => {
  it('mounts dedicated 素材中心 tab for Taobao store without mixing with 主图补齐', async () => {
    const i18n = await setupI18n()
    const amazonStore = makeStore({ id: 's-amz', name: 'Amz', platforms: ['amazon'] })
    const taobaoStore = makeStore({ id: 'store-tb', name: 'Tb', platforms: ['taobao'] })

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
      counts: { total: 0, missing_white_bg: 0, missing_transparent: 0, missing_scene: 0, missing_copy: 0, pending_human_review: 0, ready: 0, done: 0 },
      last_synced_at: null,
    })

    const { rerender } = render(
      <I18nextProvider i18n={i18n}>
        <TasksView {...BASE_TASKSVIEW_PROPS} selectedStore={amazonStore} stores={[amazonStore]} />
      </I18nextProvider>,
    )
    expect(screen.queryByRole('button', { name: '素材中心' })).toBeNull()

    rerender(
      <I18nextProvider i18n={i18n}>
        <TasksView {...BASE_TASKSVIEW_PROPS} selectedStore={taobaoStore} stores={[taobaoStore]} taskSubTab="onetime" />
      </I18nextProvider>,
    )
    const mcTab = screen.getByRole('button', { name: '素材中心' })
    expect(mcTab).toBeInTheDocument()
    fireEvent.click(mcTab)

    await waitFor(() => {
      expect(screen.getByTestId('material-center-workbench')).toBeInTheDocument()
      expect(screen.getByRole('tab', { name: '基础素材补齐' })).toHaveAttribute('aria-selected', 'true')
    })
  })

  it('supports targeted sync, one-click cutout from white_bg, copy edit, and native dialog review', async () => {
    const i18n = await setupI18n()
    const store: Store = makeStore({ id: 'store-tb', name: 'Tb', platforms: ['taobao'] })
    const item = makeSampleItem()
    const cutoutItem = makeSampleItem({
      candidates: [
        ...item.candidates,
        {
          candidate_id: 'cand-tr-1',
          item_id: '100000000001',
          material_type: 'transparent',
          image_url: '/api/stores/store-tb/material-center/candidates/cand-tr-1/download?attachment=0',
          download_url: '/api/stores/store-tb/material-center/candidates/cand-tr-1/download?attachment=1',
          image_format: 'png',
          width: 800,
          height: 800,
          size_bytes: 180000,
          has_alpha: true,
          target_aspect: '1:1',
          model: 'nano/gemini-nano-banana-2.1',
          generation_method: 'cutout',
          custom_prompt: null,
          generation_note: 'cutout',
          reference_images: ['https://img.alicdn.com/example/s1.jpg'],
          ai_review: { verdict: 'pass', reasons: [], checks: { clean_cutout: true }, model: 'auto/qwen4-max' },
          human_review: null,
          created_at: '2026-12-02T08:06:00Z',
        },
      ],
    })

    vi.spyOn(materialCenterApi, 'getAiModels').mockResolvedValue({
      generation_models: ['nano/gemini-nano-banana-2.1'],
      review_models: ['auto/qwen4-max'],
      default_generation_model: 'nano/gemini-nano-banana-2.1',
      default_review_model: 'auto/qwen4-max',
      provider_names: {},
      model_labels: {},
    })
    vi.spyOn(materialCenterApi, 'getItems')
      .mockResolvedValueOnce({
        items: [item],
        total: 1,
        counts: { total: 1, missing_white_bg: 1, missing_transparent: 1, missing_scene: 1, missing_copy: 1, pending_human_review: 1, ready: 0, done: 0 },
        last_synced_at: '2026-12-02T08:00:00Z',
      })
      .mockResolvedValue({
        items: [cutoutItem],
        total: 1,
        counts: { total: 1, missing_white_bg: 1, missing_transparent: 1, missing_scene: 1, missing_copy: 1, pending_human_review: 1, ready: 0, done: 0 },
        last_synced_at: '2026-12-02T08:06:00Z',
      })

    const syncSpy = vi.spyOn(materialCenterApi, 'sync').mockResolvedValue({
      synced_count: 1,
      total_remote: 1,
      items: [item],
    })
    const cutoutSpy = vi.spyOn(materialCenterApi, 'cutoutTransparent').mockResolvedValue({
      candidate: cutoutItem.candidates[1],
      item: cutoutItem,
    })
    const copySpy = vi.spyOn(materialCenterApi, 'generateCopy').mockResolvedValue({
      ...cutoutItem,
      copy_draft: {
        sell_point_1: '水光镜面润唇',
        sell_point_2: '淡化唇纹保湿',
        short_title: '水光润唇油',
        item_title_8: '水光护唇油',
        recommend_reason: '素颜提亮显嫩',
      },
    })

    render(
      <I18nextProvider i18n={i18n}>
        <MaterialCenterWorkbench store={store} />
      </I18nextProvider>,
    )

    await screen.findByText('Sample Serum Oil 15ml')
    expect(screen.getByText('推荐')).toBeInTheDocument()
    expect(screen.getByText('文字多')).toBeInTheDocument()

    // Targeted single-item sync
    fireEvent.change(screen.getByTestId('mc-sync-query-input'), { target: { value: '100000000001' } })
    fireEvent.click(screen.getByTestId('mc-sync-btn'))
    await waitFor(() => {
      expect(syncSpy).toHaveBeenCalledWith('store-tb', {
        query: '100000000001',
        page: 1,
        page_size: 10,
        fetch_slots: true,
      })
    })

    // One-click cutout from white_bg inside transparent slot menu
    fireEvent.click(screen.getByTestId('mc-slot-menu-btn-100000000001-transparent'))
    const cutoutBtn = await screen.findByTestId('mc-cutout-from-white-100000000001')
    fireEvent.click(cutoutBtn)
    await waitFor(() => {
      expect(cutoutSpy).toHaveBeenCalledWith('store-tb', '100000000001', expect.objectContaining({ source_candidate_id: 'cand-wb-1' }))
    })

    // Copy modal + AI generate copy
    fireEvent.click(screen.getByTestId('mc-copy-btn-100000000001'))
    const copyModal = await screen.findByTestId('mc-copy-dialog')
    fireEvent.click(within(copyModal).getByRole('button', { name: /AI 生成卖点文案/ }))
    await waitFor(() => {
      expect(copySpy).toHaveBeenCalled()
    })
  })

  async function mountCreativeOptions(models: string[] = []) {
    const i18n = await setupI18n()
    const store = makeStore({ id: 'store-tb', platforms: ['taobao'] })
    const item = makeSampleItem()
    vi.spyOn(materialCenterApi, 'getAiModels').mockResolvedValue({ generation_models: models, default_generation_model: models[0] ?? '', review_models: [], default_review_model: '' })
    vi.spyOn(materialCenterApi, 'getPresets').mockResolvedValue({
      presets: [
        { slot_id: 'detail_02', kind: 'detail', index: 2, title: '实测演示', desc: '', template: '展示 {pain_test}' },
        { slot_id: 'detail_03', kind: 'detail', index: 3, title: '内部结构', desc: '', template: '展示 {layers}' },
        {
          slot_id: 'sku_01', kind: 'sku', index: 1,
          title: 'SKU_01_经典花色规格图', desc: '',
          template: '1:1 白底 {prod_name}',
        },
      ],
      style_presets: { '自然光': '窗边拍摄' },
    })
    vi.spyOn(materialCenterApi, 'getItems').mockResolvedValue({ items: [item], total: 1, counts: {
      total: 1, missing_white_bg: 1, missing_transparent: 1, missing_scene: 1, missing_copy: 1, pending_human_review: 1, ready: 0, done: 0,
    } })
    const generated = { candidate: { ...item.candidates[0], material_type: 'scene' as const }, item }
    const generate = vi.spyOn(materialCenterApi, 'generate').mockResolvedValue(generated)
    render(<I18nextProvider i18n={i18n}><MaterialCenterWorkbench store={store} /></I18nextProvider>)
    await screen.findByText(item.title)
    fireEvent.click(screen.getByText(/场景图高级选项/))
    await screen.findByRole('option', { name: '实测演示' })
    const submit = async (type: MaterialTypeKey = 'scene') => {
      const open = screen.getByTestId(`mc-slot-menu-btn-${item.item_id}-${type}`)
      await waitFor(() => expect(open).toBeEnabled())
      fireEvent.click(open)
      fireEvent.click(screen.getByRole('menuitem', { name: /AI 生成|按参考重新生成/ }))
      await waitFor(() => expect(open).toBeEnabled())
    }
    return { generate, generated, submit }
  }

  it('lets a seller fill every named template variable and retry after missing visual evidence', async () => {
    const { generate, submit, generated } = await mountCreativeOptions()
    generate.mockImplementation(async (_store, _id, body) => {
      if (body.preset_slot_id === 'detail_02' && !body.preset_context?.pain_test) {
        throw Object.assign(new Error('Request failed (400)'), { detail: '预设 detail_02 缺少可用依据：pain_test。请更换参考图或用 preset_context 明确补充后重试。' })
      }
      return generated
    })
    const preset = screen.getByRole('combobox', { name: /构图预设/ })
    fireEvent.change(preset, { target: { value: 'detail_02' } })
    await submit()
    expect(screen.getByRole('status')).toHaveTextContent('缺少可用依据：pain_test')

    const summary = screen.getByText(/手动补充预设变量/)
    expect(summary.closest('details')).not.toHaveAttribute('open')
    fireEvent.click(summary)
    const values = { prod_name: '示例收纳盒', style: '浅色背景', selling_str: '盖子可拆', pain_test: '演示单手开盖', layers: '外壳与内托', props_str: '铅笔作参照', primary_scene: '书桌', scenes_str: '抽屉、书架' }
    for (const [key, value] of Object.entries(values)) {
      const field = screen.getByRole('textbox', { name: new RegExp(`\\{${key}\\}`) })
      expect(field).toHaveAccessibleName(/[\u4e00-\u9fff]/)
      expect(field.getAttribute('placeholder')).toBeTruthy()
      fireEvent.change(field, { target: { value: ` ${value} ` } })
    }
    fireEvent.click(summary)
    await submit()
    expect(generate.mock.lastCall?.[2].preset_context).toEqual(values)
    expect(screen.queryByRole('status')).toBeNull()
    await submit('white_bg')
    expect(generate.mock.lastCall?.[2]).not.toHaveProperty('preset_context')
    fireEvent.change(preset, { target: { value: '' } })
    await submit()
    expect(generate.mock.lastCall?.[2].preset_context).toBeUndefined()
  })

  it('shows both recommendations, real legacy dimensions and uploads with the selected ratio', async () => {
    const { generated } = await mountCreativeOptions()
    const upload = vi.spyOn(materialCenterApi, 'uploadFile').mockResolvedValue(generated)
    const sceneHint = screen.getByRole('button', { name: '场景图规范' })
    for (const text of ['1440×1440', '1440×1920', '750×750', '750×1000', '≤3MB']) {
      expect(sceneHint.title).toContain(text)
    }
    for (const label of ['白底图规范', '透明图规范']) {
      expect(screen.getByRole('button', { name: label }).title).toMatch(/推荐 1440×1440.*最低 750×750.*≤3MB/)
    }
    const row = screen.getByRole('row', { name: /Sample Serum/ })
    const cells = within(row).getAllByRole('cell')
    expect(cells[2]).toHaveTextContent('800×800')
    expect(cells[3]).toHaveTextContent('推荐 1440×1440')
    expect(cells[4]).toHaveTextContent('1440×1920')
    fireEvent.click(screen.getByTestId(`mc-slot-menu-btn-${generated.item.item_id}-scene`))
    const portrait = screen.getByRole('radio', { name: /3:4.*推荐 1440×1920/ })
    fireEvent.click(portrait)
    fireEvent.click(screen.getByRole('menuitem', { name: '上传本地图片' }))
    const file = new File(['fixture'], 'legacy.jpg', { type: 'image/jpeg' })
    fireEvent.change(row.querySelector('input[type="file"]')!, { target: { files: [file] } })
    await waitFor(() => expect(upload.mock.lastCall?.[2]).toMatchObject({ file, material_type: 'scene', target_aspect: '3:4' }))
  })

  it('checks scene aspect against the model before generating without blocking a supported square image', async () => {
    const { generate, generated, submit } = await mountCreativeOptions(['demo:doubao_seedream_4_0', 'demo:qwen-image-2.0'])
    const sceneMenu = screen.getByTestId(`mc-slot-menu-btn-${generated.item.item_id}-scene`)
    fireEvent.click(sceneMenu)
    fireEvent.click(screen.getByRole('radio', { name: /3:4/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'AI 生成' }))
    expect(generate).not.toHaveBeenCalled()
    expect(await screen.findByRole('status')).toHaveTextContent(/3:4.*更换生图模型/)
    await submit('white_bg')
    expect(generate.mock.lastCall?.[2]).toMatchObject({ material_type: 'white_bg', target_aspect: '1:1' })
    expect(generate.mock.lastCall?.[2].preset_slot_id).toBeUndefined()
    fireEvent.change(screen.getByRole('combobox', { name: /生图模型/ }), { target: { value: 'demo:qwen-image-2.0' } })
    fireEvent.click(sceneMenu)
    fireEvent.click(screen.getByRole('radio', { name: /3:4/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'AI 生成' }))
    await waitFor(() => expect(generate.mock.lastCall?.[2]).toMatchObject({ material_type: 'scene', target_aspect: '3:4', ai_model: 'demo:qwen-image-2.0' }))
  })

  it('sends sku_01 on white-background generation only', async () => {
    const { generate, submit } = await mountCreativeOptions()
    const select = (name: RegExp, value: string) => {
      fireEvent.change(screen.getByRole('combobox', { name }), { target: { value } })
    }
    select(/构图预设/, 'sku_01')
    select(/视觉风格/, '自然光')
    select(/中文压字/, 'overlay')
    fireEvent.change(screen.getByPlaceholderText(/主标题/), {
      target: { value: '不应压到白底' },
    })
    await submit('white_bg')
    expect(generate.mock.lastCall?.[2]).toMatchObject({
      material_type: 'white_bg',
      target_aspect: '1:1',
      preset_slot_id: 'sku_01',
      preset_context: { style: '自然光' },
    })
    expect(generate.mock.lastCall?.[2].text_mode).toBeUndefined()
    expect(generate.mock.lastCall?.[2].text_blocks).toBeUndefined()
    await submit('transparent')
    expect(generate.mock.lastCall?.[2]).toMatchObject({
      material_type: 'transparent',
    })
    expect(generate.mock.lastCall?.[2].preset_slot_id).toBeUndefined()
    await submit('scene')
    expect(generate.mock.lastCall?.[2]).toMatchObject({
      material_type: 'scene',
      preset_slot_id: 'sku_01',
      text_mode: 'overlay',
      text_blocks: [{ type: 'title', text: '不应压到白底' }],
    })
  })

  it('keeps the style picker and omits blank variables so automatic extraction still works', async () => {
    const { generate, submit } = await mountCreativeOptions()
    fireEvent.change(screen.getByRole('combobox', { name: /构图预设/ }), { target: { value: 'detail_03' } })
    fireEvent.change(screen.getByRole('combobox', { name: /视觉风格/ }), { target: { value: '自然光' } })
    fireEvent.click(screen.getByText(/手动补充预设变量/))
    fireEvent.change(screen.getByRole('textbox', { name: /\{layers\}/ }), { target: { value: ' 双层内托 ' } })
    fireEvent.change(screen.getByRole('textbox', { name: /\{pain_test\}/ }), { target: { value: '   ' } })
    await submit()
    expect(generate.mock.lastCall?.[2].preset_context).toEqual({ style: '自然光', layers: '双层内托' })
  })

  it('shows the tag budget and prevents typing or pasting past 28 characters before generation', async () => {
    const user = userEvent.setup()
    const { generate, submit } = await mountCreativeOptions()
    await user.selectOptions(screen.getByRole('combobox', { name: /中文压字/ }), 'overlay')
    const tags = screen.getByPlaceholderText(/卖点标签/)
    await user.type(tags, '标'.repeat(27))
    expect(tags).toHaveAccessibleDescription(/27\s*\/\s*28/)
    await user.paste('签额外文字')
    expect(tags).toHaveValue('标'.repeat(27) + '签')
    expect(tags).toHaveAccessibleDescription(/28\s*\/\s*28/)
    await submit()
    expect(generate.mock.lastCall?.[2].text_blocks).toEqual([{ type: 'tags', text: '标'.repeat(27) + '签' }])
  })

  it('surfaces backend detail.message on sync error instead of raw Request failed status', async () => {
    const i18n = await setupI18n()
    const store: Store = makeStore({ id: 'store-tb', name: 'Tb', platforms: ['taobao'] })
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
      counts: { total: 0, missing_white_bg: 0, missing_transparent: 0, missing_scene: 0, missing_copy: 0, pending_human_review: 0, ready: 0, done: 0 },
      last_synced_at: null,
    })
    const err = Object.assign(new Error('Request failed (409)'), {
      detail: { code: 'session_unavailable', message: '请先打开已绑定的店铺浏览器并确认千牛已登录。' },
      status: 409,
    })
    vi.spyOn(materialCenterApi, 'sync').mockRejectedValue(err)

    render(
      <I18nextProvider i18n={i18n}>
        <MaterialCenterWorkbench store={store} />
      </I18nextProvider>,
    )

    fireEvent.change(screen.getByTestId('mc-sync-query-input'), { target: { value: '100000000001' } })
    fireEvent.click(screen.getByTestId('mc-sync-btn'))
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent('请先打开已绑定的店铺浏览器并确认千牛已登录。')
      expect(screen.getByRole('status')).not.toHaveTextContent('Request failed (409)')
    })
  })

  it('renders two-row nowrap sidebar subtabs for Taobao stores and supports writeback from row, copy modal, and review modal', async () => {
    const i18n = await setupI18n()
    const taobaoStore = makeStore({ id: 'store-tb', name: 'Tb', platforms: ['taobao'] })

    const approvedItem = makeSampleItem({
      status: 'ready',
      candidates: [
        {
          ...makeSampleItem().candidates[0],
          human_review: { decision: 'approve', reviewed_at: '2026-12-02T08:10:00Z' },
        },
      ],
    })
    const writtenItem = makeSampleItem({
      status: 'done',
      qianniu_assets: {
        ...approvedItem.qianniu_assets,
        white_bg: { url: 'https://img.alicdn.com/example/white_written.jpg', status: '审核中', issue: null },
        transparent: { url: 'https://img.alicdn.com/example/tr.png', status: '审核通过', issue: null },
        scene: { url: 'https://img.alicdn.com/example/sc.jpg', status: '审核通过', issue: null },
      },
      candidates: [
        {
          ...approvedItem.candidates[0],
          human_review: {
            decision: 'approve',
            reviewed_at: '2026-12-02T08:10:00Z',
            written_url: 'https://img.alicdn.com/example/white_written.jpg',
            written_at: '2026-12-02T08:12:00Z',
          },
        },
      ],
    })

    vi.spyOn(materialCenterApi, 'getAiModels').mockResolvedValue({
      generation_models: ['nano/gemini-nano-banana-2.1'],
      review_models: ['auto/qwen4-max'],
      default_generation_model: 'nano/gemini-nano-banana-2.1',
      default_review_model: 'auto/qwen4-max',
      provider_names: {},
      model_labels: {},
    })
    vi.spyOn(materialCenterApi, 'getItems').mockResolvedValue({
      items: [approvedItem],
      total: 1,
      counts: { total: 1, missing_white_bg: 0, missing_transparent: 1, missing_scene: 1, missing_copy: 1, pending_human_review: 0, ready: 1, done: 0 },
      last_synced_at: '2026-12-02T08:10:00Z',
    })
    const updateCopySpy = vi.spyOn(materialCenterApi, 'updateCopy').mockResolvedValue(approvedItem)
    const writebackSpy = vi.spyOn(materialCenterApi, 'writeback').mockResolvedValue({
      ok: true,
      readback_verified: true,
      written_images: ['white_bg'],
      written_copy_fields: [],
      platform_auditing: ['white_bg'],
      message: '已把 白底图 补到千牛并回读核验生效（白底图平台审核中）',
      item: writtenItem,
    })

    const { unmount } = render(
      <I18nextProvider i18n={i18n}>
        <TasksView {...BASE_TASKSVIEW_PROPS} selectedStore={taobaoStore} stores={[taobaoStore]} taskSubTab="onetime" />
      </I18nextProvider>,
    )
    const taskType = document.querySelector('[data-tour="task-type"]') as HTMLElement
    const buttons = within(taskType).getAllByRole('button')
    expect(buttons.map(b => b.textContent)).toEqual(['常规', '定时', '主图补齐', '素材中心', '采集', '买家秀', '主图视频'])
    for (const btn of buttons) {
      expect(btn.className).toContain('whitespace-nowrap')
    }
    unmount()

    render(
      <I18nextProvider i18n={i18n}>
        <MaterialCenterWorkbench store={taobaoStore} />
      </I18nextProvider>,
    )
    const wbBtn = await screen.findByTestId('mc-writeback-btn-100000000001')
    fireEvent.click(wbBtn)
    await waitFor(() => {
      expect(writebackSpy).toHaveBeenCalledWith('store-tb', '100000000001', undefined)
      expect(screen.getByRole('status')).toHaveTextContent('已把 白底图 补到千牛并回读核验生效')
    })

    // Open copy modal and click 保存并同步到千牛
    fireEvent.click(screen.getByTestId('mc-copy-btn-100000000001'))
    const copyDlg = await screen.findByTestId('mc-copy-dialog')
    fireEvent.click(within(copyDlg).getByTestId('mc-copy-writeback-btn'))
    await waitFor(() => {
      expect(updateCopySpy).toHaveBeenCalled()
      expect(writebackSpy).toHaveBeenCalledWith('store-tb', '100000000001', {
        material_types: [],
        include_copy: true,
      })
    })
  })

  it('starts durable batch job, stops after current slot, recovers interrupted job on mount, and supports continue vs redo all', async () => {
    const i18n = await setupI18n()
    const storeA = makeStore({ id: 'store-tb', name: 'TbA', platforms: ['taobao'] })
    const storeB = makeStore({ id: 'store-tb-2', name: 'TbB', platforms: ['taobao'] })
    const item1 = makeSampleItem({ id: 'mc-1', item_id: '100000000001', title: '商品一' })
    const item2 = makeSampleItem({ id: 'mc-2', item_id: '100000000002', title: '商品二', candidates: [] })

    vi.spyOn(materialCenterApi, 'getAiModels').mockResolvedValue({
      generation_models: ['nano/gemini-nano-banana-2.1'],
      review_models: ['auto/qwen4-max'],
      default_generation_model: 'nano/gemini-nano-banana-2.1',
      default_review_model: 'auto/qwen4-max',
      provider_names: {},
      model_labels: {},
    })
    vi.spyOn(materialCenterApi, 'getItems').mockImplementation(async sid => ({
      items: sid === 'store-tb' ? [item1, item2] : [],
      total: sid === 'store-tb' ? 2 : 0,
      counts: { total: sid === 'store-tb' ? 2 : 0, missing_white_bg: 1, missing_transparent: 2, missing_scene: 2, missing_copy: 2, pending_human_review: 1, ready: 0, done: 0 },
      last_synced_at: '2026-12-02T08:00:00Z',
    }))

    const runningJob = {
      job_id: 'job-batch-1',
      store_id: 'store-tb',
      status: 'running' as const,
      only_pending: true,
      stop_requested: false,
      current_slot_key: '100000000001:white_bg',
      slot_types: ['white_bg', 'transparent', 'scene'] as MaterialBatchSlotType[],
      total: 6,
      completed: 0,
      succeeded: 0,
      failed: 0,
      skipped: 0,
      stopped: 0,
      interrupted: 0,
      queued: 5,
      running: 1,
      error: null,
      slots: [
        { slot_key: '100000000001:white_bg', center_item_id: 'mc-1', item_id: '100000000001', item_title: '商品一', slot_type: 'white_bg' as const, status: 'running' as const },
        { slot_key: '100000000001:transparent', center_item_id: 'mc-1', item_id: '100000000001', item_title: '商品一', slot_type: 'transparent' as const, status: 'queued' as const },
        { slot_key: '100000000001:scene', center_item_id: 'mc-1', item_id: '100000000001', item_title: '商品一', slot_type: 'scene' as const, status: 'queued' as const },
        { slot_key: '100000000002:white_bg', center_item_id: 'mc-2', item_id: '100000000002', item_title: '商品二', slot_type: 'white_bg' as const, status: 'queued' as const },
        { slot_key: '100000000002:transparent', center_item_id: 'mc-2', item_id: '100000000002', item_title: '商品二', slot_type: 'transparent' as const, status: 'queued' as const },
        { slot_key: '100000000002:scene', center_item_id: 'mc-2', item_id: '100000000002', item_title: '商品二', slot_type: 'scene' as const, status: 'queued' as const },
      ],
      created_at: '2026-12-05T00:00:00Z',
      updated_at: '2026-12-05T00:00:00Z',
      finished_at: null,
    }
    const stoppedJob = {
      ...runningJob,
      status: 'stopped' as const,
      stop_requested: true,
      current_slot_key: null,
      completed: 1,
      succeeded: 1,
      stopped: 5,
      queued: 0,
      running: 0,
      slots: runningJob.slots.map((s, idx) =>
        idx === 0 ? { ...s, status: 'succeeded' as const, candidate_id: 'cand-wb-1' } : { ...s, status: 'stopped' as const },
      ),
      finished_at: '2026-12-05T00:01:00Z',
    }
    const interruptedJob = {
      ...stoppedJob,
      job_id: 'job-interrupted-1',
      status: 'interrupted' as const,
      stop_requested: false,
      stopped: 0,
      interrupted: 5,
      slots: stoppedJob.slots.map((s, idx) => (idx === 0 ? s : { ...s, status: 'interrupted' as const })),
    }

    const latestSpy = vi.spyOn(materialCenterApi, 'getLatestBatchJob').mockResolvedValueOnce(interruptedJob).mockResolvedValue(null)
    const createSpy = vi.spyOn(materialCenterApi, 'createBatchJob').mockResolvedValue(runningJob)
    const getJobSpy = vi.spyOn(materialCenterApi, 'getBatchJob').mockResolvedValue(stoppedJob)
    const stopSpy = vi.spyOn(materialCenterApi, 'stopBatchJob').mockResolvedValue({ ...runningJob, status: 'stopping', stop_requested: true })
    const resumeSpy = vi.spyOn(materialCenterApi, 'resumeBatchJob').mockResolvedValue({ ...stoppedJob, job_id: 'job-interrupted-1' })

    const { rerender } = render(
      <I18nextProvider i18n={i18n}>
        <MaterialCenterWorkbench store={storeA} />
      </I18nextProvider>,
    )

    // 1. Mount recovers persisted interrupted job for storeA
    const bar = await screen.findByTestId('mc-batch-bar')
    expect(bar).toHaveTextContent('中断')
    fireEvent.click(screen.getByTestId('mc-batch-resume-btn'))
    await waitFor(() => {
      expect(resumeSpy).toHaveBeenCalledWith('store-tb', 'job-interrupted-1', { only_pending: true })
    })

    // 2. Explicit redo all from recovered batch bar
    fireEvent.click(screen.getByTestId('mc-batch-redo-all-btn'))
    await waitFor(() => {
      expect(resumeSpy).toHaveBeenCalledWith('store-tb', 'job-interrupted-1', { only_pending: false })
    })

    // 3. Switching store clears storeA batch bar and fetches storeB latest
    rerender(
      <I18nextProvider i18n={i18n}>
        <MaterialCenterWorkbench store={storeB} />
      </I18nextProvider>,
    )
    await waitFor(() => {
      expect(latestSpy).toHaveBeenCalledWith('store-tb-2')
      expect(screen.queryByTestId('mc-batch-bar')).toBeNull()
    })

    // 4. Switch back to storeA, select all items, start new durable batch, and stop after current slot
    rerender(
      <I18nextProvider i18n={i18n}>
        <MaterialCenterWorkbench store={storeA} />
      </I18nextProvider>,
    )
    await screen.findByText('商品一')
    fireEvent.click(screen.getByLabelText('全选当前页'))
    fireEvent.click(screen.getByTestId('mc-batch-generate-btn'))

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        'store-tb',
        expect.objectContaining({
          item_ids: ['100000000001', '100000000002'],
          slot_types: ['white_bg', 'transparent', 'scene'],
          only_pending: true,
        }),
      )
    })

    const stopBtn = await screen.findByTestId('mc-batch-stop-btn')
    fireEvent.click(stopBtn)
    await waitFor(() => {
      expect(stopSpy).toHaveBeenCalledWith('store-tb', 'job-batch-1')
    })
    await waitFor(() => {
      expect(getJobSpy).toHaveBeenCalled()
    })

    // 5. Explicit toolbar Redo All button sends only_pending: false
    fireEvent.click(screen.getByTestId('mc-batch-toolbar-redo-btn'))
    await waitFor(() => {
      expect(createSpy).toHaveBeenLastCalledWith(
        'store-tb',
        expect.objectContaining({
          item_ids: ['100000000001', '100000000002'],
          slot_types: ['white_bg', 'transparent', 'scene'],
          only_pending: false,
        }),
      )
    })
  })
})
