import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18next from 'i18next'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import enTranslation from '../i18n/locales/en/translation.json'
import zhTranslation from '../i18n/locales/zh/translation.json'
import enWorkbenches from '../i18n/locales/en/seller-workbenches.json'
import zhWorkbenches from '../i18n/locales/zh/seller-workbenches.json'
import { BatchProductionPanel } from '../components/videoStudio/BatchProductionPanel'
import { SynthesisDraftPanel } from '../components/videoStudio/SynthesisDraftPanel'
import { VideoApiPanel } from '../components/settings/VideoApiPanel'
import { videoStudioApi } from '../videoStudioApi'
import type { VideoApiModelCapability } from '../videoStudioTypes'
import { makeCatalog, makeProject } from './videoStudioFixtures'

const mockApi = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
  post: vi.fn(),
  del: vi.fn(),
  patch: vi.fn(),
}))

vi.mock('../api', () => ({
  AUTH_EXPIRED_EVENT: 'vibe:auth-expired',
  api: mockApi,
}))

const GEMINI_MODEL: VideoApiModelCapability = {
  id: 'gemini-omni-1.2-flash',
  aliases: [],
  duration_range: { min: 3, max: 15, step: 1, default: 10 },
  aspect_ratios: ['16:9', '9:16'],
  resolutions: ['360p', '720p', '1080p', '4k'],
  tasks: ['text_to_video', 'image_to_video', 'reference_to_video'],
  protocol: 'openai_videos',
}

function makeI18n(lang: 'zh' | 'en' = 'zh') {
  const inst = i18next.createInstance()
  void inst.use(initReactI18next).init({
    resources: {
      zh: { translation: { ...zhTranslation, ...zhWorkbenches } },
      en: { translation: { ...enTranslation, ...enWorkbenches } },
    },
    lng: lang,
    fallbackLng: 'en',
    interpolation: { escapeValue: false },
  })
  return inst
}

beforeEach(() => {
  vi.clearAllMocks()
  window.localStorage.clear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('VideoApiPanel & dynamic video model selection', () => {
  it('fetches models via native button, populates dropdown + manual input, and saves protocol & default_model', async () => {
    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/video-studio/video-api/settings') {
        return {
          configured: true,
          base_url: 'https://video.example.com',
          base_url_set: true,
          api_key_set: true,
          api_key_masked: '••••test',
          env_override: false,
          default_base_url: 'https://video.example.com',
          protocol: 'auto',
          default_model: '',
        }
      }
      if (url === '/api/video-studio/video-api/models') {
        return {
          models: [GEMINI_MODEL],
          count: 1,
          protocol: 'auto',
        }
      }
      throw new Error(`Unexpected GET: ${url}`)
    })
    mockApi.put.mockImplementation(async (_url: string, body: Record<string, unknown>) => ({
      configured: true,
      base_url: 'https://video.example.com',
      base_url_set: true,
      api_key_set: true,
      api_key_masked: '••••test',
      env_override: false,
      default_base_url: 'https://video.example.com',
      protocol: body.protocol ?? 'auto',
      default_model: body.default_model ?? '',
    }))

    const inst = makeI18n('zh')
    render(
      <I18nextProvider i18n={inst}>
        <VideoApiPanel isAdmin />
      </I18nextProvider>,
    )

    const fetchBtn = await screen.findByTestId('video-api-fetch-models-btn')
    expect(fetchBtn.tagName).toBe('BUTTON')
    await waitFor(() => expect(fetchBtn).toBeEnabled())

    fireEvent.click(fetchBtn)
    await waitFor(() =>
      expect(mockApi.get).toHaveBeenCalledWith('/api/video-studio/video-api/models'),
    )
    expect(await screen.findByTestId('video-api-model-caps')).toHaveTextContent('3–15s')
    expect(screen.getByTestId('video-api-default-model')).toHaveValue('gemini-omni-1.2-flash')

    // Manual override + protocol selection + save
    fireEvent.change(screen.getByTestId('video-api-protocol-select'), {
      target: { value: 'openai_videos' },
    })
    fireEvent.change(screen.getByTestId('video-api-default-model'), {
      target: { value: 'veo-3.1-generate-preview' },
    })
    fireEvent.click(screen.getByTestId('video-api-save-btn'))

    await waitFor(() =>
      expect(mockApi.put).toHaveBeenCalledWith('/api/video-studio/video-api/settings', {
        protocol: 'openai_videos',
        default_model: 'veo-3.1-generate-preview',
      }),
    )

    // Verify English rendering too
    await act(async () => {
      await inst.changeLanguage('en')
    })
    expect(screen.getByTestId('video-api-fetch-models-btn')).toHaveTextContent('Fetch Models')
  })

  it('uses fetched model capabilities in SynthesisDraftPanel and falls back to seedance when none fetched', async () => {
    const project = makeProject({
      confirmations: {
        ...makeProject().confirmations,
        images: { ...makeProject().confirmations.images, confirmed: true },
        script: { ...makeProject().confirmations.script, confirmed: true },
      },
    })
    const noop = vi.fn().mockResolvedValue(undefined)
    const inst = makeI18n('zh')

    // 1. No video_api models -> keeps seedance-2.5 / seedance-2.0 fallback
    const { rerender, unmount } = render(
      <I18nextProvider i18n={inst}>
        <SynthesisDraftPanel
          project={project}
          catalog={makeCatalog()}
          busy={false}
          onGenerateTts={noop}
          onComposeVideo={noop}
          onProbeVideo={noop}
          onCreateDraft={noop}
          onConfirmOutput={noop}
        />
      </I18nextProvider>,
    )
    const modelSel = screen.getByTestId('vs-stage7-model-select')
    expect(modelSel).toHaveTextContent('seedance-2.5')
    expect(modelSel).toHaveTextContent('seedance-2.0')
    expect(screen.getByTestId('vs-stage7-ratio-select')).toHaveTextContent('1:1')

    // 2. Catalog carries fetched gemini-omni-1.2-flash -> updates options and restricts ratios/durations
    const catalogWithVideo = {
      ...makeCatalog(),
      video_api: {
        configured: true,
        protocol: 'auto' as const,
        default_model: 'gemini-omni-1.2-flash',
        models: [GEMINI_MODEL],
      },
    }
    rerender(
      <I18nextProvider i18n={inst}>
        <SynthesisDraftPanel
          project={project}
          catalog={catalogWithVideo}
          busy={false}
          onGenerateTts={noop}
          onComposeVideo={noop}
          onProbeVideo={noop}
          onCreateDraft={noop}
          onConfirmOutput={noop}
        />
      </I18nextProvider>,
    )

    await waitFor(() =>
      expect(screen.getByTestId('vs-stage7-model-select')).toHaveValue('gemini-omni-1.2-flash'),
    )
    const ratioSel = screen.getByTestId('vs-stage7-ratio-select')
    expect(ratioSel).toHaveTextContent('16:9')
    expect(ratioSel).toHaveTextContent('9:16')
    expect(ratioSel).not.toHaveTextContent('1:1')

    const durSel = screen.getByTestId('vs-stage7-duration-select')
    expect(durSel).toHaveTextContent('8 秒')
    expect(durSel).not.toHaveTextContent('30 秒')

    const submitSpy = vi.spyOn(videoStudioApi, 'submitStage7').mockResolvedValue({
      task_id: 'p7_demo',
      status: 'submitted',
    })
    fireEvent.change(ratioSel, { target: { value: '16:9' } })
    fireEvent.change(durSel, { target: { value: '8' } })
    fireEvent.click(screen.getByTestId('vs-stage7-submit-btn'))
    await waitFor(() =>
      expect(submitSpy).toHaveBeenCalledWith(project.id, {
        model: 'gemini-omni-1.2-flash',
        ratio: '16:9',
        duration: '8',
      }),
    )
    unmount()
  })

  it('keeps taobao-main-video local and adjusts batch duration options per selected model capability', async () => {
    window.localStorage.setItem('vs-batch-duration', '30')
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue(null)
    const fetchModelsSpy = vi
      .spyOn(videoStudioApi, 'getVideoApiModels')
      .mockResolvedValue({
        models: [GEMINI_MODEL],
        count: 1,
        protocol: 'auto',
      })
    const inst = makeI18n('zh')

    render(
      <I18nextProvider i18n={inst}>
        <BatchProductionPanel
          catalog={makeCatalog()}
          onSelectProjectId={vi.fn()}
          onProjectsRefresh={vi.fn().mockResolvedValue(undefined)}
          onNotice={vi.fn()}
        />
      </I18nextProvider>,
    )

    fireEvent.click(screen.getByTestId('vs-batch-toggle-btn'))
    const batchModelSel = screen.getByTestId('vs-batch-model-select')
    expect(batchModelSel).toHaveValue('taobao-main-video')
    expect(screen.getByTestId('vs-batch-duration-select')).toHaveValue('30')

    const fetchBtn = screen.getByTestId('vs-batch-fetch-models-btn')
    expect(fetchBtn.tagName).toBe('BUTTON')
    fireEvent.click(fetchBtn)
    await waitFor(() => expect(fetchModelsSpy).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(batchModelSel).toHaveTextContent('gemini-omni-1.2-flash'),
    )

    // Switch to gemini-omni-1.2-flash -> duration 30 auto-adjusts to model default (10)
    fireEvent.change(batchModelSel, { target: { value: 'gemini-omni-1.2-flash' } })
    expect(screen.getByTestId('vs-batch-duration-select')).toHaveValue('10')
    expect(screen.getByTestId('vs-batch-duration-select')).not.toHaveTextContent('30 秒')
    // Ratio remains 3:4 from local default -> warning displayed
    expect(screen.getByTestId('vs-batch-ratio-warning')).toHaveTextContent('3:4')
  })
})
