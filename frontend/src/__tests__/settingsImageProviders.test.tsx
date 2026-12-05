import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import fs from 'fs'
import path from 'path'
import enTranslation from '../i18n/locales/en/translation.json'
import zhTranslation from '../i18n/locales/zh/translation.json'

const mockApi = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
  post: vi.fn(),
  del: vi.fn(),
  patch: vi.fn(),
  revealSecret: vi.fn(),
}))
vi.mock('../api', () => ({ ...mockApi, api: mockApi }))

import { WorkbenchModelsPanel } from '../components/settings/WorkbenchModelsPanel'
import { modelOptionLabel, reviewModelOptions } from '../components/mainImageWorkbench/workbenchOptions'

function wrap(ui: React.ReactElement) {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({
    resources: { zh: { translation: zhTranslation }, en: { translation: enTranslation } },
    lng: 'zh',
    fallbackLng: 'zh',
    interpolation: { escapeValue: false },
  })
  return render(<I18nextProvider i18n={inst}>{ui}</I18nextProvider>)
}

const MODELS = {
  generation_models: ['gptfree-pool/gpt-image-2.6', 'nano:gemini-nano-banana-2.1'],
  default_generation_model: 'gptfree-pool/gpt-image-2.6',
  review_models: ['auto/gemini-4-hydrogen', 'auto/grok-4.7'],
  default_review_model: 'auto/gemini-4-hydrogen',
  builtin_generation_models: ['gptfree-pool/gpt-image-2.6', 'nano:gemini-nano-banana-2.1'],
  builtin_review_models: ['auto/gemini-4-hydrogen', 'auto/grok-4.7'],
  customized: { generation: false, review: false },
}

describe('Settings → workbench models', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockApi.get.mockResolvedValue(MODELS)
    mockApi.put.mockImplementation(async (_url: string, body: Record<string, unknown>) => ({
      ...MODELS,
      ...body,
      customized: { generation: 'generation_models' in body, review: 'review_models' in body },
    }))
  })

  it('adds, removes and sets defaults through the server list', async () => {
    wrap(<WorkbenchModelsPanel isAdmin />)
    const gen = await screen.findByTestId('wb-models-generation')
    expect(within(gen).getAllByTestId('wb-model-row-generation')).toHaveLength(2)

    fireEvent.change(screen.getByTestId('wb-model-input-generation'), {
      target: { value: 'acme/image-x' },
    })
    fireEvent.click(screen.getByTestId('wb-model-add-generation'))
    await waitFor(() =>
      expect(mockApi.put).toHaveBeenLastCalledWith('/api/vision/workbench-models', {
        generation_models: [...MODELS.generation_models, 'acme/image-x'],
      }),
    )

    const review = screen.getByTestId('wb-models-review')
    fireEvent.click(within(review).getAllByTestId('wb-model-default-review')[0])
    await waitFor(() =>
      expect(mockApi.put).toHaveBeenLastCalledWith('/api/vision/workbench-models', {
        default_review_model: 'auto/grok-4.7',
      }),
    )

    fireEvent.click(within(review).getAllByTestId('wb-model-remove-review')[1])
    await waitFor(() =>
      expect(mockApi.put).toHaveBeenLastCalledWith('/api/vision/workbench-models', {
        review_models: ['auto/gemini-4-hydrogen'],
      }),
    )
  })

  it('shows the server refusal verbatim and refuses duplicates locally', async () => {
    mockApi.put.mockRejectedValueOnce(new Error('codex/gpt-image-2 ignores the size/ratio parameter'))
    wrap(<WorkbenchModelsPanel isAdmin />)
    await screen.findByTestId('wb-models-generation')

    fireEvent.change(screen.getByTestId('wb-model-input-generation'), {
      target: { value: 'codex/gpt-image-2' },
    })
    fireEvent.click(screen.getByTestId('wb-model-add-generation'))
    expect((await screen.findByTestId('wb-models-error')).textContent).toContain('ignores the size')

    fireEvent.change(screen.getByTestId('wb-model-input-generation'), {
      target: { value: MODELS.generation_models[0] },
    })
    fireEvent.click(screen.getByTestId('wb-model-add-generation'))
    expect(screen.getByTestId('wb-models-error').textContent).toContain('已在列表中')
    expect(mockApi.put).toHaveBeenCalledTimes(1)
  })

  it('is read-only for non-admins', async () => {
    wrap(<WorkbenchModelsPanel isAdmin={false} />)
    await screen.findByTestId('wb-models-generation')
    expect(screen.queryByTestId('wb-model-add-generation')).toBeNull()
    expect(screen.queryByTestId('wb-model-remove-review')).toBeNull()
  })

  it('refreshes discovered models from gateways and lets admin search & pick one', async () => {
    const withDiscovered = {
      ...MODELS,
      available_generation_models: [
        ...MODELS.generation_models,
        'local:gptfree-pool/gpt-image-2.6-sunburst',
      ],
      available_review_models: [...MODELS.review_models, 'local:auto/qwen4-max'],
      model_labels: {
        'gptfree-pool/gpt-image-2.6': 'Magpie / GPT Image 2.6',
        'local:gptfree-pool/gpt-image-2.6-sunburst': '本机 Magpie / GPT Image 2.6 Sunburst',
      },
      gateway_statuses: [
        { id: 'magpie', name: 'Magpie', ok: true, error: null, generation_count: 4, review_count: 10 },
        { id: 'local', name: '本机 Magpie', ok: true, error: null, generation_count: 1, review_count: 1 },
      ],
    }
    mockApi.get.mockResolvedValueOnce(MODELS).mockResolvedValueOnce(withDiscovered)
    wrap(<WorkbenchModelsPanel isAdmin />)
    await screen.findByTestId('wb-models-generation')

    fireEvent.click(screen.getByTestId('wb-models-refresh'))
    await waitFor(() =>
      expect(mockApi.get).toHaveBeenLastCalledWith('/api/vision/workbench-models?refresh=1'),
    )
    expect(await screen.findByTestId('wb-models-gateway-statuses')).toHaveTextContent('本机 Magpie')

    fireEvent.change(screen.getByTestId('wb-model-search-generation'), {
      target: { value: 'sunburst' },
    })
    const pick = screen.getByTestId('wb-model-pick-generation')
    expect(pick).toHaveTextContent('本机 Magpie / GPT Image 2.6 Sunburst')
    fireEvent.click(pick)

    await waitFor(() =>
      expect(mockApi.put).toHaveBeenLastCalledWith('/api/vision/workbench-models', {
        generation_models: [
          ...MODELS.generation_models,
          'local:gptfree-pool/gpt-image-2.6-sunburst',
        ],
      }),
    )
  })
})

describe('workbench review picker options', () => {
  it('uses server-discovered ids and gateway display labels without hardcoded defaults', () => {
    expect(reviewModelOptions(undefined)).toEqual([])
    expect(reviewModelOptions([])).toEqual([])
    const rows = reviewModelOptions(
      ['auto/grok-4.7', 'local:acme/vision-y'],
      { local: '本机网关' },
      { 'auto/grok-4.7': 'Magpie / Grok 4.7' },
    )
    expect(rows).toEqual([
      { value: 'auto/grok-4.7', label: 'Magpie / Grok 4.7' },
      { value: 'local:acme/vision-y', label: '本机网关 / acme/vision-y' },
    ])
  })

  it('labels a custom gateway model with its name', () => {
    expect(
      modelOptionLabel('local:gptfree-pool/gpt-image-2', { local: '本机 Magpie' }),
    ).toBe('本机 Magpie / gptfree-pool/gpt-image-2')
    expect(modelOptionLabel('gptfree-pool/gpt-image-2', { local: 'x' })).toBe(
      'Magpie / gptfree-pool/gpt-image-2',
    )
    expect(modelOptionLabel('local:gptfree-pool/gpt-image-2')).toBe(
      'local / gptfree-pool/gpt-image-2',
    )
  })

  it('keeps the new panels free of bare Chinese literals', () => {
    for (const rel of [
      '../components/settings/WorkbenchModelsPanel.tsx',
    ]) {
      const src = fs.readFileSync(path.resolve(__dirname, rel), 'utf-8')
        .replace(/\/\*[\s\S]*?\*\//g, '')
        .replace(/\/\/.*$/gm, '')
      expect(src).not.toMatch(/[\u4e00-\u9fff]/)
    }
  })
})
