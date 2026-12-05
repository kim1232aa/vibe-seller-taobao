import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react'
import type { ReactElement } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import i18n from 'i18next'
import { initReactI18next, I18nextProvider } from 'react-i18next'
import zhWorkbenches from '../i18n/locales/zh/seller-workbenches.json'
import enWorkbenches from '../i18n/locales/en/seller-workbenches.json'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enTranslation from '../i18n/locales/en/translation.json'
import { FreeStudioWorkbench } from '../components/freeStudio'
import { freeStudioApi } from '../components/freeStudio/freeStudioApi'
import { DEFAULT_REFERENCE_STRENGTHS } from '../components/freeStudio/referenceControl'
import type {
  FreeStudioModelsResponse,
  FreeStudioSessionDetail,
  FreeStudioTurn,
  ReferenceAsset,
} from '../components/freeStudio/types'

// The suite's shared setup pins a saved English preference, while these
// specs assert the Chinese copy; a local zh instance keeps that deterministic.
const testI18n = i18n.createInstance()
void testI18n.use(initReactI18next).init({
  lng: 'zh',
  fallbackLng: 'zh',
  resources: {
    zh: { translation: { ...zhTranslation, ...zhWorkbenches } },
    en: { translation: { ...enTranslation, ...enWorkbenches } },
  },
  interpolation: { escapeValue: false },
})

function render(ui: ReactElement) {
  return rtlRender(<I18nextProvider i18n={testI18n}>{ui}</I18nextProvider>)
}

function makeModels(overrides: Partial<FreeStudioModelsResponse> = {}): FreeStudioModelsResponse {
  return {
    generation_models: [
      'gptfree-pool/gpt-image-2.6',
      'doubao-seedream-4-5',
      'doubao-seedance-2-fast',
    ],
    default_generation_model: 'gptfree-pool/gpt-image-2.6',
    model_labels: {
      'gptfree-pool/gpt-image-2.6': 'Magpie / gpt-image-2.6',
      'doubao-seedream-4-5': 'Magpie / doubao-seedream-4-5',
      'doubao-seedance-2-fast': 'Magpie / doubao-seedance-2-fast',
    },
    provider_names: { magpie: 'Magpie' },
    model_capabilities: {
      'gptfree-pool/gpt-image-2.6': {
        known_profile: false,
        is_video: false,
        unsupported_model_tier: false,
        resolutions: [
          { value: '1k', label: '1K', aspects: ['1:1', '3:4', '16:9'] },
          { value: '2k', label: '2K', aspects: ['1:1', '3:4', '16:9'] },
          { value: '4k', label: '4K', aspects: ['1:1', '3:4', '16:9'] },
        ],
        default_resolution: '2k',
        default_aspect: '1:1',
        allows_auto_aspect: true,
      },
      'doubao-seedream-4-5': {
        known_profile: true,
        is_video: false,
        unsupported_model_tier: false,
        resolutions: [
          { value: '2k', label: '2K', aspects: ['1:1', '3:4', '16:9'] },
          { value: '4k', label: '4K', aspects: ['1:1', '16:9'] },
        ],
        default_resolution: '2k',
        default_aspect: '1:1',
        allows_auto_aspect: false,
      },
      'doubao-seedance-2-fast': {
        known_profile: true,
        is_video: true,
        unsupported_model_tier: false,
        resolutions: [],
        default_resolution: '',
        default_aspect: '',
        allows_auto_aspect: false,
      },
    },
    gateway_statuses: [],
    gateway_health: [],
    gateway_ready: true,
    gateway_reason: '',
    fake: true,
    ...overrides,
  }
}

function makeRef(overrides: Partial<ReferenceAsset> = {}): ReferenceAsset {
  return {
    ref_id: 'ref_1',
    name: 'model.png',
    usage: 'general',
    width: 600,
    height: 800,
    size_bytes: 12000,
    url: '/api/free-studio/references/ref_1/file',
    ...overrides,
  }
}

function makeTurn(overrides: Partial<FreeStudioTurn> = {}): FreeStudioTurn {
  return {
    id: 'trn_1',
    prompt: '极简电商连衣裙海报',
    effective_prompt: '极简电商连衣裙海报',
    model: 'gptfree-pool/gpt-image-2.6',
    provider: 'magpie',
    mode: 'generate',
    output_size: '2k',
    aspect_ratio: '3:4',
    resolved_aspect_ratio: '3:4',
    target_pixels: null,
    count: 2,
    references: [],
    reference_strengths: { ...DEFAULT_REFERENCE_STRENGTHS },
    images: [
      {
        id: 'img_1',
        index: 0,
        status: 'success',
        image_url: '/api/free-studio/images/fs_1/trn_1/img_1',
        download_url: '/api/free-studio/images/fs_1/trn_1/img_1?download=1',
        width: 768,
        height: 1024,
        size_bytes: 4096,
        error: null,
      },
      {
        id: 'img_2',
        index: 1,
        status: 'error',
        image_url: null,
        download_url: null,
        width: 0,
        height: 0,
        size_bytes: 0,
        error: '模拟网关超时',
      },
    ],
    status: 'error',
    error: '其中 1 张未成功生成',
    prompt_deleted: false,
    results_deleted: false,
    reply_context: null,
    created_at: '2026-12-03T06:00:00Z',
    updated_at: '2026-12-03T06:00:00Z',
    ...overrides,
  }
}

function makeSession(overrides: Partial<FreeStudioSessionDetail> = {}): FreeStudioSessionDetail {
  return {
    id: 'fs_1',
    title: '连衣裙灵感',
    created_at: '2026-12-03T06:00:00Z',
    updated_at: '2026-12-03T06:00:00Z',
    turns: [makeTurn()],
    ...overrides,
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('FreeStudioWorkbench', () => {
  it('shows unconfigured gateway warning and blocks submission when gateway not ready', async () => {
    vi.spyOn(freeStudioApi, 'getModels').mockResolvedValue(
      makeModels({
        gateway_ready: false,
        gateway_reason: '未配置生图网关凭据，请先在设置中配置后再试',
        fake: false,
      }),
    )
    vi.spyOn(freeStudioApi, 'listSessions').mockResolvedValue([])

    render(<FreeStudioWorkbench />)

    expect(await screen.findByText(/未配置生图网关凭据/)).toBeInTheDocument()
    const submitBtn = screen.getByRole('button', { name: /开始生图/ })
    expect(submitBtn).toBeDisabled()
  })

  it('filters illegal 1K/4K and aspect ratio options for Seedream 4.5', async () => {
    vi.spyOn(freeStudioApi, 'getModels').mockResolvedValue(makeModels())
    vi.spyOn(freeStudioApi, 'listSessions').mockResolvedValue([])

    render(<FreeStudioWorkbench />)
    const modelSelect = await screen.findByLabelText('生图模型')
    fireEvent.change(modelSelect, { target: { value: 'doubao-seedream-4-5' } })

    const btn1k = screen.getByRole('button', { name: '1K' })
    const btn2k = screen.getByRole('button', { name: '2K' })
    const btn4k = screen.getByRole('button', { name: '4K' })
    expect(btn1k).toBeDisabled()
    expect(btn2k).not.toBeDisabled()
    expect(btn4k).not.toBeDisabled()

    fireEvent.click(btn4k)
    const aspectSelect = screen.getByLabelText('画面比例') as HTMLSelectElement
    const opt34 = within(aspectSelect).getByRole('option', { name: /3:4/ }) as HTMLOptionElement
    const opt169 = within(aspectSelect).getByRole('option', { name: /16:9/ }) as HTMLOptionElement
    expect(opt34.disabled).toBe(true)
    expect(opt169.disabled).toBe(false)
  })

  it('saves, selects, updates and deletes user prompts alongside read-only built-ins', async () => {
    const builtin = {
      id: 'tpl_test', title: '内置背景', category: '棚拍',
      source: 'builtin', prompt: '白色背景', created_at: null, updated_at: null,
    }
    const saved = {
      id: 'prompt_demo', title: '我的光线', category: '', source: 'user',
      prompt: '柔和自然光', created_at: '2026-12-03T06:00:00Z',
      updated_at: '2026-12-03T06:00:00Z',
    }
    vi.stubGlobal('fetch', async (path: string, request: RequestInit) => {
      if (path === '/api/free-studio/prompts' && !request.method) {
        return Response.json([builtin])
      }
      if (path === '/api/free-studio/prompts' && request.method === 'POST') {
        expect(JSON.parse(String(request.body))).toMatchObject({
          title: '我的光线', prompt: '柔和自然光',
        })
        return Response.json(saved, { status: 201 })
      }
      if (path === '/api/free-studio/prompts/prompt_demo' && request.method === 'PUT') {
        expect(JSON.parse(String(request.body))).toMatchObject({
          title: '我的冷光', prompt: '柔和冷光',
        })
        return Response.json({ ...saved, title: '我的冷光', prompt: '柔和冷光' })
      }
      if (path === '/api/free-studio/prompts/prompt_demo' && request.method === 'DELETE') {
        return Response.json({ ok: true })
      }
      throw new Error(`Unexpected ${request.method} ${path}`)
    })
    vi.spyOn(freeStudioApi, 'getModels').mockResolvedValue(makeModels())
    vi.spyOn(freeStudioApi, 'listSessions').mockResolvedValue([])
    const session = makeSession({ turns: [makeTurn({ prompt: '柔和冷光' })] })
    const generate = vi.spyOn(freeStudioApi, 'createTurn').mockResolvedValue({
      session, turn: session.turns[0],
    })
    render(<FreeStudioWorkbench />)

    const picker = screen.getByLabelText('提示词库')
    const textarea = screen.getByPlaceholderText(/输入你想要生成的画面描述/)
    await within(picker).findByRole('option', { name: '内置背景' })
    fireEvent.change(picker, { target: { value: 'tpl_test' } })
    expect(textarea).toHaveValue('白色背景')
    expect(screen.queryByRole('button', { name: '删除提示词' })).not.toBeInTheDocument()

    fireEvent.change(textarea, { target: { value: '柔和自然光' } })
    fireEvent.click(screen.getByRole('button', { name: '保存到提示词库' }))
    fireEvent.change(screen.getByLabelText('提示词名称'), { target: { value: '我的光线' } })
    fireEvent.click(screen.getByRole('button', { name: '保存提示词' }))
    expect(await within(picker).findByRole('option', { name: '我的光线' })).toBeVisible()

    fireEvent.change(picker, { target: { value: 'tpl_test' } })
    fireEvent.change(picker, { target: { value: 'prompt_demo' } })
    expect(textarea).toHaveValue('柔和自然光')
    fireEvent.change(textarea, { target: { value: '柔和冷光' } })
    fireEvent.click(screen.getByRole('button', { name: '更新所选提示词' }))
    fireEvent.change(screen.getByLabelText('提示词名称'), { target: { value: '我的冷光' } })
    fireEvent.click(screen.getByRole('button', { name: '保存提示词' }))
    expect(await within(picker).findByRole('option', { name: '我的冷光' })).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: /开始生图/ }))
    await waitFor(() => expect(generate).toHaveBeenCalledWith(expect.objectContaining({
      prompt_template_id: 'prompt_demo',
    })))
    await waitFor(() => expect(textarea).toHaveValue(''))
    fireEvent.change(picker, { target: { value: 'prompt_demo' } })
    fireEvent.change(textarea, { target: { value: '临时调整光线' } })
    fireEvent.click(screen.getByRole('button', { name: /开始生图/ }))
    await waitFor(() => expect(generate).toHaveBeenLastCalledWith(expect.objectContaining({
      prompt: '临时调整光线',
    })))
    expect(generate.mock.lastCall?.[0]).not.toHaveProperty('prompt_template_id')
    await waitFor(() => expect(textarea).toHaveValue(''))

    fireEvent.change(picker, { target: { value: 'prompt_demo' } })
    fireEvent.click(screen.getByRole('button', { name: '删除提示词' }))
    fireEvent.click(screen.getByRole('button', { name: '确认删除提示词' }))
    await waitFor(() => expect(within(picker).queryByRole('option', {
      name: '我的冷光',
    })).not.toBeInTheDocument())
    expect(textarea).toHaveValue('柔和冷光')
  })

  it('supports session CRUD, reuse config, single-image retry, and reference sliders', async () => {
    const initialSession = makeSession()
    const retriedSession = makeSession({
      turns: [
        makeTurn({
          status: 'success',
          error: null,
          images: [
            makeTurn().images[0],
            {
              id: 'img_2_ok',
              index: 1,
              status: 'success',
              image_url: '/api/free-studio/images/fs_1/trn_1/img_2_ok',
              download_url: '/api/free-studio/images/fs_1/trn_1/img_2_ok?download=1',
              width: 768,
              height: 1024,
              size_bytes: 5120,
              error: null,
            },
          ],
        }),
      ],
    })
    const uploadedRef = makeRef({ ref_id: 'ref_up', name: 'dress.png' })

    vi.spyOn(freeStudioApi, 'getModels').mockResolvedValue(makeModels())
    vi.spyOn(freeStudioApi, 'listSessions').mockResolvedValue([
      {
        id: 'fs_1',
        title: '连衣裙灵感',
        turn_count: 1,
        active_count: 0,
        created_at: '2026-12-03T06:00:00Z',
        updated_at: '2026-12-03T06:00:00Z',
      },
    ])
    vi.spyOn(freeStudioApi, 'getSession').mockResolvedValue(initialSession)
    const retrySpy = vi.spyOn(freeStudioApi, 'retryImage').mockResolvedValue({
      session: retriedSession,
      turn: retriedSession.turns[0],
    })
    const renameSpy = vi
      .spyOn(freeStudioApi, 'renameSession')
      .mockResolvedValue(makeSession({ title: '春季连衣裙专场' }))
    vi.spyOn(freeStudioApi, 'uploadReferences').mockResolvedValue([uploadedRef])
    const createTurnSpy = vi.spyOn(freeStudioApi, 'createTurn').mockResolvedValue({
      session: retriedSession,
      turn: retriedSession.turns[0],
    })
    const deleteTurnSpy = vi.spyOn(freeStudioApi, 'deleteTurn').mockResolvedValue(
      makeSession({ turns: [] }),
    )

    render(<FreeStudioWorkbench />)

    // Loaded initial session turn
    expect(await screen.findByText('极简电商连衣裙海报')).toBeInTheDocument()

    // Single-image retry on failed image
    fireEvent.click(screen.getByRole('button', { name: '单张重试' }))
    await waitFor(() => expect(retrySpy).toHaveBeenCalledWith('fs_1', 'trn_1', 'img_2'))

    // Reuse turn config restores prompt and count=2 into composer
    fireEvent.click(screen.getByRole('button', { name: '复用这条提示词配置' }))
    const textarea = screen.getByPlaceholderText(/输入你想要生成的画面描述/) as HTMLTextAreaElement
    expect(textarea.value).toBe('极简电商连衣裙海报')
    expect((screen.getByLabelText('生成张数') as HTMLSelectElement).value).toBe('2')

    // Upload reference image -> switches to edit mode and renders 6-category panel + sliders
    const fileInput = document.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File([new Uint8Array([1, 2, 3])], 'dress.png', { type: 'image/png' })
    fireEvent.change(fileInput, { target: { files: [file] } })

    expect(await screen.findByTestId('reference-control-panel')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('设置参考图 1 用途'), {
      target: { value: 'product' },
    })
    fireEvent.change(screen.getByLabelText('产品一致性'), {
      target: { value: '95' },
    })

    // Submit edit turn
    fireEvent.change(screen.getByPlaceholderText(/描述你希望如何基于参考图修改/), {
      target: { value: '更换为咖啡馆自然光背景' },
    })
    fireEvent.click(screen.getByRole('button', { name: /开始图生图/ }))
    await waitFor(() => expect(createTurnSpy).toHaveBeenCalled())
    expect(createTurnSpy.mock.calls[0][0]).toMatchObject({
      mode: 'edit',
      prompt: '更换为咖啡馆自然光背景',
      references: [{ ref_id: 'ref_up', usage: 'product', name: 'dress.png' }],
      reference_strengths: expect.objectContaining({ product: 95 }),
    })

    // Rename session
    fireEvent.click(screen.getByRole('button', { name: '重命名会话 连衣裙灵感' }))
    fireEvent.change(screen.getByLabelText('编辑会话名称'), {
      target: { value: '春季连衣裙专场' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(renameSpy).toHaveBeenCalledWith('fs_1', '春季连衣裙专场'))

    // Delete single turn via confirm modal
    fireEvent.click(screen.getByRole('button', { name: '删除本轮' }))
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))
    await waitFor(() => expect(deleteTurnSpy).toHaveBeenCalledWith('fs_1', 'trn_1', 'all'))
  })

  it('supports canvas view, single-image regenerate on success card, use-as-reference, instruction preview, and clear all', async () => {
    const session = makeSession({
      turns: [
        makeTurn({
          status: 'success',
          error: null,
          images: [
            {
              id: 'img_ok_1',
              index: 0,
              status: 'success',
              image_url: '/api/free-studio/images/fs_1/trn_1/img_ok_1',
              download_url: '/api/free-studio/images/fs_1/trn_1/img_ok_1?download=1',
              width: 768,
              height: 1024,
              size_bytes: 2048,
              error: null,
            },
          ],
        }),
      ],
    })

    vi.spyOn(freeStudioApi, 'getModels').mockResolvedValue(makeModels())
    vi.spyOn(freeStudioApi, 'listSessions').mockResolvedValue([
      {
        id: 'fs_1',
        title: '连衣裙灵感',
        turn_count: 1,
        active_count: 0,
        created_at: '2026-12-03T06:00:00Z',
        updated_at: '2026-12-03T06:00:00Z',
      },
    ])
    vi.spyOn(freeStudioApi, 'getSession').mockResolvedValue(session)
    const retrySpy = vi.spyOn(freeStudioApi, 'retryImage').mockResolvedValue({
      session,
      turn: session.turns[0],
    })
    const fromImgSpy = vi
      .spyOn(freeStudioApi, 'createReferenceFromImage')
      .mockResolvedValue(makeRef({ ref_id: 'ref_from_ok', name: 'img_ok_1.png' }))
    const clearSpy = vi
      .spyOn(freeStudioApi, 'clearSessions')
      .mockResolvedValue({ ok: true, removed: 1 })

    render(<FreeStudioWorkbench />)
    expect(await screen.findByText('极简电商连衣裙海报')).toBeInTheDocument()

    // Single-image regenerate on succeeded image card
    fireEvent.click(screen.getByRole('button', { name: '单张重新生成' }))
    await waitFor(() => expect(retrySpy).toHaveBeenCalledWith('fs_1', 'trn_1', 'img_ok_1'))

    // Use generated image as reference -> preview reference instruction
    fireEvent.click(screen.getByRole('button', { name: '作参考' }))
    await waitFor(() =>
      expect(fromImgSpy).toHaveBeenCalledWith({
        session_id: 'fs_1',
        turn_id: 'trn_1',
        image_id: 'img_ok_1',
        usage: 'general',
      }),
    )
    fireEvent.click(screen.getByRole('button', { name: '预览参考指令' }))
    expect(await screen.findByTestId('reference-instruction-preview')).toHaveTextContent(
      '[参考图控制]',
    )

    // Switch to canvas view
    fireEvent.click(screen.getByRole('button', { name: '画布视图' }))
    expect(await screen.findByText('共 1 张成图')).toBeInTheDocument()

    // Clear all sessions via confirm modal
    fireEvent.click(screen.getByRole('button', { name: '清空' }))
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }))
    await waitFor(() => expect(clearSpy).toHaveBeenCalled())
  })
})
