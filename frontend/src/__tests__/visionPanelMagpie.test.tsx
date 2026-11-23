import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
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

import { VisionPanel } from '../components/settings/VisionPanel'

const PLACEHOLDER_MAGPIE_KEY = 'sk-test-0000'
const PLACEHOLDER_KIE_KEY = 'sk-kie-1111'

function makeI18n(lng: 'en' | 'zh') {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({
    resources: {
      en: { translation: enTranslation },
      zh: { translation: zhTranslation },
    },
    lng,
    fallbackLng: 'en',
    interpolation: { escapeValue: false },
  })
  return inst
}

function renderPanel(lng: 'en' | 'zh' = 'en', isAdmin = true) {
  return render(
    <I18nextProvider i18n={makeI18n(lng)}>
      <VisionPanel isAdmin={isAdmin} />
    </I18nextProvider>,
  )
}

describe('VisionPanel Magpie configuration & validation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockApi.get.mockResolvedValue({
      kie_api_key_set: false,
      kie_api_key_masked: '',
      magpie_api_key_set: false,
      magpie_api_key_masked: '',
      magpie_base_url: '',
      magpie_base_url_set: false,
      default_provider: 'kie',
    })
    mockApi.put.mockResolvedValue({
      kie_api_key_set: false,
      kie_api_key_masked: '',
      magpie_api_key_set: true,
      magpie_api_key_masked: '••••0000',
      magpie_base_url: 'https://gateway.example.com',
      magpie_base_url_set: true,
      default_provider: 'magpie',
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('prefills magpie_base_url, default_provider, and shows only last-4 masked keys', async () => {
    mockApi.get.mockResolvedValueOnce({
      kie_api_key_set: true,
      kie_api_key_masked: '••••1111',
      magpie_api_key_set: true,
      magpie_api_key_masked: '••••0000',
      magpie_base_url: 'https://gateway.example.com',
      magpie_base_url_set: true,
      default_provider: 'magpie',
    })

    const { container } = renderPanel('en')

    await waitFor(() => {
      expect(screen.getByTestId('vision-magpie-base-url-input')).toHaveValue(
        'https://gateway.example.com',
      )
    })
    expect(screen.getByTestId('vision-provider-magpie')).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(screen.getByTestId('vision-provider-kie')).toHaveAttribute(
      'aria-checked',
      'false',
    )
    expect(screen.getByTestId('vision-key-status').textContent).toContain(
      '••••1111',
    )
    expect(screen.getByTestId('vision-magpie-key-status').textContent).toContain(
      '••••0000',
    )

    const magpieInput = screen.getByTestId('vision-magpie-key-input')
    expect(magpieInput).toHaveAttribute('type', 'password')
    expect(magpieInput).toHaveValue('')
    expect(container.innerHTML).not.toContain(PLACEHOLDER_MAGPIE_KEY)
    expect(container.innerHTML).not.toContain(PLACEHOLDER_KIE_KEY)
  })

  it('submits magpie key, base URL, and default_provider without leaking plaintext key to DOM or console', async () => {
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {})
    const infoSpy = vi.spyOn(console, 'info').mockImplementation(() => {})
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})

    // After save, reload returns masked status
    mockApi.get
      .mockResolvedValueOnce({
        kie_api_key_set: false,
        kie_api_key_masked: '',
        magpie_api_key_set: false,
        magpie_api_key_masked: '',
        magpie_base_url: '',
        magpie_base_url_set: false,
        default_provider: 'kie',
      })
      .mockResolvedValueOnce({
        kie_api_key_set: false,
        kie_api_key_masked: '',
        magpie_api_key_set: true,
        magpie_api_key_masked: '••••0000',
        magpie_base_url: 'https://gateway.example.com',
        magpie_base_url_set: true,
        default_provider: 'magpie',
      })

    const { container } = renderPanel('en')
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByTestId('vision-provider-magpie'))
    fireEvent.change(screen.getByTestId('vision-magpie-base-url-input'), {
      target: { value: 'https://gateway.example.com' },
    })
    fireEvent.change(screen.getByTestId('vision-magpie-key-input'), {
      target: { value: PLACEHOLDER_MAGPIE_KEY },
    })
    fireEvent.click(screen.getByTestId('vision-key-save'))

    await waitFor(() => {
      expect(mockApi.put).toHaveBeenCalledWith('/api/vision/config', {
        default_provider: 'magpie',
        magpie_base_url: 'https://gateway.example.com',
        magpie_api_key: PLACEHOLDER_MAGPIE_KEY,
      })
    })

    expect(await screen.findByTestId('vision-saved')).toBeInTheDocument()
    expect(screen.getByTestId('vision-magpie-key-input')).toHaveValue('')
    expect(screen.getByTestId('vision-magpie-key-status').textContent).toContain(
      '••••0000',
    )

    // Plaintext key must never appear in rendered output or console logs
    expect(container.innerHTML).not.toContain(PLACEHOLDER_MAGPIE_KEY)
    expect(document.body.textContent).not.toContain(PLACEHOLDER_MAGPIE_KEY)
    for (const spy of [logSpy, infoSpy, warnSpy, errSpy]) {
      for (const call of spy.mock.calls) {
        expect(JSON.stringify(call)).not.toContain(PLACEHOLDER_MAGPIE_KEY)
      }
    }
  })

  it('omits untouched key fields on save so stored keys stay intact', async () => {
    mockApi.get.mockResolvedValue({
      kie_api_key_set: true,
      kie_api_key_masked: '••••1111',
      magpie_api_key_set: true,
      magpie_api_key_masked: '••••0000',
      magpie_base_url: 'https://gateway.example.com',
      magpie_base_url_set: true,
      default_provider: 'kie',
    })

    renderPanel('en')
    await waitFor(() => {
      expect(screen.getByTestId('vision-magpie-base-url-input')).toHaveValue(
        'https://gateway.example.com',
      )
    })

    fireEvent.click(screen.getByTestId('vision-provider-magpie'))
    fireEvent.click(screen.getByTestId('vision-key-save'))

    await waitFor(() => {
      expect(mockApi.put).toHaveBeenCalledWith('/api/vision/config', {
        default_provider: 'magpie',
        magpie_base_url: 'https://gateway.example.com',
      })
    })
  })

  it('shows immediate https:// warning when typing http:// without waiting for backend', async () => {
    renderPanel('zh')
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledTimes(1))

    const input = screen.getByTestId('vision-magpie-base-url-input')
    fireEvent.change(input, { target: { value: 'http://gateway.example.com' } })

    const warning = screen.getByTestId('vision-magpie-url-warning')
    expect(warning.textContent).toContain('需使用 https://')
    expect(mockApi.put).not.toHaveBeenCalled()

    fireEvent.change(input, { target: { value: 'https://gateway.example.com' } })
    expect(screen.queryByTestId('vision-magpie-url-warning')).toBeNull()
  })

  it('renders backend 400 error message verbatim without swallowing it', async () => {
    const backendDetail =
      "magpie_base_url scheme 'http' is not supported; use https://"
    mockApi.put.mockRejectedValueOnce(new Error(backendDetail))

    renderPanel('zh')
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledTimes(1))

    fireEvent.change(screen.getByTestId('vision-magpie-base-url-input'), {
      target: { value: 'http://gateway.example.com' },
    })
    fireEvent.click(screen.getByTestId('vision-key-save'))

    const err = await screen.findByTestId('vision-save-error')
    expect(err.textContent).toBe(backendDetail)
  })

  it('renders backend 400 invalid default_provider detail verbatim and hides inputs for non-admin', async () => {
    const providerErr =
      "default_provider must be 'kie' or 'magpie' (got 'bogus')"
    mockApi.put.mockRejectedValueOnce(new Error(providerErr))

    const { unmount } = renderPanel('en', true)
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledTimes(1))

    fireEvent.click(screen.getByTestId('vision-provider-magpie'))
    fireEvent.click(screen.getByTestId('vision-key-save'))

    const err = await screen.findByTestId('vision-save-error')
    expect(err.textContent).toBe(providerErr)
    unmount()

    renderPanel('en', false)
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('vision-key-save')).toBeNull()
    expect(screen.queryByTestId('vision-magpie-key-input')).toBeNull()
  })

  it('keeps EN and ZH i18n keys symmetric and preserves M11 and M15 keys', () => {
    expect(Object.keys(enTranslation.vision).sort()).toEqual(
      Object.keys(zhTranslation.vision).sort(),
    )
    expect(Object.keys(enTranslation.settings).sort()).toEqual(
      Object.keys(zhTranslation.settings).sort(),
    )
    expect(enTranslation.workspace.skillNames).toBeTruthy()
    expect(zhTranslation.workspace.skillNames).toBeTruthy()
    expect(enTranslation.workspace.knowledgeFiles).toBeTruthy()
    expect(zhTranslation.workspace.knowledgeFiles).toBeTruthy()
    expect(enTranslation.mainImageWorkbench).toBeTruthy()
    expect(zhTranslation.mainImageWorkbench).toBeTruthy()
  })

  it('contains no bare Chinese literals outside t() in ImageRequestCard or VisionPanel', () => {
    for (const rel of [
      '../components/conversation/ImageRequestCard.tsx',
      '../components/settings/VisionPanel.tsx',
    ]) {
      const src = fs.readFileSync(path.resolve(__dirname, rel), 'utf-8')
      const withoutComments = src
        .replace(/\/\*[\s\S]*?\*\//g, '')
        .replace(/\/\/.*$/gm, '')
      expect(withoutComments).not.toMatch(/[\u4e00-\u9fff]/)
    }
  })
})
