import { describe, it, expect, vi, beforeEach } from 'vitest'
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

import { UnifiedGatewaysPanel } from '../components/settings/UnifiedGatewaysPanel'
import { ProfileGatewayImport } from '../components/ProfileGatewayImport'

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

describe('UnifiedGatewaysPanel & ProfileGatewayImport', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/vision/config') {
        return {
          kie_api_key_set: false,
          kie_api_key_masked: '',
          magpie_base_url: 'https://magpie.example',
          magpie_base_url_set: true,
          magpie_api_key_set: true,
          magpie_api_key_masked: '••••1234',
          default_provider: 'magpie',
          birdsun_api_keys_set: true,
          birdsun_base_url: 'https://birdsun.example/v1',
          nano_banana_api_key_set: false,
          nano_banana_base_url: '',
          image_providers: [
            {
              id: 'local',
              name: 'Local GW',
              base_url: 'http://127.0.0.1:34251',
              api_key_set: false,
              api_key_masked: '',
              api_key_count: 0,
              extra_models: [],
            },
          ],
        }
      }
      if (url.startsWith('/api/vision/workbench-models')) {
        return {
          gateway_statuses: [
            { id: 'magpie', name: 'Magpie', ok: true, error: null, generation_count: 10, review_count: 40 },
            { id: 'local', name: 'Local GW', ok: true, error: null, generation_count: 2, review_count: 20 },
          ],
        }
      }
      if (url === '/api/vision/gateways/health') {
        return {
          gateways: [
            {
              id: 'magpie',
              name: 'Magpie',
              key_count: 2,
              cooled_count: 1,
              inflight_total: 1,
              keys: [
                {
                  identity: 'key:1111222233334444',
                  masked: '••••1234',
                  health_score: 4850,
                  has_custom_health: true,
                  inflight: 1,
                  cooldown_blocked: false,
                  cooldown_until: null,
                  upload_throttled: false,
                  status: '正常',
                },
                {
                  identity: 'key:5555666677778888',
                  masked: '••••5678',
                  health_score: -20000,
                  has_custom_health: true,
                  inflight: 0,
                  cooldown_blocked: true,
                  cooldown_until: '2026-12-04T12:00:00+00:00',
                  upload_throttled: true,
                  status: '限流',
                },
              ],
            },
          ],
        }
      }
      if (url === '/api/profiles/gateways') {
        return {
          gateways: [
            {
              id: 'ninerouter',
              name: '9Router',
              base_url: 'https://nr.example',
              api_key_set: true,
              models: ['openai/gpt-5', 'google/gemini-3-pro'],
              default_model: 'openai/gpt-5',
            },
          ],
        }
      }
      return {}
    })
    mockApi.put.mockResolvedValue({})
    mockApi.post.mockResolvedValue({ ok: true, profile_id: 'local-direct' })
  })

  it('hides kie.ai by default, merges legacy slots, saves new gateway with extra models, and syncs to AI profile', async () => {
    const onSynced = vi.fn()
    wrap(<UnifiedGatewaysPanel isAdmin onProfileSynced={onSynced} />)

    await screen.findByTestId('unified-legacy-banner')
    expect(screen.queryByPlaceholderText(zhTranslation.settings.visionKeyPlaceholder)).toBeNull()

    // Merge legacy routes
    fireEvent.click(screen.getByTestId('unified-legacy-merge-btn'))
    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith('/api/vision/gateways/merge-legacy', {}),
    )

    // Sync existing gateway to AI Profile
    fireEvent.click(screen.getByTestId('unified-sync-profile-local'))
    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/api/profiles/from-gateway', {
        gateway_id: 'local',
        name: 'Local GW Direct',
      })
      expect(onSynced).toHaveBeenCalled()
    })

    // Add a 9Router-style gateway with extra_models and save
    fireEvent.click(screen.getByTestId('unified-gateway-add'))
    fireEvent.change(screen.getByTestId('unified-gateway-id-1'), { target: { value: 'ninerouter' } })
    fireEvent.change(screen.getByTestId('unified-gateway-name-1'), { target: { value: '9Router' } })
    fireEvent.change(screen.getByTestId('unified-gateway-url-1'), { target: { value: 'https://nr.example' } })
    fireEvent.change(screen.getByTestId('unified-gateway-key-1'), { target: { value: 'sk-nr-1\nsk-nr-2' } })
    fireEvent.change(screen.getByTestId('unified-gateway-extra-1'), { target: { value: 'google/nano-banana-2' } })
    fireEvent.click(screen.getByTestId('unified-gateways-save'))

    await waitFor(() =>
      expect(mockApi.put).toHaveBeenCalledWith(
        '/api/vision/config',
        expect.objectContaining({
          image_providers: expect.arrayContaining([
            expect.objectContaining({
              id: 'ninerouter',
              name: '9Router',
              base_url: 'https://nr.example',
              api_key: 'sk-nr-1\nsk-nr-2',
              extra_models: ['google/nano-banana-2'],
            }),
          ]),
        }),
      ),
    )
  })

  it('imports a configured gateway directly inside ProfileModal via ProfileGatewayImport', async () => {
    const onImported = vi.fn()
    wrap(<ProfileGatewayImport setAsDefault onImported={onImported} />)

    fireEvent.click(await screen.findByTestId('profile-import-gw-ninerouter'))
    expect(screen.getByTestId('profile-import-model')).toHaveValue('openai/gpt-5')
    fireEvent.click(screen.getByTestId('profile-import-confirm'))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/api/profiles/from-gateway', {
        gateway_id: 'ninerouter',
        name: '9Router Direct',
        model: 'openai/gpt-5',
        set_as_default: true,
      })
      expect(onImported).toHaveBeenCalled()
    })
  })

  it('expands gateway key health fingerprints, inflight, cooldown expiry and clears 24h cooldown without leaking plaintext keys', async () => {
    mockApi.post.mockImplementation(async (url: string) => {
      if (url === '/api/vision/gateways/cooldown/clear') {
        return {
          ok: true,
          cleared: true,
          identity: 'key:5555666677778888',
          gateways: [
            {
              id: 'magpie',
              name: 'Magpie',
              key_count: 2,
              cooled_count: 0,
              inflight_total: 1,
              keys: [
                {
                  identity: 'key:1111222233334444',
                  masked: '••••1234',
                  health_score: 4850,
                  has_custom_health: true,
                  inflight: 1,
                  cooldown_blocked: false,
                  cooldown_until: null,
                  upload_throttled: false,
                  status: '正常',
                },
                {
                  identity: 'key:5555666677778888',
                  masked: '••••5678',
                  health_score: 3000,
                  has_custom_health: true,
                  inflight: 0,
                  cooldown_blocked: false,
                  cooldown_until: null,
                  upload_throttled: false,
                  status: '',
                },
              ],
            },
          ],
        }
      }
      return { ok: true }
    })

    const { container } = wrap(<UnifiedGatewaysPanel isAdmin />)

    const toggle = await screen.findByTestId('unified-health-toggle-magpie')
    expect(screen.getByTestId('unified-health-cooled-badge-magpie')).toHaveTextContent('1 把冷却中')
    fireEvent.click(toggle)

    const rowA = await screen.findByTestId('unified-health-row-magpie-key:1111222233334444')
    const rowB = screen.getByTestId('unified-health-row-magpie-key:5555666677778888')
    expect(rowA).toHaveTextContent('key:1111222233334444')
    expect(rowA).toHaveTextContent('4850')
    expect(rowA).toHaveTextContent('在途并发: 1')
    expect(rowB).toHaveTextContent('key:5555666677778888')
    expect(rowB).toHaveTextContent('-20000')
    expect(screen.getByTestId('unified-health-cooldown-magpie-key:5555666677778888')).toBeVisible()
    expect(container.innerHTML).not.toContain('sk-')

    fireEvent.click(screen.getByTestId('unified-health-clear-magpie-key:5555666677778888'))
    await waitFor(() =>
      expect(mockApi.post).toHaveBeenCalledWith('/api/vision/gateways/cooldown/clear', {
        identity: 'key:5555666677778888',
      }),
    )
    await waitFor(() =>
      expect(screen.queryByTestId('unified-health-clear-magpie-key:5555666677778888')).toBeNull(),
    )
    expect(screen.queryByTestId('unified-health-cooled-badge-magpie')).toBeNull()
  })

  it('hides clear cooldown button for non-admins while still displaying masked fingerprints', async () => {
    wrap(<UnifiedGatewaysPanel isAdmin={false} />)
    fireEvent.click(await screen.findByTestId('unified-health-toggle-magpie'))
    await screen.findByTestId('unified-health-row-magpie-key:5555666677778888')
    expect(screen.queryByTestId('unified-health-clear-magpie-key:5555666677778888')).toBeNull()
  })

  it('keeps EN and ZH i18n keys symmetric for vision and settings', () => {
    expect(Object.keys(enTranslation.vision).sort()).toEqual(
      Object.keys(zhTranslation.vision).sort(),
    )
    expect(Object.keys(enTranslation.settings).sort()).toEqual(
      Object.keys(zhTranslation.settings).sort(),
    )
  })

  it('keeps UnifiedGatewaysPanel, ProfileGatewayImport and ImageRequestCard free of bare Chinese literals', () => {
    for (const rel of [
      '../components/settings/UnifiedGatewaysPanel.tsx',
      '../components/ProfileGatewayImport.tsx',
      '../components/conversation/ImageRequestCard.tsx',
    ]) {
      const src = fs.readFileSync(path.resolve(__dirname, rel), 'utf-8')
      const stripped = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '')
      expect(stripped, rel).not.toMatch(/[\u4e00-\u9fff]/)
    }
  })
})
