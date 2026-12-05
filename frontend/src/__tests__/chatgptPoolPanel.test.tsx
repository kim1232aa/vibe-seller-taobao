import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import zhTranslation from '../i18n/locales/zh/translation.json'

const mockApi = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  patch: vi.fn(),
  del: vi.fn(),
  revealSecret: vi.fn(),
}))
vi.mock('../api', () => ({ ...mockApi, api: mockApi }))

import { ChatGptPoolPanel } from '../components/settings/ChatGptPoolPanel'

const baseStatus = {
  enabled: false,
  account_route_strategy: 'round_robin',
  image_account_concurrency: 1,
  default_cooldown_seconds: 300,
  route_strategies: ['free_only', 'plus_first', 'plus_only', 'round_robin', 'smart'],
  account_count: 0,
  available_count: 0,
  limited_count: 0,
  abnormal_count: 0,
  plus_available: false,
  data_dir_ready: true,
  relay_configured: false,
  curl_cffi_available: true,
  curl_cffi_message: '',
  same_conv_available: false,
  same_conv_reason: '',
  api: {
    enabled: false,
    base_url: '',
    default_model: 'auto',
    api_key_set: false,
    api_key_masked: '',
  },
}

function wrap(ui: React.ReactElement) {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({
    resources: { zh: { translation: zhTranslation } },
    lng: 'zh',
    fallbackLng: 'zh',
    interpolation: { escapeValue: false },
  })
  return render(<I18nextProvider i18n={inst}>{ui}</I18nextProvider>)
}

describe('ChatGptPoolPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/chatgpt-core/status') return { ...baseStatus }
      if (url === '/api/chatgpt-core/accounts') return { accounts: [] }
      return {}
    })
    mockApi.post.mockResolvedValue({ added: 2, skipped: 0, items: [] })
    mockApi.del.mockResolvedValue({ removed: 1, items: [] })
  })

  it('does not request the accounts or their configuration for a non-admin visitor', async () => {
    wrap(<ChatGptPoolPanel isAdmin={false} />)
    expect(await screen.findByText('仅管理员可以查看账号池')).toBeVisible()
    expect(mockApi.get).not.toHaveBeenCalled()
  })

  it('enables the pool and saves strategy, concurrency, cooldown and relay key', async () => {
    wrap(<ChatGptPoolPanel isAdmin />)
    await screen.findByTestId('chatgpt-pool-panel')

    fireEvent.click(screen.getByTestId('chatgpt-pool-enabled'))
    fireEvent.change(screen.getByTestId('chatgpt-pool-strategy'), {
      target: { value: 'smart' },
    })
    fireEvent.change(screen.getByTestId('chatgpt-pool-concurrency'), {
      target: { value: '3' },
    })
    fireEvent.change(screen.getByTestId('chatgpt-pool-cooldown'), {
      target: { value: '45' },
    })
    fireEvent.change(screen.getByTestId('chatgpt-pool-relay-url'), {
      target: { value: 'https://relay.example.com' },
    })
    fireEvent.change(screen.getByTestId('chatgpt-pool-relay-key'), {
      target: { value: 'offline-key' },
    })
    fireEvent.click(screen.getByTestId('chatgpt-pool-save'))

    await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith(
      '/api/chatgpt-core/config',
      {
        enabled: true,
        account_route_strategy: 'smart',
        image_account_concurrency: 3,
        default_cooldown_seconds: 45,
        refresh_account_interval_minutes: 30,
        abnormal_account_cleanup_interval_minutes: 30,
        auto_remove_invalid_accounts: false,
        auto_remove_rate_limited_accounts: false,
        api: {
          enabled: false,
          base_url: 'https://relay.example.com',
          default_model: 'auto',
          api_key: 'offline-key',
        },
      },
    ))
  })

  it('shows maintenance settings and only opts into the selected removal policy', async () => {
    wrap(<ChatGptPoolPanel isAdmin />)
    const invalid = await screen.findByRole('checkbox', { name: '自动移除已确认失效的账号' })
    const limited = screen.getByRole('checkbox', { name: '自动移除限流账号' })
    expect(invalid).not.toBeChecked()
    expect(limited).not.toBeChecked()
    const interval = screen.getByRole('spinbutton', { name: '账号刷新间隔（分钟）' })
    expect(interval).toHaveValue(30)
    fireEvent.change(interval, { target: { value: '9' } })
    fireEvent.click(limited)
    fireEvent.click(screen.getByTestId('chatgpt-pool-save'))
    await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith(
      '/api/chatgpt-core/config',
      expect.objectContaining({
        refresh_account_interval_minutes: 9,
        abnormal_account_cleanup_interval_minutes: 30,
        auto_remove_invalid_accounts: false,
        auto_remove_rate_limited_accounts: true,
      }),
    ))
  })

  it('adds multiple tokens in one request and clears the textarea', async () => {
    wrap(<ChatGptPoolPanel isAdmin />)
    const input = await screen.findByTestId('chatgpt-pool-tokens')
    fireEvent.change(input, {
      target: { value: 'offline-token-a\noffline-token-b' },
    })
    fireEvent.click(screen.getByTestId('chatgpt-pool-add'))

    await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith(
      '/api/chatgpt-core/accounts',
      { tokens: 'offline-token-a\noffline-token-b', type: 'Plus', refresh: true },
    ))
    expect(input).toHaveValue('')
    expect(screen.getByTestId('chatgpt-pool-notice')).toHaveTextContent(
      '已添加 2 条，跳过 0 条。',
    )
  })

  it('imports without refreshing when the refresh box is unticked', async () => {
    wrap(<ChatGptPoolPanel isAdmin />)
    const input = await screen.findByTestId('chatgpt-pool-tokens')
    fireEvent.click(screen.getByTestId('chatgpt-pool-refresh-after-add'))
    fireEvent.change(input, { target: { value: 'offline-token-a' } })
    fireEvent.click(screen.getByTestId('chatgpt-pool-add'))

    await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith(
      '/api/chatgpt-core/accounts',
      { tokens: 'offline-token-a', type: 'Plus' },
    ))
  })

  it('deletes an account by its redacted id', async () => {
    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/chatgpt-core/accounts') {
        return {
          accounts: [{
            token_id: 'token:abc123',
            type: 'Plus',
            status: '正常',
            health_score: 0.85,
            quota: 3,
            success: 1,
            fail: 0,
          }],
        }
      }
      return { ...baseStatus, enabled: true, account_count: 1, plus_available: true }
    })
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)
    wrap(<ChatGptPoolPanel isAdmin />)
    await screen.findByTestId('chatgpt-account-token:abc123')
    fireEvent.click(screen.getByTestId('chatgpt-account-delete-token:abc123'))

    expect(confirmSpy).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith(
      '/api/chatgpt-core/accounts/delete',
      { token_ids: ['token:abc123'] },
    ))
    confirmSpy.mockRestore()
  })

  it('does not delete when the confirmation is cancelled', async () => {
    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/chatgpt-core/accounts') {
        return { accounts: [{ token_id: 'token:abc123', type: 'Plus', status: '正常' }] }
      }
      return { ...baseStatus, enabled: true, account_count: 1 }
    })
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(false)
    wrap(<ChatGptPoolPanel isAdmin />)
    await screen.findByTestId('chatgpt-account-token:abc123')
    fireEvent.click(screen.getByTestId('chatgpt-account-delete-token:abc123'))
    expect(mockApi.post).not.toHaveBeenCalledWith(
      '/api/chatgpt-core/accounts/delete',
      expect.anything(),
    )
    confirmSpy.mockRestore()
  })

  it('shows curl_cffi and missing Plus account hints instead of claiming ready', async () => {
    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/chatgpt-core/accounts') return { accounts: [] }
      return {
        ...baseStatus,
        enabled: true,
        curl_cffi_available: false,
        curl_cffi_message: '未安装 curl_cffi，ChatGPT Web 同会话客户端无法创建',
        same_conv_reason: 'chatgpt_core 已就绪，但未配置 Plus Access Token',
      }
    })
    wrap(<ChatGptPoolPanel isAdmin />)
    await screen.findByTestId('chatgpt-pool-panel')
    expect(screen.getByTestId('chatgpt-pool-status')).toHaveTextContent('缺少运行依赖')
    expect(screen.getByTestId('chatgpt-pool-curl-warning')).toBeVisible()
    expect(screen.getByTestId('chatgpt-pool-plus-warning')).toHaveTextContent(
      '不会静默降级',
    )
    expect(screen.getByText('chatgpt_core 已就绪，但未配置 Plus Access Token')).toBeVisible()
  })

  it('displays maintenance running and stopped status from backend', async () => {
    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/chatgpt-core/accounts') return { accounts: [] }
      return { ...baseStatus, enabled: true, maintenance_running: true }
    })
    const { rerender } = wrap(<ChatGptPoolPanel isAdmin />)
    expect(await screen.findByText('后台维护运行中')).toBeVisible()

    mockApi.get.mockImplementation(async (url: string) => {
      if (url === '/api/chatgpt-core/accounts') return { accounts: [] }
      return { ...baseStatus, enabled: false, maintenance_running: false }
    })
    rerender(<ChatGptPoolPanel isAdmin={false} />)
    rerender(<ChatGptPoolPanel isAdmin />)
    expect(await screen.findByText('后台维护已停止')).toBeVisible()
  })
})
