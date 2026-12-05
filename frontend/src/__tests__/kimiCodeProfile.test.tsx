import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import enTranslation from '../i18n/locales/en/translation.json'
import zhTranslation from '../i18n/locales/zh/translation.json'

vi.mock('../api', () => ({
  // Panels on the AI tab load their own settings through api.get; the double
  // must answer with a promise so those panels mount without crashing.
  api: {
    post: vi.fn(),
    get: vi.fn().mockResolvedValue({}),
    put: vi.fn(),
    patch: vi.fn(),
    del: vi.fn(),
  },
  AUTH_EXPIRED_EVENT: 'auth:expired',
}))

import { api } from '../api'
import { ProfileModal } from '../components/ProfileModal'
import { SettingsView } from '../views/SettingsView'
import type { AuthUser, Profile } from '../types'

const makeI18n = (lng: 'en' | 'zh' = 'en') => {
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

const SAMPLE_PRESETS = {
  deepseek: {
    name: 'DeepSeek',
    description: 'DeepSeek',
    env: {
      ANTHROPIC_BASE_URL: 'https://api.example.com/anthropic',
      ANTHROPIC_MODEL: 'example-model',
    },
    models: [{ id: 'example-model', label: 'Example Model', context: '1M', vision: false }],
  },
}

function mockFetchRoutes(routes: Record<string, unknown>) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const handler = routes[url]
      if (handler instanceof Error) throw handler
      if (handler === null) {
        return { ok: false, status: 404, json: async () => ({}) } as unknown as Response
      }
      return {
        ok: true,
        status: 200,
        json: async () => handler ?? {},
      } as unknown as Response
    }),
  )
}

function renderModal(props: Partial<React.ComponentProps<typeof ProfileModal>> = {}) {
  const onSave = vi.fn().mockResolvedValue(undefined)
  const onClose = vi.fn()
  render(
    <I18nextProvider i18n={makeI18n('en')}>
      <ProfileModal isOpen onClose={onClose} onSave={onSave} {...props} />
    </I18nextProvider>,
  )
  return { onSave, onClose }
}

const ADMIN_USER: AuthUser = {
  id: 'u-1',
  username: 'admin',
  email: 'admin@example.com',
  role: 'admin',
  is_active: true,
  avatar_url: null,
  plan_mode_default: false,
  debug_mode: false,
  default_profile_id: 'default',
  sync_profile_to_schedules: false,
  created_at: '2026-01-01T00:00:00Z',
}

beforeEach(() => {
  vi.clearAllMocks()
  mockFetchRoutes({ '/api/profiles/presets': { presets: SAMPLE_PRESETS } })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ProfileModal Kimi Code CLI & Direct API support', () => {
  it('renders Kimi Code (CLI) preset, engine selector, and protocol selector', async () => {
    renderModal()

    expect(await screen.findByRole('button', { name: 'DeepSeek' })).toBeInTheDocument()
    expect(screen.getByTestId('preset-kimi-cli')).toHaveTextContent('Kimi Code (CLI)')

    const backendSelect = screen.getByTestId('profile-backend-select') as HTMLSelectElement
    expect(Array.from(backendSelect.options).map((o) => o.value)).toEqual([
      'auto',
      'claude',
      'kimi',
      'direct',
    ])
    expect(backendSelect.value).toBe('auto')

    const protocolSelect = screen.getByTestId('profile-api-format-select') as HTMLSelectElement
    expect(Array.from(protocolSelect.options).map((o) => o.value)).toEqual([
      'auto',
      'anthropic',
      'openai',
    ])
    expect(protocolSelect.value).toBe('auto')

    fireEvent.change(backendSelect, { target: { value: 'claude' } })
    expect(screen.queryByTestId('profile-api-format-select')).toBeNull()

    fireEvent.change(backendSelect, { target: { value: 'direct' } })
    expect(screen.getByTestId('profile-api-format-select')).toBeInTheDocument()
  })

  it('selecting Kimi Code (CLI) allows validating and saving with no API key when base URL is empty', async () => {
    ;(api.post as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: true })
    const { onSave, onClose } = renderModal()

    fireEvent.click(screen.getByTestId('preset-kimi-cli'))

    const nameInput = screen.getByPlaceholderText('e.g., MiniMax') as HTMLInputElement
    expect(nameInput.value).toBe('Kimi Code CLI')
    expect((screen.getByTestId('profile-backend-select') as HTMLSelectElement).value).toBe('kimi')
    expect(screen.queryByTestId('profile-api-format-select')).toBeNull()

    const baseUrlInput = screen.getByPlaceholderText(
      'https://api.example.com/anthropic',
    ) as HTMLInputElement
    expect(baseUrlInput.value).toBe('')

    const createBtn = screen.getByRole('button', { name: 'Create' })
    expect(createBtn).toBeEnabled()

    // Entering a non-empty base URL makes the API key required again.
    fireEvent.change(baseUrlInput, { target: { value: 'https://gateway.example.com/anthropic' } })
    expect(createBtn).toBeDisabled()

    // Clearing base URL restores optional-key local Kimi CLI mode.
    fireEvent.change(baseUrlInput, { target: { value: '' } })
    expect(createBtn).toBeEnabled()

    fireEvent.click(createBtn)

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/api/profiles/validate',
        expect.objectContaining({
          env: {},
          backend: 'kimi',
          api_format: 'auto',
        }),
      ),
    )
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(onSave.mock.calls[0][0]).toMatchObject({
      id: 'kimi-code-cli',
      name: 'Kimi Code CLI',
      env: {},
      backend: 'kimi',
      api_format: 'auto',
    })
    expect(onClose).toHaveBeenCalled()
  })

  it('selecting Custom + Direct API + OpenAI sends backend=direct and api_format=openai to validate and onSave', async () => {
    ;(api.post as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: true })
    const { onSave, onClose } = renderModal()

    fireEvent.click(await screen.findByRole('button', { name: 'Custom' }))

    const backendSelect = screen.getByTestId('profile-backend-select') as HTMLSelectElement
    expect(backendSelect.value).toBe('auto')
    fireEvent.change(backendSelect, { target: { value: 'direct' } })

    const protocolSelect = screen.getByTestId('profile-api-format-select') as HTMLSelectElement
    fireEvent.change(protocolSelect, { target: { value: 'openai' } })

    fireEvent.change(screen.getByPlaceholderText('e.g., MiniMax'), {
      target: { value: 'Acme Gateway' },
    })
    fireEvent.change(screen.getByPlaceholderText('Paste your provider API key'), {
      target: { value: 'sk-test-placeholder' },
    })
    fireEvent.change(screen.getByPlaceholderText('https://api.example.com/anthropic'), {
      target: { value: 'https://gateway.example.com/v1' },
    })
    fireEvent.change(screen.getByPlaceholderText('e.g., deepseek-flash[1m]'), {
      target: { value: 'acme-chat-v1' },
    })

    fireEvent.click(screen.getByRole('button', { name: 'Create' }))

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/api/profiles/validate', {
        env: {
          ANTHROPIC_AUTH_TOKEN: 'sk-test-placeholder',
          ANTHROPIC_BASE_URL: 'https://gateway.example.com/v1',
          ANTHROPIC_MODEL: 'acme-chat-v1',
        },
        backend: 'direct',
        api_format: 'openai',
      }),
    )
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(onSave.mock.calls[0][0]).toMatchObject({
      id: 'acme-gateway',
      name: 'Acme Gateway',
      backend: 'direct',
      api_format: 'openai',
      env: {
        ANTHROPIC_AUTH_TOKEN: 'sk-test-placeholder',
        ANTHROPIC_BASE_URL: 'https://gateway.example.com/v1',
        ANTHROPIC_MODEL: 'acme-chat-v1',
      },
    })
    expect(onClose).toHaveBeenCalled()
  })

  it('pre-populates backend and api_format when editing an existing profile', async () => {
    ;(api.post as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: true })
    const editingProfile: Profile = {
      id: 'acme-direct',
      name: 'Acme Direct',
      description: '',
      backend: 'direct',
      api_format: 'openai',
      env: {
        ANTHROPIC_BASE_URL: 'https://gateway.example.com/v1',
        ANTHROPIC_MODEL: 'acme-chat-v1',
        ANTHROPIC_AUTH_TOKEN: '****1234',
      },
    }
    const { onSave } = renderModal({ editingProfile })

    expect((screen.getByTestId('profile-backend-select') as HTMLSelectElement).value).toBe('direct')
    expect((screen.getByTestId('profile-api-format-select') as HTMLSelectElement).value).toBe('openai')

    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/api/profiles/validate',
        expect.objectContaining({
          profile_id: 'acme-direct',
          backend: 'direct',
          api_format: 'openai',
        }),
      ),
    )
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1))
    expect(onSave.mock.calls[0][0]).toMatchObject({
      id: 'acme-direct',
      backend: 'direct',
      api_format: 'openai',
    })
  })
})

describe('SettingsView AI runtimes & profile backend badges', () => {
  const renderSettings = (profiles: Profile[]) => {
    const noop = vi.fn()
    return render(
      <I18nextProvider i18n={makeI18n('en')}>
        <SettingsView
          currentUser={ADMIN_USER}
          settingsTab="aiAgent"
          setSettingsTab={noop}
          allUsers={[ADMIN_USER]}
          showAddUser={false}
          setShowAddUser={noop}
          newUserForm={{ username: '', email: '', password: '', role: 'member' }}
          setNewUserForm={noop}
          createUser={noop}
          deleteUser={noop}
          profiles={profiles}
          setEditingProfile={noop}
          setShowProfileModal={noop}
          setCurrentUser={noop}
          setSelectedProfileId={noop}
          deleteProfile={noop}
          emailAccounts={[]}
          loadEmailAccounts={noop}
          stores={[]}
          loadStores={noop}
          authRequired={false}
          setAuthRequired={noop}
          loadUsers={noop}
        />
      </I18nextProvider>,
    )
  }

  it('displays detected local runtimes and backend badges on custom profiles', async () => {
    mockFetchRoutes({
      '/api/profiles/engines': { claude_cli: false, kimi_cli: true, direct_api: true },
      '/api/profiles/readiness?profile_id=default': { ready: true },
      '/api/vision/config': { configured: false, models: [] },
    })

    const profiles: Profile[] = [
      { id: 'default', name: 'Claude', description: '', env: {} },
      { id: 'kimi-cli', name: 'Kimi Local', description: '', env: {}, backend: 'kimi' },
      { id: 'direct-oai', name: 'OpenAI Relay', description: '', env: {}, backend: 'direct', api_format: 'openai' },
      { id: 'legacy-ds', name: 'Legacy Model', description: '', env: {} },
    ]
    renderSettings(profiles)

    await waitFor(() =>
      expect(screen.getByTestId('engine-status-kimi')).toHaveTextContent('Installed'),
    )
    expect(screen.getByTestId('engine-status-claude')).toHaveTextContent('Not found')
    expect(screen.getByTestId('engine-status-direct')).toHaveTextContent('Ready (no CLI required)')

    expect(screen.getByTestId('profile-backend-badge-kimi-cli')).toHaveTextContent('Kimi Code CLI')
    expect(screen.getByTestId('profile-backend-badge-direct-oai')).toHaveTextContent('Direct API')
    expect(screen.queryByTestId('profile-backend-badge-legacy-ds')).toBeNull()
  })

  it('falls back silently when /api/profiles/engines is unavailable', async () => {
    mockFetchRoutes({
      '/api/profiles/engines': null,
      '/api/profiles/readiness?profile_id=default': { ready: true },
      '/api/vision/config': { configured: false, models: [] },
    })

    renderSettings([])

    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(
        '/api/profiles/engines',
        expect.objectContaining({ credentials: 'include' }),
      ),
    )
    expect(screen.getByTestId('engine-status-claude')).toHaveTextContent('Not found')
    expect(screen.getByTestId('engine-status-kimi')).toHaveTextContent('Not found')
    expect(screen.getByTestId('engine-status-direct')).toHaveTextContent('Ready (no CLI required)')
  })
})

describe('profiles i18n symmetry', () => {
  it('en and zh carry identical keys under profiles', () => {
    const enKeys = Object.keys(enTranslation.profiles).sort()
    const zhKeys = Object.keys(zhTranslation.profiles).sort()
    expect(zhKeys).toEqual(enKeys)
  })
})
