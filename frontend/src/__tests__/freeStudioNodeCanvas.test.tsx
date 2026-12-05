import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import { FreeStudioNodeCanvas } from '../components/freeStudio/FreeStudioNodeCanvas'
import { freeStudioApi } from '../components/freeStudio/freeStudioApi'
import { DEFAULT_REFERENCE_STRENGTHS } from '../components/freeStudio/referenceControl'
import type {
  CanvasEdge,
  CanvasNode,
  CanvasNodePreview,
  CanvasProject,
  FreeStudioCapabilities,
  FreeStudioModelsResponse,
  FreeStudioSessionDetail,
} from '../components/freeStudio/types'

const zhNodes = {
  freeStudio: { cancel: '取消', submitting: '提交中…' },
}
const i18nZh = i18n.createInstance()
void i18nZh.use(initReactI18next).init({
  lng: 'zh',
  resources: { zh: { translation: zhNodes }, en: { translation: zhNodes } },
  interpolation: { escapeValue: false },
})

function makeModels(): FreeStudioModelsResponse {
  return {
    generation_models: ['gptfree-pool/gpt-image-2.6'],
    default_generation_model: 'gptfree-pool/gpt-image-2.6',
    model_labels: { 'gptfree-pool/gpt-image-2.6': 'Magpie / gpt-image-2.6' },
    provider_names: { magpie: 'Magpie' },
    model_capabilities: {
      'gptfree-pool/gpt-image-2.6': {
        known_profile: false,
        is_video: false,
        unsupported_model_tier: false,
        resolutions: [
          { value: '1k', label: '1K', aspects: ['1:1', '3:4', '16:9'] },
          { value: '2k', label: '2K', aspects: ['1:1', '3:4', '16:9'] },
        ],
        default_resolution: '2k',
        default_aspect: '1:1',
        allows_auto_aspect: true,
      },
    },
    gateway_statuses: [],
    gateway_health: [],
    gateway_ready: true,
    gateway_reason: '',
    fake: true,
  }
}

const capabilities: FreeStudioCapabilities = {
  fake: true,
  gateway_ready: true,
  gateway_reason: '',
  assistant_ready: true,
  assistant_model: 'auto/gemini-4-hydrogen',
  assistant_reason: '',
  online_gateways: [],
  operations: [
    { id: 'ai_upscale', label: 'AI 高清超分放大', available: false, kind: 'unsupported', status: 'unavailable', note: '未接入' },
  ],
  prompt_templates: [],
}

function baseNodes(): CanvasNode[] {
  return [
    {
      id: 'nd_char',
      kind: 'character',
      title: '主模特',
      x: 40,
      y: 40,
      width: 290,
      description: '亚洲女模特',
      prompt: '',
      usage: 'person',
      ref_id: 'ref_char',
      source_ref_id: null,
      width_px: 500,
      height_px: 700,
      model: '',
      output_size: '2k',
      aspect_ratio: '',
      count: 1,
      reference_strengths: { ...DEFAULT_REFERENCE_STRENGTHS },
      turn_id: null,
      image_id: null,
      metadata: {},
      image_url: null,
      source_image_url: null,
    },
    {
      id: 'nd_img',
      kind: 'image',
      title: '生成初稿',
      x: 460,
      y: 100,
      width: 290,
      description: '',
      prompt: '@主模特 手拿托特包站在 @咖啡厅',
      usage: 'general',
      ref_id: null,
      source_ref_id: null,
      width_px: 0,
      height_px: 0,
      model: 'gptfree-pool/gpt-image-2.6',
      output_size: '2k',
      aspect_ratio: '3:4',
      count: 1,
      reference_strengths: { ...DEFAULT_REFERENCE_STRENGTHS },
      turn_id: null,
      image_id: null,
      metadata: {},
      image_url: null,
      source_image_url: null,
    },
  ]
}

const edges: CanvasEdge[] = [
  { id: 'ed_1', source: 'nd_char', target: 'nd_img', usage: 'auto', label: '' },
]

function makeProject(): CanvasProject {
  return {
    id: 'cvs_1',
    title: '测试画布',
    session_id: 'fs_1',
    viewport: { x: 30, y: 40, zoom: 0.9 },
    nodes: baseNodes(),
    edges,
    session: null,
    created_at: '2026-12-03T00:00:00Z',
    updated_at: '2026-12-03T00:00:00Z',
  }
}

const sessionDetail: FreeStudioSessionDetail = {
  id: 'fs_1',
  title: '连衣裙灵感',
  created_at: '2026-12-03T00:00:00Z',
  updated_at: '2026-12-03T00:00:00Z',
  turns: [],
}

function preview(): CanvasNodePreview {
  return {
    node_id: 'nd_img',
    mode: 'edit',
    prompt: '@主模特 手拿托特包站在 @咖啡厅',
    effective_prompt: '[参考图控制]\n1. 人物参考（主模特）\n\n@主模特 手拿托特包',
    model: 'gptfree-pool/gpt-image-2.6',
    provider: 'magpie',
    output_size: '2k',
    aspect_ratio: '3:4',
    count: 1,
    references: [
      {
        ref_id: 'ref_char',
        name: '主模特',
        usage: 'person',
        width: 500,
        height: 700,
        size_bytes: 1,
        url: '/api/free-studio/references/ref_char/file',
      },
    ],
    reference_strengths: { ...DEFAULT_REFERENCE_STRENGTHS },
    gateway_ready: true,
    gateway_reason: '',
  }
}

function mockApi() {
  vi.spyOn(freeStudioApi, 'listCanvases').mockResolvedValue([
    {
      id: 'cvs_1',
      title: '测试画布',
      session_id: 'fs_1',
      node_count: 2,
      edge_count: 1,
      created_at: '2026-12-03T00:00:00Z',
      updated_at: '2026-12-03T00:00:00Z',
    },
  ])
  vi.spyOn(freeStudioApi, 'getCapabilities').mockResolvedValue(capabilities)
  vi.spyOn(freeStudioApi, 'getCanvas').mockResolvedValue(makeProject())
  vi.spyOn(freeStudioApi, 'saveCanvas').mockImplementation(async (_id, body) => ({
    ...makeProject(),
    viewport: body.viewport ?? { x: 30, y: 40, zoom: 0.9 },
    nodes: body.nodes,
    edges: body.edges,
  }))
  vi.spyOn(freeStudioApi, 'previewCanvasNode').mockResolvedValue(preview())
  vi.spyOn(freeStudioApi, 'generateCanvasNode').mockResolvedValue({
    canvas: { ...makeProject(), session: sessionDetail },
    session: sessionDetail,
    turn: {
      id: 'trn_9',
      prompt: '画布生成',
      effective_prompt: '',
      model: 'gptfree-pool/gpt-image-2.6',
      provider: 'magpie',
      mode: 'edit',
      output_size: '2k',
      aspect_ratio: '3:4',
      resolved_aspect_ratio: '3:4',
      target_pixels: null,
      count: 1,
      references: [],
      reference_strengths: { ...DEFAULT_REFERENCE_STRENGTHS },
      images: [],
      status: 'success',
      error: null,
      prompt_deleted: false,
      results_deleted: false,
      reply_context: null,
      created_at: '2026-12-03T00:00:00Z',
      updated_at: '2026-12-03T00:00:00Z',
    },
  })
  vi.spyOn(freeStudioApi, 'listHistoryImages').mockResolvedValue([])
  vi.spyOn(freeStudioApi, 'listReferences').mockResolvedValue([])
}

function renderCanvas() {
  const onNotice = vi.fn()
  const onSessionUpdated = vi.fn()
  const utils = render(
    <I18nextProvider i18n={i18nZh}>
      <FreeStudioNodeCanvas
        session={sessionDetail}
        modelsInfo={makeModels()}
        imageCount={0}
        onSessionUpdated={onSessionUpdated}
        onNotice={onNotice}
        onPreviewImage={() => {}}
      />
    </I18nextProvider>,
  )
  return { ...utils, onNotice, onSessionUpdated }
}

describe('FreeStudioNodeCanvas', () => {
  it('loads the saved canvas, renders node cards and supports confirmation-gated generation', async () => {
    mockApi()
    const { onSessionUpdated, onNotice } = renderCanvas()

    expect(await screen.findByTestId('canvas-node-nd_char')).toBeInTheDocument()
    expect(screen.getByTestId('canvas-node-nd_img')).toBeInTheDocument()

    fireEvent.click(screen.getAllByRole('button', { name: '确认出图' })[0])
    const modal = await screen.findByTestId('canvas-confirm-generate-modal')
    expect(within(modal).getByText(/确认画布节点出图参数/)).toBeInTheDocument()
    expect(within(modal).getByText(/2K · 3:4/)).toBeInTheDocument()

    fireEvent.click(within(modal).getByRole('button', { name: /确认参数并生图|确认生成/ }))
    await waitFor(() =>
      expect(freeStudioApi.generateCanvasNode).toHaveBeenCalledWith(
        'cvs_1',
        'nd_img',
        expect.objectContaining({ confirmed: true }),
      ),
    )
    expect(onSessionUpdated).toHaveBeenCalled()
    expect(onNotice).toHaveBeenCalledWith(expect.objectContaining({ type: 'success' }))
  })

  it('shows @mention suggestions for the selected node prompt', async () => {
    mockApi()
    renderCanvas()
    fireEvent.mouseDown(await screen.findByTestId('canvas-node-nd_img'))
    const promptInput = await screen.findByLabelText('节点提示词')
    fireEvent.change(promptInput, { target: { value: '@主模', selectionStart: 3 } })
    const autocomplete = await screen.findByTestId('mention-autocomplete')
    expect(within(autocomplete).getByText('@主模特')).toBeInTheDocument()
  })

  it('saves the workspace and exposes history + capability boundaries', async () => {
    mockApi()
    const { onNotice } = renderCanvas()
    await screen.findByTestId('canvas-node-nd_img')

    fireEvent.click(screen.getByRole('button', { name: '保存画布' }))
    await waitFor(() => expect(freeStudioApi.saveCanvas).toHaveBeenCalled())
    expect(onNotice).toHaveBeenCalledWith(
      expect.objectContaining({ text: expect.stringContaining('已保存') }),
    )

    fireEvent.click(screen.getByRole('button', { name: '历史与参考库' }))
    expect(await screen.findByTestId('canvas-history-drawer')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '能力说明' }))
    const caps = await screen.findByTestId('canvas-capabilities-modal')
    expect(within(caps).getByText('AI 高清超分放大')).toBeInTheDocument()
    expect(within(caps).getByText('当前未具备')).toBeInTheDocument()
  })

  it('applies a local crop edit from the inspector source-image editor', async () => {
    mockApi()
    const editSpy = vi.spyOn(freeStudioApi, 'editCrop').mockResolvedValue({
      asset: {
        ref_id: 'ref_cropped',
        name: 'crop.png',
        usage: 'person',
        width: 120,
        height: 90,
        size_bytes: 10,
        url: '/api/free-studio/references/ref_cropped/file',
      },
      source_ref_id: 'ref_char',
      operation: 'crop',
      note: '裁剪完成',
    })
    const { onNotice } = renderCanvas()
    fireEvent.mouseDown(await screen.findByTestId('canvas-node-nd_char'))

    const inspector = await screen.findByTestId('canvas-node-inspector')
    fireEvent.click(within(inspector).getByRole('button', { name: '编辑源图' }))
    const modal = await screen.findByTestId('canvas-image-edit-modal')
    expect(within(modal).getByText(/源图编辑工作台/)).toBeInTheDocument()

    fireEvent.click(within(modal).getByRole('button', { name: '应用裁剪' }))
    await waitFor(() => expect(editSpy).toHaveBeenCalled())
    expect(onNotice).toHaveBeenCalledWith(expect.objectContaining({ type: 'success' }))
  })
})
