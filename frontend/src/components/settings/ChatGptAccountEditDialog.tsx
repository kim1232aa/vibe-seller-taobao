import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'
import { ModalShell } from '../ui'
import { ACCOUNT_STATUSES, type PoolAccount } from './chatgptPoolTypes'

const ACCOUNT_TYPES = ['Plus', 'Pro', 'Team', 'free']

export function ChatGptAccountEditDialog({
  account,
  onClose,
  onSaved,
}: {
  account: PoolAccount
  onClose: () => void
  onSaved: (message: string) => void
}) {
  const { t } = useTranslation()
  const [status, setStatus] = useState(account.status || '正常')
  const [type, setType] = useState(account.type || 'free')
  const [quota, setQuota] = useState(String(account.quota ?? 0))
  const [proxyEnabled, setProxyEnabled] = useState(Boolean(account.proxy_enabled))
  const [proxy, setProxy] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const save = async () => {
    const changes: Record<string, unknown> = {}
    if (status !== account.status) changes.status = status
    if (type !== account.type) changes.type = type
    const quotaValue = Math.max(0, Number(quota) || 0)
    if (quotaValue !== (account.quota ?? 0)) changes.quota = quotaValue
    if (proxyEnabled !== Boolean(account.proxy_enabled)) {
      changes.proxy_enabled = proxyEnabled
    }
    if (proxy.trim()) changes.proxy = proxy.trim()
    if (Object.keys(changes).length === 0) {
      setError(t('chatgptPool.editNoChange', '还没有检测到改动，请修改后再保存'))
      return
    }
    setBusy(true)
    setError('')
    try {
      await api.patch(
        `/api/chatgpt-core/accounts/${encodeURIComponent(account.token_id)}`,
        changes,
      )
      onSaved(t('chatgptPool.editSaved', '账号已更新'))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const inputClass = 'mt-1 w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm bg-white'
  return (
    <ModalShell>
      <div data-testid="chatgpt-account-edit" className="p-5 space-y-4 overflow-y-auto">
        <div>
          <h3 className="font-semibold text-sm">{t('chatgptPool.editTitle', '编辑账号')}</h3>
          <p className="text-xs text-gray-500 mt-1">
            {account.email || account.token_id}
            {' · '}
            {t('chatgptPool.editHint', '手动修改账号状态，并可为这个账号单独指定代理。')}
          </p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <label className="text-xs text-gray-600">
            {t('chatgptPool.colStatus', '状态')}
            <select data-testid="chatgpt-edit-status" value={status}
              onChange={e => setStatus(e.target.value)} className={inputClass}>
              {ACCOUNT_STATUSES.map(s => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
          <label className="text-xs text-gray-600">
            {t('chatgptPool.accountType')}
            <select data-testid="chatgpt-edit-type" value={type}
              onChange={e => setType(e.target.value)} className={inputClass}>
              {[...new Set([...ACCOUNT_TYPES, type])].map(v => (
                <option key={v} value={v}>{v}</option>
              ))}
            </select>
          </label>
          <label className="text-xs text-gray-600">
            {t('chatgptPool.colQuota', '剩余额度')}
            <input data-testid="chatgpt-edit-quota" type="number" min={0} step={1}
              value={quota} onChange={e => setQuota(e.target.value)} className={inputClass} />
          </label>
        </div>
        <div className="rounded-lg border border-gray-200 p-3 space-y-2">
          <label className="flex items-center gap-2 text-xs text-gray-700">
            <input data-testid="chatgpt-edit-proxy-enabled" type="checkbox"
              checked={proxyEnabled} onChange={e => setProxyEnabled(e.target.checked)} />
            {t('chatgptPool.editProxyEnabled', '这个账号走独立代理')}
          </label>
          <input data-testid="chatgpt-edit-proxy" value={proxy}
            onChange={e => setProxy(e.target.value)}
            placeholder={
              account.proxy_enabled
                ? t('chatgptPool.editProxyKeep', '留空保持现有代理')
                : 'http://host:port 或 socks5://host:port'
            }
            className="w-full px-3 py-1.5 border border-gray-300 rounded-lg text-sm" />
          <p className="text-[11px] text-gray-400">
            {t('chatgptPool.editProxyHint', '关闭时使用号池全局代理；开启后这个账号的请求优先走这里填写的代理。')}
          </p>
        </div>
        {error && (
          <p role="alert" className="text-xs text-red-600">{error}</p>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose}
            className="px-4 py-2 text-sm rounded-lg border border-gray-300 hover:bg-gray-50">
            {t('common.cancel')}
          </button>
          <button type="button" data-testid="chatgpt-edit-save" disabled={busy}
            onClick={() => void save()}
            className="px-4 py-2 bg-indigo-600 text-white text-sm rounded-lg hover:bg-indigo-700 disabled:opacity-40">
            {busy ? t('common.saving') : t('chatgptPool.editSave', '保存修改')}
          </button>
        </div>
      </div>
    </ModalShell>
  )
}
