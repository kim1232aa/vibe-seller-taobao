import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import enTranslation from '../i18n/locales/en/translation.json'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { ImageRequestCard } from '../components/conversation/ImageRequestCard'
import { loadTaskById, type LoadTaskDeps } from '../handlers/loadTaskById'
import { bootApp } from '../test/appHarness'
import type { ImageModelOption } from '../types'

vi.mock('../lib/telemetry', () => ({
  sendEvent: vi.fn(),
  lengthBucket: () => 'small',
  ageBucket: () => 'new',
  registerUserHash: vi.fn(),
  unregisterUserHash: vi.fn(),
  apiRouteShape: (p: string) => p,
}))

const testI18n = i18n.createInstance()
testI18n.use(initReactI18next).init({
  resources: {
    en: { translation: enTranslation },
    zh: { translation: zhTranslation },
  },
  lng: 'en',
  fallbackLng: 'en',
  interpolation: { escapeValue: false },
})

const KIE_MODELS: ImageModelOption[] = [
  {
    id: 'nano-banana-pro-2k',
    provider: 'Google',
    label: 'Nano Banana Pro · 2K',
    usd: 0.09,
    cny: 0.65,
    default: true,
    aspect_ratios: ['1:1', '3:4', '4:3', '16:9'],
    supports_references: true,
    max_references: 14,
  },
  {
    id: 'grok-imagine-2',
    provider: 'xAI',
    label: 'Grok Imagine Image 2.0',
    usd: 0.02,
    cny: 0.14,
    aspect_ratios: ['1:1', '2:3', '3:2', '16:9', '9:16'],
    supports_references: true,
    max_references: 14,
  },
  {
    id: 'ideogram-v3-remix-turbo',
    provider: 'Ideogram',
    label: 'Ideogram V3 Remix · Turbo',
    usd: 0.0175,
    cny: 0.13,
    aspect_ratios: ['1:1', '3:4', '4:3', '9:16', '16:9'],
    supports_references: true,
    max_references: 1,
  },
  {
    id: 'text-only-preview',
    provider: 'Acme',
    label: 'Text Only Model',
    usd: 0.01,
    cny: 0.07,
    aspect_ratios: ['1:1', '3:4'],
    supports_references: false,
    max_references: 0,
  },
]

const MAGPIE_MODELS: ImageModelOption[] = [
  {
    id: 'auto/MiniMax-Image',
    provider: 'Magpie',
    label: 'auto/MiniMax-Image',
    usd: 0,
    cny: 0,
    default: true,
    aspect_ratios: ['1:1', '3:4', '4:3', '2:3', '3:2', '9:16', '16:9'],
    supports_references: true,
    max_references: 14,
  },
  {
    id: 'gptfree-pool/gpt-image-2.6',
    provider: 'Magpie',
    label: 'gptfree-pool/gpt-image-2.6',
    usd: 0,
    cny: 0,
    aspect_ratios: ['1:1', '3:4', '4:3', '2:3', '3:2', '9:16', '16:9'],
    supports_references: true,
    max_references: 14,
  },
]

function renderCard(
  overrides: Partial<React.ComponentProps<typeof ImageRequestCard>> = {},
) {
  const onDecision = vi.fn()
  const utils = render(
    <I18nextProvider i18n={testI18n}>
      <ImageRequestCard
        taskId="task-1"
        requestId="req-1"
        prompt="studio product photo"
        model="nano-banana-pro-2k"
        models={KIE_MODELS}
        referenceImages={[]}
        provider="kie"
        onDecision={onDecision}
        {...overrides}
      />
    </I18nextProvider>,
  )
  return { ...utils, onDecision }
}

describe('ImageRequestCard aspect ratio & capability controls', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('renders ratio options strictly from selected model aspect_ratios and defaults to first when omitted', () => {
    const { onDecision } = renderCard({
      model: 'grok-imagine-2',
      models: KIE_MODELS,
      aspectRatio: undefined,
    })

    const group = screen.getByTestId('image-ratio-options')
    const rendered = within(group)
      .getAllByRole('radio')
      .map(el => el.getAttribute('data-ratio'))
    expect(rendered).toEqual(['1:1', '2:3', '3:2', '16:9', '9:16'])
    expect(screen.queryByTestId('image-ratio-option-auto')).toBeNull()
    expect(screen.queryByTestId('image-ratio-option-3:4')).toBeNull()
    expect(screen.getByTestId('image-ratio-option-1:1')).toHaveAttribute(
      'aria-checked',
      'true',
    )

    fireEvent.click(screen.getByTestId('image-ratio-option-2:3'))
    fireEvent.click(screen.getByTestId('image-confirm-btn'))

    expect(onDecision).toHaveBeenCalledWith(
      'req-1',
      'confirm',
      'studio product photo',
      'grok-imagine-2',
      [],
      '2:3',
      'kie',
    )
  })

  it('defaults to proposed aspectRatio and passes selected ratio + provider on confirm', () => {
    const { onDecision } = renderCard({
      model: 'auto/MiniMax-Image',
      models: MAGPIE_MODELS,
      provider: 'magpie',
      aspectRatio: '3:4',
    })
    expect(screen.getByTestId('image-ratio-option-3:4')).toHaveAttribute(
      'aria-checked',
      'true',
    )
    fireEvent.click(screen.getByTestId('image-ratio-option-16:9'))
    fireEvent.click(screen.getByTestId('image-confirm-btn'))
    expect(onDecision).toHaveBeenCalledWith(
      'req-1',
      'confirm',
      'studio product photo',
      'auto/MiniMax-Image',
      [],
      '16:9',
      'magpie',
    )
  })

  it('also sends selected aspect_ratio and provider on cancel', () => {
    const { onDecision } = renderCard({
      requestId: 'req-2',
      model: 'auto/MiniMax-Image',
      models: MAGPIE_MODELS,
      provider: 'magpie',
      aspectRatio: '3:4',
    })
    fireEvent.click(screen.getByTestId('image-cancel-btn'))
    expect(onDecision).toHaveBeenCalledWith(
      'req-2',
      'cancel',
      'studio product photo',
      'auto/MiniMax-Image',
      [],
      '3:4',
      'magpie',
    )
  })

  it('disables confirm and explains when model aspect_ratios excludes the current ratio', () => {
    renderCard({
      model: 'nano-banana-pro-2k',
      models: KIE_MODELS,
      aspectRatio: '3:4',
    })
    expect(screen.getByTestId('image-confirm-btn')).not.toBeDisabled()

    // Switch to grok-imagine-2 (does not support 3:4)
    fireEvent.click(screen.getByTestId('image-model-select'))
    const menu = screen.getByTestId('image-model-menu')
    fireEvent.mouseEnter(within(menu).getByTestId('image-provider-xAI'))
    fireEvent.click(
      within(screen.getByTestId('image-model-submenu')).getAllByRole('button')[0],
    )

    expect(screen.getByTestId('image-confirm-btn')).toBeDisabled()
    const alert = screen.getByTestId('image-ratio-unsupported')
    expect(alert.textContent).toContain('3:4')

    // Picking a supported ratio re-enables confirm
    fireEvent.click(screen.getByTestId('image-ratio-option-1:1'))
    expect(screen.queryByTestId('image-ratio-unsupported')).toBeNull()
    expect(screen.getByTestId('image-confirm-btn')).not.toBeDisabled()
  })

  it('disables confirm when magpie card receives unsupported ratio like 21:9', () => {
    renderCard({
      model: 'auto/MiniMax-Image',
      models: MAGPIE_MODELS,
      provider: 'magpie',
      aspectRatio: '21:9',
    })
    expect(screen.getByTestId('image-confirm-btn')).toBeDisabled()
    expect(screen.getByTestId('image-ratio-unsupported').textContent).toContain(
      '21:9',
    )
  })

  it('warns explicitly when selected model discards references (supports_references=false or max_references=0)', () => {
    renderCard({
      model: 'text-only-preview',
      models: KIE_MODELS,
      aspectRatio: '3:4',
      referenceImages: ['uploads/a.png', 'uploads/b.png'],
    })

    const warning = screen.getByTestId('image-refs-dropped-warning')
    expect(warning.textContent).toContain('2')
    expect(warning.textContent).toMatch(/discarded|text-to-image/i)
    // Pure text-to-image model hides upload dropzone so it doesn't masquerade as i2i
    expect(screen.queryByTestId('image-ref-dropzone')).toBeNull()
  })

  it('warns explicitly when selected model has max_references=0 even if supports_references is omitted', () => {
    renderCard({
      model: 'zero-refs-model',
      models: [
        {
          id: 'zero-refs-model',
          provider: 'Acme',
          label: 'Zero Refs Model',
          usd: 0.01,
          cny: 0.07,
          aspect_ratios: ['1:1', '3:4'],
          max_references: 0,
        },
      ],
      aspectRatio: '3:4',
      referenceImages: ['uploads/a.png'],
    })

    const warning = screen.getByTestId('image-refs-dropped-warning')
    expect(warning.textContent).toContain('1')
    expect(screen.queryByTestId('image-ref-dropzone')).toBeNull()
  })

  it('warns when reference count exceeds max_references (only first N kept)', () => {
    renderCard({
      model: 'ideogram-v3-remix-turbo',
      models: KIE_MODELS,
      aspectRatio: '3:4',
      referenceImages: ['uploads/a.png', 'uploads/b.png'],
    })

    const warning = screen.getByTestId('image-refs-truncated-warning')
    expect(warning.textContent).toContain('1')
    expect(warning.textContent).toContain('2')
  })

  it('recovers aspect_ratio and provider from /image/pending in loadTaskById', async () => {
    const seqRef = { current: 1 }
    const setConversationItems = vi.fn()
    const deps = {
      api: {
        get: vi.fn(async (url: string) => {
          if (url.endsWith('/image/pending')) {
            return {
              pending: true,
              request_id: 'req-pend',
              prompt: 'pending 3:4 main image',
              model: 'auto/MiniMax-Image',
              models: MAGPIE_MODELS,
              reference_images: ['uploads/src.png'],
              aspect_ratio: '3:4',
              provider: 'magpie',
              kind: 'main',
            }
          }
          if (url.endsWith('/questions/pending')) return { pending: false }
          if (url.endsWith('/messages') || url.endsWith('/steps')) return []
          return { id: 'T-pend', todos: null }
        }),
      },
      seqRef,
      setSelectedTask: vi.fn(),
      setLogs: vi.fn(),
      setScreenshots: vi.fn(),
      setAgentMessages: vi.fn(),
      setTodoItems: vi.fn(),
      setSelectedAnswers: vi.fn(),
      setOtherInputs: vi.fn(),
      setShowOtherInput: vi.fn(),
      setChatInput: vi.fn(),
      setChatAttachments: vi.fn(),
      setPendingQuestions: vi.fn(),
      setConversationItems,
      setSteps: vi.fn(),
    } as unknown as LoadTaskDeps

    await loadTaskById('T-pend', deps)

    const items = setConversationItems.mock.calls.at(-1)![0] as Array<{
      type: string
      imageRequest?: { aspectRatio?: string; provider?: string }
    }>
    const card = items.find(it => it.type === 'image_request')
    expect(card?.imageRequest?.aspectRatio).toBe('3:4')
    expect(card?.imageRequest?.provider).toBe('magpie')
  })

  it('wires SSE image_request -> ImageRequestCard -> POST /image/confirm payload end-to-end in App', async () => {
    window.history.pushState({}, '', '/tasks/task-1')
    const { emit, fetchMock } = await bootApp({
      guideSeen: true,
      task: { id: 'task-1', status: 'running' },
      route: (url) => {
        if (url === '/api/tasks/task-1/image/confirm') return { ok: true }
        return undefined
      },
    })

    emit({
      type: 'image_request',
      task_id: 'task-1',
      request_id: 'req-sse',
      prompt: 'generate 3:4 image',
      model: 'auto/MiniMax-Image',
      models: MAGPIE_MODELS,
      reference_images: [],
      aspect_ratio: '3:4',
      provider: 'magpie',
      kind: 'main',
    })

    const ratio34 = await screen.findByTestId('image-ratio-option-3:4')
    expect(ratio34).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(screen.getByTestId('image-ratio-option-4:3'))
    fireEvent.click(screen.getByTestId('image-confirm-btn'))

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u) === '/api/tasks/task-1/image/confirm' &&
          init?.method === 'POST',
      )
      expect(post).toBeTruthy()
      const body = JSON.parse(String(post![1]?.body))
      expect(body).toEqual({
        request_id: 'req-sse',
        action: 'confirm',
        prompt: 'generate 3:4 image',
        model: 'auto/MiniMax-Image',
        added_references: [],
        aspect_ratio: '4:3',
        provider: 'magpie',
      })
    })
  })

  it('wires SSE image_request -> ImageRequestCard cancel -> POST /image/confirm with aspect_ratio and provider', async () => {
    window.history.pushState({}, '', '/tasks/task-1')
    const { emit, fetchMock } = await bootApp({
      guideSeen: true,
      task: { id: 'task-1', status: 'running' },
      route: (url) => {
        if (url === '/api/tasks/task-1/image/confirm') return { ok: true }
        return undefined
      },
    })

    emit({
      type: 'image_request',
      task_id: 'task-1',
      request_id: 'req-sse-cancel',
      prompt: 'cancel me',
      model: 'auto/MiniMax-Image',
      models: MAGPIE_MODELS,
      reference_images: [],
      aspect_ratio: '3:4',
      provider: 'magpie',
    })

    await screen.findByTestId('image-ratio-option-3:4')
    fireEvent.click(screen.getByTestId('image-ratio-option-9:16'))
    fireEvent.click(screen.getByTestId('image-cancel-btn'))

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u) === '/api/tasks/task-1/image/confirm' &&
          init?.method === 'POST',
      )
      expect(post).toBeTruthy()
      const body = JSON.parse(String(post![1]?.body))
      expect(body).toEqual({
        request_id: 'req-sse-cancel',
        action: 'cancel',
        prompt: 'cancel me',
        model: 'auto/MiniMax-Image',
        added_references: [],
        aspect_ratio: '9:16',
        provider: 'magpie',
      })
    })
  })

  it('wires recovered /image/pending aspect_ratio -> ImageRequestCard -> POST /image/confirm in App', async () => {
    window.history.pushState({}, '', '/tasks/task-1')
    const { fetchMock } = await bootApp({
      guideSeen: true,
      task: { id: 'task-1', status: 'running' },
      route: (url) => {
        if (url === '/api/tasks/task-1/image/pending') {
          return {
            pending: true,
            request_id: 'req-rec',
            prompt: 'recovered prompt',
            model: 'auto/MiniMax-Image',
            models: MAGPIE_MODELS,
            reference_images: [],
            aspect_ratio: '3:4',
            provider: 'magpie',
          }
        }
        if (url === '/api/tasks/task-1/image/confirm') return { ok: true }
        return undefined
      },
    })

    const ratio34 = await screen.findByTestId('image-ratio-option-3:4')
    expect(ratio34).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(screen.getByTestId('image-confirm-btn'))

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([u, init]) =>
          String(u) === '/api/tasks/task-1/image/confirm' &&
          init?.method === 'POST',
      )
      expect(post).toBeTruthy()
      const body = JSON.parse(String(post![1]?.body))
      expect(body.aspect_ratio).toBe('3:4')
      expect(body.provider).toBe('magpie')
    })
  })
})
