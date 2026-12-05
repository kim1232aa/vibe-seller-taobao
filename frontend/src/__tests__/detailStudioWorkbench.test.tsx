import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { DetailStudioWorkbench } from '../components/detailStudio'
import { detailStudioApi } from '../components/detailStudio/detailStudioApi'
import type {
  DetailProject,
  DetailSlot,
  DetailStudioAiModels,
  StoreItemSummary,
} from '../components/detailStudio/types'
import { makeStore } from '../test/factories'

const STAGE_NAMES = [
  '首屏海报',
  '机能实测',
  '3D 结构',
  '防污演示',
  '场景融入',
  '规格指南',
  '质检售后',
]

function makeSevenSlots(generated = false): DetailSlot[] {
  return STAGE_NAMES.map((stage, idx) => {
    const n = idx + 1
    const slotId = `detail_0${n}`
    return {
      slot_id: slotId,
      index: n,
      stage_name: stage,
      title: `详情0${n}_${stage}`,
      desc: `${stage}描述`,
      template: `${stage}模板 {prod_name}`,
      default_template: `${stage}模板 {prod_name}`,
      is_custom: false,
      prompt: `${stage}渲染提示词`,
      aspect_ratio: '3:4',
      resolution: '2K',
      ref_image_index: 0,
      status: generated ? 'succeeded' : 'idle',
      error_code: null,
      error_message: null,
      image_rel_path: generated ? `outputs/${slotId}_abc.jpg` : null,
      image_url: generated ? `/api/detail-studio/projects/ds_1/assets/outputs/${slotId}_abc.jpg` : null,
      download_url: generated ? `/api/detail-studio/projects/ds_1/assets/outputs/${slotId}_abc.jpg?attachment=1` : null,
      width: generated ? 750 : null,
      height: generated ? 1000 : null,
      raw_width: generated ? 1500 : null,
      raw_height: generated ? 2000 : null,
      size_bytes: generated ? 102400 : null,
      model_used: generated ? 'gptfree-pool/gpt-image-2.6' : null,
      ai_review: generated
        ? {
            verdict: 'pass',
            reasons: [],
            checks: { same_product: true, compliance_and_safety: true },
            observed_subject: '示例陶瓷杯',
            compliance_issues: [],
            model: 'auto/gemini-4-hydrogen',
            deterministic: null,
          }
        : null,
      human_review: null,
      updated_at: '2026-12-03T00:00:00Z',
    }
  })
}

function makeProject(overrides: Partial<DetailProject> = {}): DetailProject {
  return {
    id: 'ds_1',
    store_id: 'acme',
    store_slug: 'acme',
    item_id: '100000000001',
    title: '示例陶瓷杯',
    product_name: '示例陶瓷杯',
    selling_points: ['双层隔热'],
    preset_style: '现代极简商业风',
    user_hints: '',
    target_width_px: 750,
    default_aspect_ratio: '3:4',
    default_resolution: '2K',
    ai_model: '',
    review_model: 'auto/gemini-4-hydrogen',
    auto_review: true,
    profile: {
      category: '',
      materials: '',
      pain_point_test: '',
      layer_structure: '',
      scale_props: [],
      primary_scene: '',
      sub_scenes: [],
      style_recommend: '',
    },
    references: [
      {
        ref_id: 'ref_1',
        filename: 'cup.jpg',
        rel_path: 'refs/ref_1.jpg',
        width: 800,
        height: 800,
        size_bytes: 50000,
        source_url: null,
        preview_url: '/api/detail-studio/projects/ds_1/assets/refs/ref_1.jpg',
        created_at: '2026-12-03T00:00:00Z',
      },
    ],
    slots: makeSevenSlots(false),
    batch_state: {
      running: false,
      stop_requested: false,
      total: 7,
      completed: 0,
      succeeded: 0,
      failed: 0,
      current_slot_ids: [],
      started_at: null,
      finished_at: null,
    },
    created_at: '2026-12-03T00:00:00Z',
    updated_at: '2026-12-03T00:00:00Z',
    ...overrides,
  }
}

function makeAiModels(): DetailStudioAiModels {
  return {
    generation_models: [
      'gptfree-pool/gpt-image-2.6',
      'doubao-seedream-4-5',
      'qwen_image_2_0_pro',
    ],
    default_generation_model: 'gptfree-pool/gpt-image-2.6',
    review_models: ['auto/gemini-4-hydrogen'],
    default_review_model: 'auto/gemini-4-hydrogen',
    provider_names: { magpie: 'Magpie' },
    model_labels: {},
    model_capabilities: {
      'gptfree-pool/gpt-image-2.6': {
        known_profile: false,
        is_video: false,
        unsupported_model_tier: false,
        resolutions: [
          { value: '1K', label: '1K', default_aspect: '3:4', aspects: ['1:1', '3:4', '4:3', '16:9', '9:16', '3:2', '2:3'] },
          { value: '2K', label: '2K', default_aspect: '3:4', aspects: ['1:1', '3:4', '4:3', '16:9', '9:16', '3:2', '2:3'] },
          { value: '4K', label: '4K', default_aspect: '3:4', aspects: ['1:1', '3:4', '4:3', '16:9', '9:16', '3:2', '2:3'] },
        ],
        default_resolution: '2K',
        default_aspect: '3:4',
        allows_auto_aspect: true,
      },
      'doubao-seedream-4-5': {
        known_profile: true,
        is_video: false,
        unsupported_model_tier: false,
        resolutions: [
          {
            value: '2K',
            label: '2K',
            default_aspect: '3:4',
            aspects: ['1:1', '4:3', '3:4', '16:9', '9:16', '3:2', '2:3', '21:9'],
            pixels: {
              '1:1': [2048, 2048],
              '3:4': [1728, 2304],
              '16:9': [2560, 1440],
            },
          },
          {
            value: '4K',
            label: '4K',
            default_aspect: '1:1',
            aspects: ['1:1', '4:3', '3:2', '16:9', '21:9'],
            pixels: {
              '1:1': [4096, 4096],
              '16:9': [5404, 3040],
            },
          },
        ],
        default_resolution: '2K',
        default_aspect: '3:4',
        allows_auto_aspect: false,
      },
      qwen_image_2_0_pro: {
        known_profile: true,
        is_video: false,
        unsupported_model_tier: false,
        resolutions: [
          {
            value: 'rec',
            label: '官方推荐',
            default_aspect: '3:4',
            aspects: ['1:1', '16:9', '9:16', '4:3', '3:4'],
            pixels: {
              '3:4': [1728, 2368],
              '9:16': [1536, 2688],
            },
          },
        ],
        default_resolution: 'rec',
        default_aspect: '3:4',
        allows_auto_aspect: false,
      },
    },
    spec: {
      default_width_px: 750,
      allowed_widths: [620, 750, 790, 1440],
      width_presets: [
        { width: 750, label: '750px（无线端常用·未在接口报告验证）', verified: false, note: 'note' },
        { width: 620, label: '620px（千牛神笔兜底基准宽）', verified: true, note: 'note' },
      ],
      default_aspect_ratio: '3:4',
      aspect_ratios: ['3:4', '2:3', '9:16', '1:1', '4:3', '3:2', '16:9', '21:9'],
      default_resolution: '2K',
      allowed_resolutions: ['1K', '2K', '3K', '4K', 'rec'],
      max_bytes: 3 * 1024 * 1024,
      min_acceptable_width_px: 620,
      fallback_split_height_px: 960,
      style_presets: {
        现代极简商业风: '纯净通透、白光微影',
      },
      unverified_notes: ['750px 未在接口报告验证'],
    },
    template_variables: [],
  }
}

beforeEach(async () => { await i18n.changeLanguage('zh') })
afterEach(() => vi.restoreAllMocks())

describe('DetailStudioWorkbench', () => {
  it('renders 7 fixed detail stages, spec notice, and runs plan + batch generate', async () => {
    const initial = makeProject()
    const planned = makeProject({
      slots: makeSevenSlots(false).map(s => ({ ...s, prompt: `已规划:${s.stage_name}` })),
    })
    const completed = makeProject({
      slots: makeSevenSlots(true),
      batch_state: {
        running: false,
        stop_requested: false,
        total: 7,
        completed: 7,
        succeeded: 7,
        failed: 0,
        current_slot_ids: [],
        started_at: '2026-12-03T00:00:00Z',
        finished_at: '2026-12-03T00:00:10Z',
      },
    })

    vi.spyOn(detailStudioApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(detailStudioApi, 'listProjects').mockResolvedValue([initial])
    vi.spyOn(detailStudioApi, 'listStoreItems').mockResolvedValue([])
    vi.spyOn(detailStudioApi, 'updateProject').mockResolvedValue(initial)
    const planSpy = vi.spyOn(detailStudioApi, 'planSlots').mockResolvedValue(planned)
    const batchSpy = vi.spyOn(detailStudioApi, 'batchGenerate').mockResolvedValue(completed)

    const store = makeStore({ id: 'acme', name: 'Acme Store', platforms: ['taobao'] })
    render(<DetailStudioWorkbench store={store} />)

    await waitFor(() => {
      expect(screen.getByTestId('detail-slot-card-detail_01')).toBeInTheDocument()
      expect(screen.getByTestId('detail-slot-card-detail_07')).toBeInTheDocument()
    })
    expect(screen.getByText(/不提供自动发布详情图/)).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('detail-ai-plan-btn'))
    await waitFor(() => {
      expect(planSpy).toHaveBeenCalledWith(
        'ds_1',
        expect.objectContaining({ use_ai_extract: true }),
      )
    })

    fireEvent.click(screen.getByTestId('detail-generate-all-btn'))
    await waitFor(() => {
      expect(batchSpy).toHaveBeenCalledWith(
        'ds_1',
        expect.objectContaining({ only_pending: true, target_width_px: 750 }),
      )
    })

    await waitFor(() => {
      expect(screen.getByTestId('detail-export-zip-link')).toHaveAttribute(
        'href',
        '/api/detail-studio/projects/ds_1/export.zip',
      )
    })
  })

  it('supports human review approval, long preview modal, and store item import', async () => {
    const generatedProj = makeProject({ slots: makeSevenSlots(true) })
    const approvedSlots = makeSevenSlots(true)
    approvedSlots[0] = {
      ...approvedSlots[0],
      human_review: {
        decision: 'approve',
        note: '',
        checklist: { same_product: true },
        reviewed_at: '2026-12-03T00:01:00Z',
      },
    }
    const approvedProj = makeProject({ slots: approvedSlots })
    const storeItem: StoreItemSummary = {
      source: 'material_center',
      item_id: '100000000099',
      title: '测试保温水杯',
      cover_url: 'https://example.com/cup.jpg',
      reference_urls: ['https://example.com/cup.jpg'],
      selling_points: ['长效保温'],
    }

    vi.spyOn(detailStudioApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(detailStudioApi, 'listProjects').mockResolvedValue([generatedProj])
    vi.spyOn(detailStudioApi, 'listStoreItems').mockResolvedValue([storeItem])
    vi.spyOn(detailStudioApi, 'updateProject').mockResolvedValue(generatedProj)
    const importSpy = vi
      .spyOn(detailStudioApi, 'importReferencesFromUrls')
      .mockResolvedValue(generatedProj)
    const humanSpy = vi
      .spyOn(detailStudioApi, 'humanReviewSlot')
      .mockResolvedValue(approvedProj)

    const store = makeStore({ id: 'acme', name: 'Acme Store', platforms: ['taobao'] })
    render(<DetailStudioWorkbench store={store} />)

    await waitFor(() => {
      expect(screen.getByText(/从店铺商品库导入/)).toBeInTheDocument()
    })

    // Import store item
    fireEvent.click(screen.getByText(/从店铺商品库导入/))
    fireEvent.click(screen.getByText('测试保温水杯'))
    await waitFor(() => {
      expect(importSpy).toHaveBeenCalledWith('ds_1', ['https://example.com/cup.jpg'])
    })

    // Open single-slot review modal & approve
    fireEvent.click(screen.getByTestId('detail-review-btn-detail_01'))
    const dialog = await screen.findByTestId('detail-review-dialog')
    fireEvent.click(within(dialog).getByTestId('detail-review-approve-btn'))
    await waitFor(() => {
      expect(humanSpy).toHaveBeenCalledWith(
        'ds_1',
        'detail_01',
        expect.objectContaining({ decision: 'approve' }),
      )
    })

    // Open long-page preview modal
    fireEvent.click(screen.getByTestId('detail-long-preview-btn'))
    const previewDlg = await screen.findByTestId('detail-long-preview-dialog')
    expect(within(previewDlg).getByText(/7 段式详情长图拼接预览/)).toBeInTheDocument()
    expect(within(previewDlg).getByText(/仅导出已确认 ZIP/)).toBeInTheDocument()
  })

  it('keeps a new model pending during slot edits and saves it before batch generation', async () => {
    const initial = makeProject({ ai_model: 'doubao-seedream-4-5' })
    const model = 'qwen_image_2_0_pro'
    const saved = makeProject({
      ai_model: model,
      default_resolution: 'rec',
      slots: makeSevenSlots().map(slot => ({ ...slot, resolution: 'rec' })),
    })
    vi.spyOn(detailStudioApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(detailStudioApi, 'listProjects').mockResolvedValue([initial])
    const updateSlot = vi.spyOn(detailStudioApi, 'updateSlot').mockResolvedValue(initial)
    const save = vi.spyOn(detailStudioApi, 'updateProject').mockResolvedValue(saved)
    const generate = vi.spyOn(detailStudioApi, 'batchGenerate').mockResolvedValue(saved)

    render(<DetailStudioWorkbench />)
    const aiModel = await screen.findByLabelText('生图模型（共用网关）')
    fireEvent.change(aiModel, { target: { value: model } })
    const prompt = screen.getAllByLabelText('生图提示词')[0]
    fireEvent.change(prompt, { target: { value: '测试新提示词' } })
    fireEvent.blur(prompt)
    await waitFor(() => expect(aiModel).toBeEnabled())
    expect(updateSlot).toHaveBeenCalledExactlyOnceWith('ds_1', 'detail_01', { prompt: '测试新提示词' })
    expect(aiModel).toHaveValue(model)

    const aspect = screen.getByTestId('detail-slot-aspect-detail_01')
    expect(aspect).toBeDisabled()
    expect(screen.getByRole('status')).toHaveTextContent('保存规格配置')
    expect(save).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('detail-generate-all-btn'))
    await waitFor(() => expect(generate).toHaveBeenCalledOnce())
    expect(save).toHaveBeenCalledWith('ds_1', expect.objectContaining({
      ai_model: model,
      default_resolution: 'rec',
    }))
    expect(save.mock.invocationCallOrder[0]).toBeLessThan(generate.mock.invocationCallOrder[0])
    expect(aiModel).toHaveValue(model)
    expect(screen.getByTestId('detail-slot-resolution-detail_01')).toHaveValue('rec')
    expect(aspect).toBeEnabled()
  })

  it('uses server size capabilities for a saved model missing from the catalogue', async () => {
    const model = 'doubao-seedream-4-0-4k'
    const initial = makeProject({ ai_model: model, default_resolution: '4K' })
    vi.spyOn(detailStudioApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(detailStudioApi, 'listProjects').mockResolvedValue([initial])
    const capabilities = vi.spyOn(detailStudioApi, 'getModelCapabilities').mockResolvedValue({
      known_profile: true,
      is_video: false,
      unsupported_model_tier: false,
      resolutions: [{ value: '4K', label: '4K', aspects: ['1:1', '16:9'], default_aspect: '1:1' }],
      default_resolution: '4K',
      default_aspect: '1:1',
      allows_auto_aspect: false,
    })

    render(<DetailStudioWorkbench />)
    const aspect = await screen.findByTestId('detail-slot-aspect-detail_01')
    await waitFor(() => expect(aspect).toBeEnabled())
    expect(capabilities).toHaveBeenCalledExactlyOnceWith(model)
    expect(screen.getByLabelText('生图模型（共用网关）')).toHaveValue(model)
    expect(aspect).toHaveValue('1:1')
    expect(within(aspect).getAllByRole('option')).toHaveLength(2)
  })

  it('supports per-slot resolution + aspect selection, model linkage, batch update, and single generation forwarding', async () => {
    const legacySlots = makeSevenSlots(false).map(s => {
      const copy = { ...s }
      delete copy.resolution
      return copy
    })
    const initial = makeProject({
      ai_model: 'doubao-seedream-4-5',
      default_resolution: undefined,
      slots: legacySlots,
    })
    const updatedSlot1 = makeProject({
      ai_model: 'doubao-seedream-4-5',
      slots: makeSevenSlots(false).map((s, i) =>
        i === 0 ? { ...s, resolution: '4K', aspect_ratio: '16:9' } : s,
      ),
    })
    const batchApplied = makeProject({
      ai_model: 'doubao-seedream-4-5',
      default_resolution: '4K',
      default_aspect_ratio: '16:9',
      slots: makeSevenSlots(false).map(s => ({ ...s, resolution: '4K', aspect_ratio: '16:9' })),
    })
    const generated = makeProject({
      ai_model: 'doubao-seedream-4-5',
      slots: makeSevenSlots(true).map(s => ({ ...s, resolution: '4K', aspect_ratio: '16:9' })),
    })

    vi.spyOn(detailStudioApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(detailStudioApi, 'listProjects').mockResolvedValue([initial])
    vi.spyOn(detailStudioApi, 'listStoreItems').mockResolvedValue([])
    vi.spyOn(detailStudioApi, 'updateProject').mockResolvedValue(batchApplied)
    const updateSlotSpy = vi.spyOn(detailStudioApi, 'updateSlot').mockResolvedValue(updatedSlot1)
    const batchSizeSpy = vi
      .spyOn(detailStudioApi, 'batchUpdateSlotSizes')
      .mockResolvedValue(batchApplied)
    const genOneSpy = vi.spyOn(detailStudioApi, 'generateSlot').mockResolvedValue(generated)

    render(<DetailStudioWorkbench />)

    const resSelect = (await screen.findByTestId('detail-slot-resolution-detail_01')) as HTMLSelectElement
    expect(within(resSelect).queryByRole('option', { name: '1K' })).not.toBeInTheDocument()
    expect(within(resSelect).getByRole('option', { name: '2K' })).toBeInTheDocument()
    expect(within(resSelect).getByRole('option', { name: '4K' })).toBeInTheDocument()

    // Switching slot 1 to 4K clamps 3:4 -> 1:1 (first legal aspect for Seedream 4.5 4K)
    fireEvent.change(resSelect, { target: { value: '4K' } })
    await waitFor(() => {
      expect(updateSlotSpy).toHaveBeenCalledWith('ds_1', 'detail_01', {
        resolution: '4K',
        aspect_ratio: '1:1',
      })
    })
    fireEvent.change(screen.getByTestId('detail-slot-aspect-detail_01'), {
      target: { value: '16:9' },
    })
    await waitFor(() => {
      expect(updateSlotSpy).toHaveBeenCalledWith('ds_1', 'detail_01', {
        resolution: '4K',
        aspect_ratio: '16:9',
      })
    })

    // Batch update size/resolution modal applies to all 7 slots
    fireEvent.click(screen.getByTestId('detail-batch-size-btn'))
    const dlg = await screen.findByTestId('detail-batch-size-dialog')
    fireEvent.change(within(dlg).getByLabelText('批量分辨率'), { target: { value: '4K' } })
    fireEvent.change(within(dlg).getByLabelText('批量尺寸'), { target: { value: '16:9' } })
    fireEvent.click(within(dlg).getByTestId('detail-batch-size-apply-btn'))
    await waitFor(() => {
      expect(batchSizeSpy).toHaveBeenCalledWith('ds_1', {
        resolution: '4K',
        aspect_ratio: '16:9',
      })
    })

    // Single-slot generation forwards slot resolution & aspect_ratio
    fireEvent.click(screen.getByTestId('detail-generate-detail_01'))
    await waitFor(() => {
      expect(genOneSpy).toHaveBeenCalledWith(
        'ds_1',
        'detail_01',
        expect.objectContaining({
          resolution: '4K',
          aspect_ratio: '16:9',
          target_width_px: 750,
        }),
      )
    })
  })
})


it('previews the uploaded composition and requests the configured slices', async () => {
  const asset = { filename: 'cover.jpg', width: 750, height: 200, url: '/demo/cover.jpg', rel_path: 'outputs/cover.jpg' }
  const initial = makeProject()
  const project = makeProject({ composition: { prefix: asset, long: { ...asset, filename: 'body.jpg', url: '/demo/body.jpg' }, suffix: null } })
  vi.spyOn(detailStudioApi, 'getAiModels').mockResolvedValue(makeAiModels())
  vi.spyOn(detailStudioApi, 'listProjects').mockResolvedValue([initial])
  const upload = vi.spyOn(detailStudioApi, 'uploadComposition').mockResolvedValue(project)
  render(<DetailStudioWorkbench />)
  const file = new File(['fixture'], 'cover.jpg', { type: 'image/jpeg' })
  fireEvent.change(await screen.findByLabelText('前缀图'), { target: { files: [file] } })
  await waitFor(() => expect(upload).toHaveBeenCalledWith(initial.id, 'prefix', file))
  const download = await screen.findByRole('link', { name: '下载组合切片 ZIP' })
  fireEvent.change(screen.getByLabelText('每片最大高度（px）'), { target: { value: '1200' } })
  expect(download).toHaveAttribute('href', expect.stringContaining('layout=sliced&slice_height_px=1200'))
  fireEvent.click(screen.getByTestId('detail-long-preview-btn'))
  expect(screen.getByRole('dialog').querySelectorAll('img')).toHaveLength(2)
})
