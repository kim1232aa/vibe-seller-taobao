import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createInstance } from 'i18next'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import en from '../i18n/locales/en/translation.json'
import zh from '../i18n/locales/zh/translation.json'
import type { AuthUser } from '../types'
import { SettingsView, type SettingsTab } from '../views/SettingsView'
import { parseNav, settingsTabToSlug } from '../lib/route'

const user: AuthUser = {
  id: 'demo-admin', username: 'demo', email: null, role: 'admin', is_active: true,
  avatar_url: null, plan_mode_default: false, debug_mode: false,
  default_profile_id: 'default', sync_profile_to_schedules: false, created_at: '',
}
const row = {
  id: 'demo-failed', kind: 'call', operation: 'image_generate',
  started_at: '2026-02-02T00:00:00.000+08:00', time_zone: 'Asia/Shanghai',
  gateway: 'demo-edge', model: 'demo/image-model', status: 'failed',
  http_status: 429, error_summary: 'rate_limited', duration_ms: 32,
}

async function openSettings(lng: 'en' | 'zh', options?: { authRequired?: boolean, role?: string }) {
  const i18n = createInstance()
  await i18n.use(initReactI18next).init({
    lng, resources: { en: { translation: en }, zh: { translation: zh } },
  })
  const setSettingsTab = vi.fn<(tab: SettingsTab) => void>()
  const noop = () => {}
  render(<I18nextProvider i18n={i18n}>
    <SettingsView
      currentUser={{ ...user, role: options?.role ?? 'admin' }}
      settingsTab={parseNav('/settings/request-logs').settingsTab}
      setSettingsTab={setSettingsTab}
      allUsers={[]} showAddUser={false} setShowAddUser={noop}
      newUserForm={{ username: '', email: '', password: '', role: '' }}
      setNewUserForm={noop} createUser={noop} deleteUser={noop}
      profiles={[]} setEditingProfile={noop} setShowProfileModal={noop}
      setCurrentUser={noop} setSelectedProfileId={noop} deleteProfile={noop}
      emailAccounts={[]} loadEmailAccounts={noop} stores={[]} loadStores={noop}
      authRequired={options?.authRequired ?? true} setAuthRequired={noop} loadUsers={noop}
    />
  </I18nextProvider>)
  return setSettingsTab
}

function respond(resolver: (url: URL) => unknown) {
  vi.stubGlobal('fetch', vi.fn(async (input: string) => {
    const url = new URL(input, 'http://test')
    return Response.json(resolver(url))
  }))
}

afterEach(() => vi.unstubAllGlobals())

describe('Settings → Request logs', () => {
  it('renders list, applies status/model/Shanghai dates, pages, and reads the drawer detail', async () => {
    respond(url => {
      if (url.pathname === '/api/request-logs/demo-failed') {
        return { ...row, request_summary: {
          prompt_chars: 1000, prompt_truncated: true, reference_count: 2, size: '1024x1024',
        } }
      }
      const q = url.searchParams
      const filter = q.get('status') === 'failed' && q.get('model') === 'demo/image'
        && q.get('start_date') === '2026-02-02' && q.get('end_date') === '2026-02-03'
      if (Number(q.get('page')) === 2) {
        return { items: [{ ...row, id: 'page-two', model: 'demo/older' }], total: 21 }
      }
      return {
        items: filter ? [row] : [row, { ...row, id: 'success', model: 'demo/other',
          started_at: '2026-02-01T23:59:00.000+08:00',
          status: 'success', http_status: 200, error_summary: null }],
        total: filter ? 1 : 21,
      }
    })
    const actions = userEvent.setup()
    const selectTab = await openSettings('en')
    await actions.click(screen.getByRole('button', { name: 'Request logs' }))
    expect(settingsTabToSlug(selectTab.mock.calls[0][0])).toBe('request-logs')
    expect(await screen.findByRole('cell', { name: 'demo/other' })).toBeVisible()
    expect(screen.getByText(/2026-02-02 00:00:00/)).toBeVisible()
    await actions.click(screen.getByRole('button', { name: 'Next page' }))
    expect(await screen.findByRole('cell', { name: 'demo/older' })).toBeVisible()
    await actions.selectOptions(screen.getByLabelText('Status'), 'failed')
    await actions.type(screen.getByLabelText('Model', { exact: true }), 'demo/image')
    await actions.type(screen.getByLabelText('Start date'), '2026-02-02')
    await actions.type(screen.getByLabelText('End date'), '2026-02-03')
    await actions.click(screen.getByRole('button', { name: 'Apply filters' }))
    expect(await screen.findByRole('cell', { name: 'demo/image-model' })).toBeVisible()
    expect(screen.queryByRole('cell', { name: 'demo/older' })).not.toBeInTheDocument()
    expect(screen.queryByRole('cell', { name: 'demo/other' })).not.toBeInTheDocument()
    const details = screen.getByRole('button', { name: 'View details' })
    await actions.click(details)
    const drawer = await screen.findByRole('dialog', { name: 'Request details' })
    expect(await within(drawer).findByText('Gateway rate limited the request')).toBeVisible()
    expect(within(drawer).getByText('1024x1024')).toBeVisible()
    expect(within(drawer).getByText('1,000+')).toBeVisible()
    await actions.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(details).toHaveFocus()
  })

  it('filters by log type and shows the masked account in account details', async () => {
    const account = {
      ...row,
      id: 'demo-account', kind: 'account', operation: 'account_refresh',
      gateway: 'chatgpt-pool', model: '', http_status: null,
      status: 'success', error_summary: null, duration_ms: 0,
      account_id: 'token:1234567890', account_email: 'a***@e***.com',
    }
    respond(url => {
      if (url.pathname === '/api/request-logs/demo-account') {
        return { ...account, request_summary: {
          account_id: account.account_id, account_email: account.account_email,
          account_type: 'Plus', account_status: '正常', quota: 7,
        } }
      }
      const kind = url.searchParams.get('kind')
      const items = kind === 'account'
        ? (url.searchParams.has('model') ? [] : [account])
        : kind === 'call' ? [row] : [row, account]
      return { items, total: items.length }
    })
    const actions = userEvent.setup()
    await openSettings('en')
    expect(await screen.findByText('a***@e***.com')).toBeVisible()
    expect(screen.getByRole('columnheader', { name: 'Account' })).toBeVisible()
    await actions.type(screen.getByLabelText('Model', { exact: true }), 'demo/image')
    await actions.selectOptions(screen.getByLabelText('Log type'), 'account')
    await actions.click(screen.getByRole('button', { name: 'Apply filters' }))
    expect(await screen.findByText('Refresh account quota')).toBeVisible()
    expect(screen.queryByText('demo/image-model')).not.toBeInTheDocument()
    await actions.click(screen.getByRole('button', { name: 'View details' }))
    const drawer = screen.getByRole('dialog', { name: 'Request details' })
    expect(await within(drawer).findByText('Plus')).toBeVisible()
    expect(within(drawer).getByText('7')).toBeVisible()
    expect(within(drawer).queryByText('Prompt characters')).not.toBeInTheDocument()
    await actions.keyboard('{Escape}')
    await actions.selectOptions(screen.getByLabelText('Log type'), 'call')
    await actions.click(screen.getByRole('button', { name: 'Apply filters' }))
    expect(await screen.findByText('demo/image-model')).toBeVisible()
    expect(screen.queryByText('a***@e***.com')).not.toBeInTheDocument()
  })

  it('has a Chinese empty state and explains the timezone', async () => {
    respond(() => ({ items: [], total: 0 }))
    await openSettings('zh')
    expect(screen.getByRole('button', { name: '请求日志' })).toBeVisible()
    expect(screen.getByLabelText('开始日期')).toBeVisible()
    expect(await screen.findByText('没有符合条件的请求日志')).toBeVisible()
    expect(screen.getByText(/Asia\/Shanghai/)).toBeVisible()
  })

  it('does not load logs for the no-auth default admin', async () => {
    const fetcher = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    await openSettings('en', { authRequired: false })
    expect(screen.getByText('Enable sign-in in Account settings, then sign in as an administrator to view request logs.')).toBeVisible()
    expect(fetcher).not.toHaveBeenCalled()
  })

  it('does not offer logs to a non-admin', async () => {
    const fetcher = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    await openSettings('en', { role: 'user' })
    expect(screen.queryByRole('button', { name: 'Request logs' })).not.toBeInTheDocument()
    expect(fetcher).not.toHaveBeenCalled()
  })
})
