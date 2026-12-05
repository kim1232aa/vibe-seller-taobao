import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
const copyText = vi.hoisted(() => vi.fn())
vi.mock('../lib/clipboard', () => ({ copyText }))

import { ChatGptAccountsSection } from '../components/settings/ChatGptAccountsSection'
import type { PoolAccount } from '../components/settings/chatgptPoolTypes'

const accounts: PoolAccount[] = [
  { token_id: 'token:a1', email: 'alpha@example.com', type: 'Plus', status: '正常', quota: 30, initial_quota: 50, success: 4, fail: 1 },
  { token_id: 'token:b2', email: 'beta@example.com', type: 'free', status: '限流', quota: 0, restore_at: '2099-01-01T00:00:00Z' },
  { token_id: 'token:c3', email: 'gamma@example.com', type: 'Plus', status: '异常', quota: 0, proxy_enabled: true },
]

function wrap(props: Partial<Parameters<typeof ChatGptAccountsSection>[0]> = {}) {
  const inst = i18n.createInstance()
  inst.use(initReactI18next).init({
    resources: { zh: { translation: zhTranslation } },
    lng: 'zh',
    fallbackLng: 'zh',
    interpolation: { escapeValue: false },
  })
  const onChanged = vi.fn().mockResolvedValue(undefined)
  const onNotice = vi.fn()
  render(
    <I18nextProvider i18n={inst}>
      <ChatGptAccountsSection
        accounts={accounts}
        isAdmin
        onChanged={onChanged}
        onNotice={onNotice}
        {...props}
      />
    </I18nextProvider>,
  )
  return { onChanged, onNotice }
}

describe('ChatGptAccountsSection', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockApi.post.mockResolvedValue({ refreshed: 1, errors: [], removed: 1 })
    mockApi.patch.mockResolvedValue({})
  })

  it('summarises the pool like chatgpt2api: totals by status and usable quota', () => {
    wrap()
    expect(screen.getByTestId('chatgpt-stat-total')).toHaveTextContent('3')
    expect(screen.getByTestId('chatgpt-stat-active')).toHaveTextContent('1')
    expect(screen.getByTestId('chatgpt-stat-limited')).toHaveTextContent('1')
    expect(screen.getByTestId('chatgpt-stat-abnormal')).toHaveTextContent('1')
    expect(screen.getByTestId('chatgpt-stat-quota')).toHaveTextContent('30')
  })

  it('filters by status, type and email search', () => {
    wrap()
    fireEvent.change(screen.getByTestId('chatgpt-pool-filter-status'), { target: { value: '异常' } })
    expect(screen.queryByTestId('chatgpt-account-token:a1')).toBeNull()
    expect(screen.getByTestId('chatgpt-account-token:c3')).toBeVisible()

    fireEvent.change(screen.getByTestId('chatgpt-pool-filter-status'), { target: { value: 'all' } })
    fireEvent.change(screen.getByTestId('chatgpt-pool-filter-type'), { target: { value: 'free' } })
    expect(screen.getByTestId('chatgpt-account-token:b2')).toBeVisible()
    expect(screen.queryByTestId('chatgpt-account-token:c3')).toBeNull()

    fireEvent.change(screen.getByTestId('chatgpt-pool-filter-type'), { target: { value: 'all' } })
    fireEvent.change(screen.getByTestId('chatgpt-pool-search'), { target: { value: 'gamma' } })
    expect(screen.getByTestId('chatgpt-account-token:c3')).toBeVisible()
    expect(screen.queryByTestId('chatgpt-account-token:a1')).toBeNull()
  })

  it('switches between list and card views', () => {
    wrap()
    expect(screen.getByRole('table')).toBeVisible()
    fireEvent.click(screen.getByTestId('chatgpt-pool-view-cards'))
    expect(screen.queryByRole('table')).toBeNull()
    expect(screen.getByTestId('chatgpt-account-token:a1')).toBeVisible()
  })

  it('refreshes only the selected accounts', async () => {
    wrap()
    fireEvent.click(screen.getByTestId('chatgpt-account-select-token:a1'))
    fireEvent.click(screen.getByTestId('chatgpt-account-select-token:c3'))
    fireEvent.click(screen.getByTestId('chatgpt-pool-refresh-selected'))
    await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith(
      '/api/chatgpt-core/accounts/refresh',
      { token_ids: ['token:a1', 'token:c3'] },
    ))
  })

  it('removes all abnormal accounts after confirming', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)
    wrap()
    fireEvent.click(screen.getByTestId('chatgpt-pool-remove-abnormal'))
    await waitFor(() => expect(mockApi.post).toHaveBeenCalledWith(
      '/api/chatgpt-core/accounts/delete',
      { token_ids: ['token:c3'] },
    ))
    confirmSpy.mockRestore()
  })

  it('copies a token through the admin reveal route, never from the list', async () => {
    mockApi.revealSecret.mockResolvedValue({ value: 'plain-token' })
    copyText.mockResolvedValue(true)
    const { onNotice } = wrap()
    fireEvent.click(screen.getByTestId('chatgpt-account-copy-token:a1'))
    await waitFor(() => expect(copyText).toHaveBeenCalledWith('plain-token'))
    expect(mockApi.revealSecret).toHaveBeenCalledWith('chatgpt_account', 'token:a1', 'access_token')
    await waitFor(() => expect(onNotice).toHaveBeenCalledWith({ ok: true, text: 'Token 已复制' }))
  })

  it('reports a refused clipboard instead of claiming success', async () => {
    mockApi.revealSecret.mockResolvedValue({ value: 'plain-token' })
    copyText.mockResolvedValue(false)
    const { onNotice } = wrap()
    fireEvent.click(screen.getByTestId('chatgpt-account-copy-token:a1'))
    await waitFor(() => expect(onNotice).toHaveBeenCalledWith(
      expect.objectContaining({ ok: false }),
    ))
  })

  it('exports the selected accounts as one CPA JSON file', async () => {
    mockApi.revealSecret.mockImplementation(async (_r: string, id: string) => ({
      value: JSON.stringify({ access_token: `tok-${id}`, email: `${id}@example.com`, type: 'codex' }),
    }))
    const blobs: Blob[] = []
    const original = { create: URL.createObjectURL, revoke: URL.revokeObjectURL }
    URL.createObjectURL = (blob: Blob) => { blobs.push(blob); return 'blob:x' }
    URL.revokeObjectURL = () => {}
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    wrap()
    fireEvent.click(screen.getByTestId('chatgpt-account-select-token:a1'))
    fireEvent.click(screen.getByTestId('chatgpt-account-select-token:b2'))
    fireEvent.click(screen.getByTestId('chatgpt-pool-export'))
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1))
    expect(mockApi.revealSecret).toHaveBeenCalledTimes(2)
    expect(blobs).toHaveLength(1)
    const text = await new Promise<string>(resolve => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result))
      reader.readAsText(blobs[0])
    })
    const records = JSON.parse(text)
    expect(records).toHaveLength(2)
    expect(records[0].access_token).toBe('tok-token:a1')
    click.mockRestore()
    URL.createObjectURL = original.create
    URL.revokeObjectURL = original.revoke
  })

  it('edits an account and sends only the changed fields', async () => {
    const { onChanged } = wrap()
    fireEvent.click(screen.getByTestId('chatgpt-account-edit-token:a1'))
    const dialog = screen.getByTestId('chatgpt-account-edit')
    fireEvent.change(within(dialog).getByTestId('chatgpt-edit-status'), { target: { value: '禁用' } })
    fireEvent.click(within(dialog).getByTestId('chatgpt-edit-proxy-enabled'))
    fireEvent.change(within(dialog).getByTestId('chatgpt-edit-proxy'), {
      target: { value: 'socks5://proxy.example.com:1080' },
    })
    fireEvent.click(within(dialog).getByTestId('chatgpt-edit-save'))
    await waitFor(() => expect(mockApi.patch).toHaveBeenCalledWith(
      '/api/chatgpt-core/accounts/token%3Aa1',
      { status: '禁用', proxy_enabled: true, proxy: 'socks5://proxy.example.com:1080' },
    ))
    await waitFor(() => expect(onChanged).toHaveBeenCalled())
  })

  it('refuses to save an edit with no changes', () => {
    wrap()
    fireEvent.click(screen.getByTestId('chatgpt-account-edit-token:a1'))
    fireEvent.click(screen.getByTestId('chatgpt-edit-save'))
    expect(mockApi.patch).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('还没有检测到改动')
  })

  it('hides every action for a non-admin', () => {
    wrap({ isAdmin: false })
    expect(screen.queryByTestId('chatgpt-pool-refresh')).toBeNull()
    expect(screen.queryByTestId('chatgpt-account-copy-token:a1')).toBeNull()
    expect(screen.queryByTestId('chatgpt-account-select-token:a1')).toBeNull()
  })

  it('renders status confidence labels and numeric restore timestamps', () => {
    const richAccounts: PoolAccount[] = [
      { token_id: 'token:v1', email: 'v1@example.com', status: '正常', status_confidence: 'verified', health_status: 'alive', quota: 5 },
      { token_id: 'token:inv', email: 'inv@example.com', status: '异常', status_confidence: 'verified', health_status: 'deactivated', quota: 0 },
      { token_id: 'token:st', email: 'st@example.com', status: '正常', status_confidence: 'stale', quota: 2 },
      { token_id: 'token:cd', email: 'cd@example.com', status: '限流', status_confidence: 'cooldown', quota: 0, restore_at: Math.floor(Date.now() / 1000) + 7200 },
      { token_id: 'token:unv', email: 'unv@example.com', status: '正常', status_confidence: 'unverified', quota: 1 },
    ]
    wrap({ accounts: richAccounts })
    expect(screen.getByText('上游已验证')).toBeVisible()
    expect(screen.getByText('已确认失效')).toBeVisible()
    expect(screen.getByText('授权已过期')).toBeVisible()
    expect(screen.getByText('冷却中')).toBeVisible()
    expect(screen.getByText('未验证')).toBeVisible()
    expect(screen.getByText(/小时后恢复/)).toBeVisible()
  })
})
