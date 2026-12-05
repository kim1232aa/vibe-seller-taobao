import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'
import { SecretReveal } from '../SecretReveal'
import { ChatGptAccountsSection } from './ChatGptAccountsSection'
import type { PoolAccount } from './chatgptPoolTypes'

interface PoolApi {
  enabled: boolean
  account_route_strategy: string
  image_account_concurrency: number
  default_cooldown_seconds: number
  refresh_account_interval_minutes?: number
  abnormal_account_cleanup_interval_minutes?: number
  auto_remove_invalid_accounts?: boolean
  auto_remove_rate_limited_accounts?: boolean
  maintenance_running?: boolean
  route_strategies: string[]
  account_count: number
  available_count: number
  limited_count: number
  abnormal_count: number
  plus_available: boolean
  data_dir_ready: boolean
  relay_configured: boolean
  curl_cffi_available: boolean
  curl_cffi_message: string
  same_conv_available: boolean
  same_conv_reason: string
  api: {
    enabled: boolean
    base_url: string
    default_model: string
    api_key_set: boolean
    api_key_masked: string
  }
}

interface PoolForm {
  enabled: boolean
  strategy: string
  concurrency: number
  cooldown: number
  refreshMinutes: number
  cleanupMinutes: number
  removeInvalid: boolean
  removeLimited: boolean
  relayEnabled: boolean
  relayUrl: string
  relayModel: string
}

export function ChatGptPoolPanel({ isAdmin }: { isAdmin: boolean }) {
  const { t } = useTranslation()
  if (!isAdmin) return <p role="status" className="p-4 text-sm text-gray-600">{t('chatgptPool.adminOnly', '仅管理员可以查看账号池')}</p>
  return <AdminPoolPanel isAdmin={isAdmin} />
}

function AdminPoolPanel({ isAdmin }: { isAdmin: boolean }) {
  const { t } = useTranslation()
  const [status, setStatus] = useState<PoolApi | null>(null)
  const [accounts, setAccounts] = useState<PoolAccount[]>([])
  const [tokens, setTokens] = useState('')
  const [accountType, setAccountType] = useState('Plus')
  const [refreshAfterAdd, setRefreshAfterAdd] = useState(true)
  const [relayKey, setRelayKey] = useState('')
  const [form, setForm] = useState<PoolForm>({
    enabled: false,
    strategy: 'round_robin',
    concurrency: 1,
    cooldown: 300,
    refreshMinutes: 30,
    cleanupMinutes: 30,
    removeInvalid: false,
    removeLimited: false,
    relayEnabled: false,
    relayUrl: '',
    relayModel: 'auto',
  })
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const [statusRes, accountRes] = await Promise.all([
        api.get('/api/chatgpt-core/status') as Promise<PoolApi>,
        api.get('/api/chatgpt-core/accounts') as Promise<{ accounts: PoolAccount[] }>,
      ])
      setStatus(statusRes)
      setAccounts(accountRes.accounts ?? [])
      setForm({
        enabled: statusRes.enabled,
        strategy: statusRes.account_route_strategy || 'round_robin',
        concurrency: statusRes.image_account_concurrency,
        cooldown: statusRes.default_cooldown_seconds,
        refreshMinutes: statusRes.refresh_account_interval_minutes ?? 30,
        cleanupMinutes: statusRes.abnormal_account_cleanup_interval_minutes ?? 30,
        removeInvalid: statusRes.auto_remove_invalid_accounts ?? false,
        removeLimited: statusRes.auto_remove_rate_limited_accounts ?? false,
        relayEnabled: statusRes.api?.enabled ?? false,
        relayUrl: statusRes.api?.base_url ?? '',
        relayModel: statusRes.api?.default_model ?? 'auto',
      })
    } catch (e) {
      setNotice({ ok: false, text: e instanceof Error ? e.message : String(e) })
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const run = async (key: string, action: () => Promise<unknown>) => {
    setBusy(key)
    setNotice(null)
    try {
      await action()
      await load()
    } catch (e) {
      setNotice({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy('')
    }
  }

  const saveConfig = () => run('config', async () => {
    await api.post('/api/chatgpt-core/config', {
      enabled: form.enabled,
      account_route_strategy: form.strategy,
      image_account_concurrency: form.concurrency,
      default_cooldown_seconds: form.cooldown,
      refresh_account_interval_minutes: form.refreshMinutes,
      abnormal_account_cleanup_interval_minutes: form.cleanupMinutes,
      auto_remove_invalid_accounts: form.removeInvalid,
      auto_remove_rate_limited_accounts: form.removeLimited,
      api: {
        enabled: form.relayEnabled,
        base_url: form.relayUrl.trim(),
        default_model: form.relayModel.trim() || 'auto',
        api_key: relayKey.trim(),
      },
    })
    setRelayKey('')
    setNotice({ ok: true, text: t('chatgptPool.saved') })
  })

  const addAccounts = () => run('add', async () => {
    const result = await api.post('/api/chatgpt-core/accounts', {
      tokens,
      type: accountType,
      ...(refreshAfterAdd ? { refresh: true } : {}),
    }) as {
      added?: number
      skipped?: number
      refreshed?: number
      errors?: unknown[]
    }
    setTokens('')
    const failed = result.errors?.length ?? 0
    const added = t('chatgptPool.added', {
      added: result.added ?? 0,
      skipped: result.skipped ?? 0,
    })
    setNotice({
      ok: failed === 0,
      text: refreshAfterAdd
        ? `${added} ${t('chatgptPool.addedRefreshed', '已刷新 {{refreshed}} 个，{{failed}} 个失败。', {
            refreshed: result.refreshed ?? 0,
            failed,
          })}`
        : added,
    })
  })

  const ready = Boolean(
    status?.enabled && status?.curl_cffi_available && status?.plus_available,
  )
  const stateKey = !status?.enabled
    ? 'disabled'
    : !status?.curl_cffi_available
      ? 'missingDependency'
      : !status?.plus_available
        ? 'noAccount'
        : 'ready'
  const relayInvalid = form.relayEnabled && (
    !form.relayUrl.trim() || (!relayKey.trim() && !status?.api?.api_key_set)
  )
  return (
    <section
      data-testid="chatgpt-pool-panel"
      className="bg-white rounded-lg border border-gray-200 p-4 space-y-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="font-semibold text-sm">{t('chatgptPool.title')}</h3>
          <p className="text-xs text-gray-500 mt-1">{t('chatgptPool.hint')}</p>
        </div>
        <span
          data-testid="chatgpt-pool-status"
          className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs border ${
            ready
              ? 'bg-emerald-50 border-emerald-200 text-emerald-700'
              : 'bg-gray-50 border-gray-200 text-gray-600'
          }`}
        >
          <span className={`w-2 h-2 rounded-full ${ready ? 'bg-emerald-500' : 'bg-gray-400'}`} />
          {t(`chatgptPool.state_${stateKey}`)}
        </span>
      </div>

      {status && !status.curl_cffi_available && (
        <p data-testid="chatgpt-pool-curl-warning" role="alert"
          className="text-xs px-3 py-2 rounded-lg border border-amber-200 bg-amber-50 text-amber-800">
          {status.curl_cffi_message || t('chatgptPool.curlMissing')}
        </p>
      )}
      {status?.enabled && !status.plus_available && (
        <p data-testid="chatgpt-pool-plus-warning" role="alert"
          className="text-xs px-3 py-2 rounded-lg border border-amber-200 bg-amber-50 text-amber-800">
          {t('chatgptPool.plusMissing')}
        </p>
      )}
      {status?.enabled && status.same_conv_reason && (
        <p data-testid="chatgpt-pool-reason" className="text-[11px] text-gray-500 break-all">
          {status.same_conv_reason}
        </p>
      )}

      {isAdmin && (
        <div className="space-y-3">
          <label className="flex items-center gap-3 text-sm text-gray-700 cursor-pointer">
            <input
              data-testid="chatgpt-pool-enabled"
              type="checkbox"
              className="sr-only peer"
              checked={form.enabled}
              onChange={e => setForm({ ...form, enabled: e.target.checked })}
            />
            <span className="w-10 h-5 bg-gray-300 rounded-full relative transition-colors peer-checked:bg-indigo-600">
              <span className={`absolute top-0.5 left-0.5 w-4 h-4 bg-white rounded-full transition-transform ${form.enabled ? 'translate-x-5' : ''}`} />
            </span>
            {t('chatgptPool.enabled')}
          </label>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <label className="text-xs text-gray-600">
              {t('chatgptPool.strategy')}
              <select
                data-testid="chatgpt-pool-strategy"
                value={form.strategy}
                onChange={e => setForm({ ...form, strategy: e.target.value })}
                className="mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm bg-white"
              >
                {(status?.route_strategies ?? ['round_robin', 'smart', 'plus_first', 'plus_only', 'free_only']).map(v => (
                  <option key={v} value={v}>{v}</option>
                ))}
              </select>
            </label>
            <label className="text-xs text-gray-600">
              {t('chatgptPool.concurrency')}
              <input
                data-testid="chatgpt-pool-concurrency"
                type="number" min={1} step={1} value={form.concurrency}
                onChange={e => setForm({ ...form, concurrency: Number(e.target.value) })}
                className="mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm"
              />
            </label>
            <label className="text-xs text-gray-600">
              {t('chatgptPool.cooldown')}
              <input
                data-testid="chatgpt-pool-cooldown"
                type="number" min={0} step={1} value={form.cooldown}
                onChange={e => setForm({ ...form, cooldown: Number(e.target.value) })}
                className="mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm"
              />
            </label>
          </div>
          <fieldset className="rounded-lg border border-gray-200 p-3 text-xs text-gray-700 space-y-2">
            <legend className="px-1 font-medium">{t('chatgptPool.maintenanceTitle', '周期健康维护')}</legend>
            {status && (
              <p className="text-gray-500" aria-live="polite">
                {status.maintenance_running
                  ? t('chatgptPool.maintenanceRunning', '后台维护运行中')
                  : t('chatgptPool.maintenanceStopped', '后台维护已停止')}
              </p>
            )}
            <div className="grid gap-2 sm:grid-cols-2">
              <label>
                {t('chatgptPool.refreshMinutes', '账号刷新间隔（分钟）')}
                <input type="number" min={1} max={525600} step={1} value={form.refreshMinutes || ''}
                  onChange={e => setForm({ ...form, refreshMinutes: Number(e.target.value) })}
                  className="mt-1 w-full rounded-lg border border-gray-300 px-3 py-1.5" />
              </label>
              <label>
                {t('chatgptPool.cleanupMinutes', '失效账号清理间隔（分钟）')}
                <input type="number" min={1} max={525600} step={1} value={form.cleanupMinutes || ''}
                  onChange={e => setForm({ ...form, cleanupMinutes: Number(e.target.value) })}
                  className="mt-1 w-full rounded-lg border border-gray-300 px-3 py-1.5" />
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={form.removeInvalid}
                  onChange={e => setForm({ ...form, removeInvalid: e.target.checked })} />
                {t('chatgptPool.removeInvalidAuto', '自动移除已确认失效的账号')}
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={form.removeLimited}
                  onChange={e => setForm({ ...form, removeLimited: e.target.checked })} />
                {t('chatgptPool.removeLimitedAuto', '自动移除限流账号')}
              </label>
            </div>
            <p className="text-gray-500">{t('chatgptPool.maintenanceHint', '启用号池后会定时检查待刷新账号。启用自动移除后，被移除的账号需要重新导入。')}</p>
          </fieldset>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            <label className="text-xs text-gray-600">
              {t('chatgptPool.relayUrl')}
              <input
                data-testid="chatgpt-pool-relay-url"
                type="url" value={form.relayUrl}
                onChange={e => setForm({ ...form, relayUrl: e.target.value })}
                placeholder="https://relay.example.com"
                className="mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm"
              />
            </label>
            <label className="text-xs text-gray-600">
              {t('chatgptPool.relayModel','中转默认模型')}
              <input
                data-testid="chatgpt-pool-relay-model"
                value={form.relayModel}
                onChange={e => setForm({ ...form, relayModel: e.target.value })}
                placeholder="auto"
                className="mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm"
              />
            </label>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            <div className="text-xs text-gray-600">
              <label>{t('chatgptPool.relayKey')}</label>
              <div className="flex items-center gap-1.5 mt-1">
                <input
                  data-testid="chatgpt-pool-relay-key"
                  type="password" value={relayKey}
                  onChange={e => setRelayKey(e.target.value)}
                  placeholder={
                    status?.api?.api_key_set
                      ? `${t('chatgptPool.keepKey')} (${status.api.api_key_masked})`
                      : t('chatgptPool.relayKeyPlaceholder')
                  }
                  className="flex-1 px-3 py-1.5 border border-gray-300 rounded-lg text-sm"
                />
                {isAdmin && status?.api?.api_key_set && (
                  <SecretReveal resource="chatgpt_core" field="api_key" compact />
                )}
              </div>
            </div>
          </div>
          <label className="flex items-center gap-2 text-xs text-gray-600">
            <input
              data-testid="chatgpt-pool-relay-enabled"
              type="checkbox" checked={form.relayEnabled}
              onChange={e => setForm({ ...form, relayEnabled: e.target.checked })}
            />
            {t('chatgptPool.relayEnabled')}
          </label>
          {relayInvalid && (
            <p data-testid="chatgpt-pool-relay-error" role="alert" className="text-xs text-red-600">
              {t('chatgptPool.relayRequired','启用中转前请填写 API 地址和密钥（或先保存密钥）。')}
            </p>
          )}
          <div className="flex items-center gap-3">
            <button
              type="button" data-testid="chatgpt-pool-save"
              disabled={busy === 'config' || relayInvalid} onClick={() => void saveConfig()}
              className="px-4 py-2 bg-indigo-600 text-white text-sm rounded-lg hover:bg-indigo-700 disabled:opacity-40"
            >
              {busy === 'config'
                ? t('common.saving')
                : form.enabled
                  ? t('chatgptPool.saveEnabled','保存并启用')
                  : t('chatgptPool.saveDisabled','保存设置')}
            </button>
            <span className="text-[11px] text-gray-400">{t('chatgptPool.saveHint')}</span>
          </div>
        </div>
      )}

      {isAdmin && (
        <div className="border-t border-gray-100 pt-3 space-y-2">
          <div className="flex flex-wrap items-end gap-2">
            <label className="text-xs text-gray-600 flex-1 min-w-[16rem]">
              {t('chatgptPool.tokensLabel')}
              <textarea
                data-testid="chatgpt-pool-tokens"
                rows={3} value={tokens}
                onChange={e => setTokens(e.target.value)}
                placeholder={t('chatgptPool.tokensPlaceholder')}
                className="mt-1 w-full px-3 py-2 border border-gray-300 rounded-lg text-xs font-mono"
              />
            </label>
            <label className="text-xs text-gray-600">
              {t('chatgptPool.accountType')}
              <select
                data-testid="chatgpt-pool-account-type"
                value={accountType}
                onChange={e => setAccountType(e.target.value)}
                className="mt-1 block px-3 py-2 border border-gray-300 rounded-lg text-sm bg-white"
              >
                <option value="Plus">Plus</option>
                <option value="Pro">Pro</option>
                <option value="Team">Team</option>
                <option value="free">free</option>
              </select>
            </label>
            <button
              type="button" data-testid="chatgpt-pool-add"
              disabled={busy === 'add' || !tokens.trim()} onClick={() => void addAccounts()}
              className="px-4 py-2 bg-indigo-600 text-white text-sm rounded-lg hover:bg-indigo-700 disabled:opacity-40"
            >
              {busy === 'add' ? t('common.loading') : t('chatgptPool.add')}
            </button>
          </div>
          <label className="flex items-center gap-2 text-xs text-gray-600">
            <input
              data-testid="chatgpt-pool-refresh-after-add"
              type="checkbox" checked={refreshAfterAdd}
              onChange={e => setRefreshAfterAdd(e.target.checked)}
            />
            {t('chatgptPool.refreshAfterAdd', '导入后立即刷新这些账号的额度（会访问 ChatGPT）')}
          </label>
        </div>
      )}

      <div className="border-t border-gray-100 pt-3">
        <h4 className="text-xs font-medium text-gray-600 mb-2">{t('chatgptPool.accountsTitle','账号列表')}</h4>
        <ChatGptAccountsSection
          accounts={accounts}
          isAdmin={isAdmin}
          onChanged={load}
          onNotice={setNotice}
        />
      </div>

      {notice && (
        <p role={notice.ok ? 'status' : 'alert'} data-testid="chatgpt-pool-notice"
          className={`text-xs rounded-md px-2.5 py-1.5 border ${notice.ok ? 'text-emerald-700 bg-emerald-50 border-emerald-200' : 'text-red-700 bg-red-50 border-red-200'}`}>
          {notice.text}
        </p>
      )}
    </section>
  )
}
