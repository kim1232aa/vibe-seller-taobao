import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, revealSecret } from '../../api'
import { copyText } from '../../lib/clipboard'
import { ChatGptAccountEditDialog } from './ChatGptAccountEditDialog'
import {
  ACCOUNT_STATUSES,
  downloadText,
  formatRestoreAt,
  quotaLabel,
  quotaPercent,
  quotaSummary,
  type PoolAccount,
} from './chatgptPoolTypes'

type Notice = { ok: boolean; text: string }
type RefreshResult = { refreshed?: number; errors?: { error?: string }[] }

const PAGE_SIZES = [10, 20, 50]

const STATUS_STYLE: Record<string, string> = {
  正常: 'bg-emerald-50 text-emerald-700',
  限流: 'bg-amber-50 text-amber-700',
  待刷新: 'bg-amber-50 text-amber-700',
  异常: 'bg-red-50 text-red-700',
  禁用: 'bg-gray-100 text-gray-500',
}

export function ChatGptAccountsSection({
  accounts,
  isAdmin,
  onChanged,
  onNotice,
}: {
  accounts: PoolAccount[]
  isAdmin: boolean
  onChanged: () => Promise<void>
  onNotice: (notice: Notice) => void
}) {
  const { t } = useTranslation()
  const [statusFilter, setStatusFilter] = useState('all')
  const [typeFilter, setTypeFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [view, setView] = useState<'list' | 'cards'>('list')
  const [pageSize, setPageSize] = useState(10)
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState('')
  const [editing, setEditing] = useState<PoolAccount | null>(null)

  const summary = useMemo(() => {
    const count = (s: string) => accounts.filter(a => a.status === s).length
    return [
      { key: 'total', label: t('chatgptPool.statTotal', '账号总数'), value: String(accounts.length), tone: 'text-gray-900' },
      { key: 'active', label: t('chatgptPool.statActive', '可用'), value: String(count('正常')), tone: 'text-emerald-600' },
      { key: 'limited', label: t('chatgptPool.statLimited', '限流 / 待刷新'), value: String(count('限流') + count('待刷新')), tone: 'text-amber-600' },
      { key: 'abnormal', label: t('chatgptPool.statAbnormal', '异常'), value: String(count('异常')), tone: 'text-red-600' },
      { key: 'disabled', label: t('chatgptPool.statDisabled', '禁用'), value: String(count('禁用')), tone: 'text-gray-500' },
      { key: 'quota', label: t('chatgptPool.statQuota', '可用额度'), value: quotaSummary(accounts), tone: 'text-indigo-600' },
    ]
  }, [accounts, t])

  const types = useMemo(
    () => [...new Set(accounts.map(a => a.type || 'free'))],
    [accounts],
  )
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return accounts.filter(a =>
      (statusFilter === 'all' || a.status === statusFilter)
      && (typeFilter === 'all' || (a.type || 'free') === typeFilter)
      && (!q || String(a.email || '').toLowerCase().includes(q)
        || a.token_id.toLowerCase().includes(q)),
    )
  }, [accounts, query, statusFilter, typeFilter])

  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize))
  const safePage = Math.min(page, pageCount)
  const start = (safePage - 1) * pageSize
  const rows = filtered.slice(start, start + pageSize)
  const selectedSet = new Set(selected)
  const liveSelected = accounts.filter(a => selectedSet.has(a.token_id)).map(a => a.token_id)
  const abnormalIds = accounts.filter(a => a.status === '异常').map(a => a.token_id)
  const allRowsSelected = rows.length > 0 && rows.every(r => selectedSet.has(r.token_id))

  const run = async (key: string, action: () => Promise<Notice | void>) => {
    setBusy(key)
    try {
      const notice = await action()
      await onChanged()
      if (notice) onNotice(notice)
    } catch (e) {
      onNotice({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy('')
    }
  }

  const refresh = (ids: string[], key: string) => run(key, async () => {
    const result = await api.post('/api/chatgpt-core/accounts/refresh', { token_ids: ids }) as RefreshResult
    const failed = result.errors?.length ?? 0
    const first = result.errors?.[0]?.error
    return failed
      ? {
          ok: false,
          text: t('chatgptPool.refreshPartial', '已刷新 {{refreshed}} 个，{{failed}} 个失败', {
            refreshed: result.refreshed ?? 0, failed,
          }) + (first ? `：${first}` : ''),
        }
      : { ok: true, text: t('chatgptPool.refreshed', '已刷新 {{count}} 个账号', { count: result.refreshed ?? 0 }) }
  })

  const remove = (ids: string[], key: string) => {
    if (ids.length === 0) return
    if (!confirm(t('chatgptPool.confirmDelete', '确定删除这 {{count}} 个账号？删除后需重新导入 token。', { count: ids.length }))) return
    void run(key, async () => {
      const result = await api.post('/api/chatgpt-core/accounts/delete', { token_ids: ids }) as { removed?: number }
      setSelected(prev => prev.filter(id => !ids.includes(id)))
      return { ok: true, text: t('chatgptPool.deletedCount', '已删除 {{count}} 个账号', { count: result.removed ?? 0 }) }
    })
  }

  const copyToken = (id: string) => run(`copy:${id}`, async () => {
    const res = await revealSecret('chatgpt_account', id, 'access_token')
    const ok = await copyText(res.value)
    return ok
      ? { ok: true, text: t('chatgptPool.tokenCopied', 'Token 已复制') }
      : { ok: false, text: t('chatgptPool.copyFailed', '复制失败，浏览器拒绝了剪贴板') }
  })

  const exportAccounts = (ids: string[], key: string) => run(key, async () => {
    const records = []
    for (const id of ids) {
      const res = await revealSecret('chatgpt_account', id, 'export')
      records.push(JSON.parse(res.value))
    }
    const single = records.length === 1
    const stamp = Date.now()
    const email = String(records[0]?.email || 'unknown').replace('@', '_at_').replace(/\+/g, '_plus_')
    downloadText(
      single ? `codex-${email}.json` : `accounts-${stamp}.json`,
      JSON.stringify(single ? records[0] : records, null, 2),
      'application/json;charset=utf-8',
    )
    return { ok: true, text: t('chatgptPool.exported', '已导出 {{count}} 个账号', { count: records.length }) }
  })

  const toggle = (id: string) => setSelected(prev =>
    prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id],
  )
  const togglePage = () => setSelected(prev => allRowsSelected
    ? prev.filter(id => !rows.some(r => r.token_id === id))
    : [...new Set([...prev, ...rows.map(r => r.token_id)])],
  )

  const btn = 'px-2.5 py-1 text-xs rounded border border-gray-300 text-gray-700 hover:bg-gray-50 disabled:opacity-40'
  const iconBtn = 'px-2 py-1 text-xs rounded text-gray-600 hover:bg-gray-100 disabled:opacity-40'
  const selectClass = 'px-2.5 py-1.5 border border-gray-300 rounded-lg text-xs bg-white'

  const actions = (a: PoolAccount) => isAdmin && (
    <div className="flex flex-wrap items-center gap-0.5">
      <button type="button" className={iconBtn} disabled={busy === `copy:${a.token_id}`}
        data-testid={`chatgpt-account-copy-${a.token_id}`} onClick={() => void copyToken(a.token_id)}>
        {t('chatgptPool.copyToken', '复制 Token')}
      </button>
      <button type="button" className={iconBtn}
        data-testid={`chatgpt-account-edit-${a.token_id}`} onClick={() => setEditing(a)}>
        {t('common.edit')}
      </button>
      <button type="button" className={iconBtn} disabled={busy === `refresh:${a.token_id}`}
        data-testid={`chatgpt-account-refresh-${a.token_id}`}
        onClick={() => void refresh([a.token_id], `refresh:${a.token_id}`)}>
        {busy === `refresh:${a.token_id}` ? t('common.loading') : t('chatgptPool.refreshOne', '刷新额度')}
      </button>
      <button type="button" className={iconBtn} disabled={busy === `export:${a.token_id}`}
        data-testid={`chatgpt-account-export-${a.token_id}`}
        onClick={() => void exportAccounts([a.token_id], `export:${a.token_id}`)}>
        {t('chatgptPool.exportOne', '导出 JSON')}
      </button>
      <button type="button" className={`${iconBtn} text-red-600 hover:bg-red-50`}
        disabled={busy === `delete:${a.token_id}`}
        data-testid={`chatgpt-account-delete-${a.token_id}`}
        onClick={() => remove([a.token_id], `delete:${a.token_id}`)}>
        {t('common.delete')}
      </button>
    </div>
  )

  const quotaCell = (a: PoolAccount) => {
    const pct = quotaPercent(a)
    return (
      <div className="min-w-[6rem]">
        <div className="text-xs text-gray-700 tabular-nums">{quotaLabel(a)}</div>
        {pct !== null && (
          <div className="mt-1 h-1.5 w-full rounded-full bg-gray-100 overflow-hidden">
            <div className={`h-full rounded-full ${pct > 50 ? 'bg-emerald-500' : pct > 20 ? 'bg-amber-500' : 'bg-red-500'}`}
              style={{ width: `${pct}%` }} />
          </div>
        )}
      </div>
    )
  }

  const restoreCell = (a: PoolAccount) => {
    const r = formatRestoreAt(a.restore_at)
    if (!r) return <span className="text-gray-300">—</span>
    const hours = Math.ceil(r.remainingMs / 3_600_000)
    return (
      <span className="text-[11px] text-gray-500">
        {r.absolute}
        <span className="block text-gray-400">
          {r.remainingMs > 0
            ? t('chatgptPool.restoreIn', '约 {{hours}} 小时后恢复', { hours })
            : t('chatgptPool.restoreDue', '已到恢复时间')}
        </span>
      </span>
    )
  }

  const statusBadge = (a: PoolAccount) => {
    const confidence = a.status_confidence ?? 'unverified'
    const label = {
      verified: a.health_status === 'deactivated'
        ? t('chatgptPool.healthInvalid', '已确认失效')
        : t('chatgptPool.healthVerified', '上游已验证'),
      unverified: t('chatgptPool.healthUnverified', '未验证'),
      stale: t('chatgptPool.healthStale', '授权已过期'),
      cooldown: t('chatgptPool.healthCooldown', '冷却中'),
      disabled: '',
    }[confidence]
    return (
      <span className="inline-flex flex-wrap items-center gap-1">
        <span className={`text-[11px] px-1.5 py-0.5 rounded whitespace-nowrap ${STATUS_STYLE[a.status || '正常'] || STATUS_STYLE['异常']}`}>
          {a.status || '正常'}
        </span>
        {label && <span className="text-[11px] text-gray-600">{label}</span>}
      </span>
    )
  }

  return (
    <div data-testid="chatgpt-pool-accounts" className="space-y-3">
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2">
        {summary.map(card => (
          <div key={card.key} data-testid={`chatgpt-stat-${card.key}`}
            className="rounded-lg border border-gray-200 bg-gray-50 px-3 py-2">
            <div className="text-[11px] text-gray-500">{card.label}</div>
            <div className={`text-lg font-semibold tabular-nums ${card.tone}`}>{card.value}</div>
          </div>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <input data-testid="chatgpt-pool-search" value={query}
          onChange={e => { setQuery(e.target.value); setPage(1) }}
          placeholder={t('chatgptPool.search', '搜索邮箱或账号编号')}
          className="flex-1 min-w-[12rem] px-3 py-1.5 border border-gray-300 rounded-lg text-xs" />
        <select data-testid="chatgpt-pool-filter-status" value={statusFilter}
          onChange={e => { setStatusFilter(e.target.value); setPage(1) }} className={selectClass}>
          <option value="all">{t('chatgptPool.allStatus', '全部状态')}</option>
          {ACCOUNT_STATUSES.map(s => <option key={s} value={s}>{s}</option>)}
        </select>
        <select data-testid="chatgpt-pool-filter-type" value={typeFilter}
          onChange={e => { setTypeFilter(e.target.value); setPage(1) }} className={selectClass}>
          <option value="all">{t('chatgptPool.allTypes', '全部类型')}</option>
          {types.map(v => <option key={v} value={v}>{v}</option>)}
        </select>
        <div className="inline-flex rounded-lg border border-gray-200 p-0.5">
          {(['list', 'cards'] as const).map(v => (
            <button key={v} type="button" data-testid={`chatgpt-pool-view-${v}`}
              onClick={() => setView(v)}
              className={`px-2.5 py-1 text-xs rounded-md ${view === v ? 'bg-gray-100 text-gray-800' : 'text-gray-400 hover:text-gray-600'}`}>
              {v === 'list' ? t('chatgptPool.viewList', '列表') : t('chatgptPool.viewCards', '卡片')}
            </button>
          ))}
        </div>
      </div>

      {isAdmin && (
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className={btn} data-testid="chatgpt-pool-refresh"
            disabled={busy === 'refresh' || accounts.length === 0}
            onClick={() => void refresh([], 'refresh')}>
            {busy === 'refresh' ? t('common.loading') : t('chatgptPool.refreshAll', '同步全部额度')}
          </button>
          <button type="button" className={btn} data-testid="chatgpt-pool-refresh-selected"
            disabled={busy === 'refresh-selected' || liveSelected.length === 0}
            onClick={() => void refresh(liveSelected, 'refresh-selected')}>
            {t('chatgptPool.refreshSelected', '同步选中额度')}
          </button>
          <button type="button" className={btn} data-testid="chatgpt-pool-export"
            disabled={busy === 'export' || accounts.length === 0}
            onClick={() => void exportAccounts(
              liveSelected.length ? liveSelected : accounts.map(a => a.token_id), 'export',
            )}>
            {liveSelected.length
              ? t('chatgptPool.exportSelected', '导出选中（{{count}}）', { count: liveSelected.length })
              : t('chatgptPool.exportAll', '导出全部')}
          </button>
          <button type="button" className={`${btn} border-red-200 text-red-600 hover:bg-red-50`}
            data-testid="chatgpt-pool-remove-abnormal"
            disabled={busy === 'remove-abnormal' || abnormalIds.length === 0}
            onClick={() => remove(abnormalIds, 'remove-abnormal')}>
            {t('chatgptPool.removeAbnormal', '移除异常账号（{{count}}）', { count: abnormalIds.length })}
          </button>
          <button type="button" className={`${btn} border-red-200 text-red-600 hover:bg-red-50`}
            data-testid="chatgpt-pool-delete-selected"
            disabled={busy === 'delete-selected' || liveSelected.length === 0}
            onClick={() => remove(liveSelected, 'delete-selected')}>
            {t('chatgptPool.deleteSelected', '删除所选')}
          </button>
          {liveSelected.length > 0 && (
            <span className="text-xs text-gray-500">
              {t('chatgptPool.selectedCount', '已选 {{count}} 个', { count: liveSelected.length })}
            </span>
          )}
        </div>
      )}

      {accounts.length === 0 ? (
        <p className="text-xs text-gray-500 py-6 text-center">{t('chatgptPool.empty')}</p>
      ) : rows.length === 0 ? (
        <p className="text-xs text-gray-500 py-6 text-center">
          {t('chatgptPool.noMatch', '没有符合筛选条件的账号，换个条件试试。')}
        </p>
      ) : view === 'list' ? (
        <div className="overflow-x-auto rounded-lg border border-gray-200">
          <table className="w-full min-w-[880px] text-left text-xs">
            <thead className="bg-gray-50 text-gray-500">
              <tr>
                {isAdmin && (
                  <th className="px-3 py-2 w-8">
                    <input type="checkbox" data-testid="chatgpt-pool-select-page"
                      aria-label={t('chatgptPool.selectPage', '全选本页')}
                      checked={allRowsSelected} onChange={togglePage} />
                  </th>
                )}
                <th className="px-3 py-2 font-medium">{t('chatgptPool.colAccount', '账号')}</th>
                <th className="px-3 py-2 font-medium">{t('chatgptPool.accountType')}</th>
                <th className="px-3 py-2 font-medium">{t('chatgptPool.colStatus', '状态')}</th>
                <th className="px-3 py-2 font-medium">{t('chatgptPool.colQuota', '剩余额度')}</th>
                <th className="px-3 py-2 font-medium">{t('chatgptPool.colProxy', '代理')}</th>
                <th className="px-3 py-2 font-medium">{t('chatgptPool.colRestore', '恢复时间')}</th>
                <th className="px-3 py-2 font-medium">{t('chatgptPool.colResult', '成功 / 失败')}</th>
                {isAdmin && <th className="px-3 py-2 font-medium">{t('chatgptPool.colActions', '操作')}</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {rows.map(a => (
                <tr key={a.token_id} data-testid={`chatgpt-account-${a.token_id}`} className="align-top">
                  {isAdmin && (
                    <td className="px-3 py-2">
                      <input type="checkbox" data-testid={`chatgpt-account-select-${a.token_id}`}
                        checked={selectedSet.has(a.token_id)} onChange={() => toggle(a.token_id)} />
                    </td>
                  )}
                  <td className="px-3 py-2">
                    <div className="text-gray-800 break-all">{a.email || '—'}</div>
                    <code className="text-[11px] text-gray-400">{a.token_id}</code>
                  </td>
                  <td className="px-3 py-2">
                    <span className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-600">{a.type || 'free'}</span>
                  </td>
                  <td className="px-3 py-2">{statusBadge(a)}</td>
                  <td className="px-3 py-2">{quotaCell(a)}</td>
                  <td className="px-3 py-2 text-gray-500">
                    {a.proxy_enabled ? t('chatgptPool.proxyOwn', '独立') : t('chatgptPool.proxyGlobal', '全局')}
                  </td>
                  <td className="px-3 py-2">{restoreCell(a)}</td>
                  <td className="px-3 py-2 tabular-nums text-gray-600">
                    {a.success ?? 0} / {a.fail ?? 0}
                  </td>
                  {isAdmin && <td className="px-3 py-2">{actions(a)}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
          {rows.map(a => (
            <div key={a.token_id} data-testid={`chatgpt-account-${a.token_id}`}
              className="rounded-lg border border-gray-200 p-3 space-y-2">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="text-sm text-gray-800 break-all">{a.email || '—'}</div>
                  <code className="text-[11px] text-gray-400">{a.token_id}</code>
                </div>
                {isAdmin && (
                  <input type="checkbox" data-testid={`chatgpt-account-select-${a.token_id}`}
                    checked={selectedSet.has(a.token_id)} onChange={() => toggle(a.token_id)} />
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-600">{a.type || 'free'}</span>
                {statusBadge(a)}
                <span className="text-gray-400">
                  {a.proxy_enabled ? t('chatgptPool.proxyOwn', '独立') : t('chatgptPool.proxyGlobal', '全局')}
                  {t('chatgptPool.colProxy', '代理')}
                </span>
                <span className="text-gray-400 tabular-nums">
                  {t('chatgptPool.colResult', '成功 / 失败')} {a.success ?? 0} / {a.fail ?? 0}
                </span>
              </div>
              {quotaCell(a)}
              {restoreCell(a)}
              <div className="border-t border-gray-100 pt-2">{actions(a)}</div>
            </div>
          ))}
        </div>
      )}

      {filtered.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-gray-500">
          <span>
            {t('chatgptPool.pageInfo', '第 {{from}}–{{to}} 条，共 {{total}} 条', {
              from: start + 1, to: Math.min(start + pageSize, filtered.length), total: filtered.length,
            })}
          </span>
          <div className="flex items-center gap-1.5">
            <select value={pageSize} data-testid="chatgpt-pool-page-size"
              onChange={e => { setPageSize(Number(e.target.value)); setPage(1) }} className={selectClass}>
              {PAGE_SIZES.map(n => (
                <option key={n} value={n}>{t('chatgptPool.perPage', '每页 {{count}} 条', { count: n })}</option>
              ))}
            </select>
            <button type="button" className={btn} disabled={safePage <= 1}
              onClick={() => setPage(safePage - 1)}>{t('chatgptPool.prevPage', '上一页')}</button>
            <span className="tabular-nums">{safePage} / {pageCount}</span>
            <button type="button" className={btn} disabled={safePage >= pageCount}
              onClick={() => setPage(safePage + 1)}>{t('chatgptPool.nextPage', '下一页')}</button>
          </div>
        </div>
      )}

      {editing && (
        <ChatGptAccountEditDialog
          account={editing}
          onClose={() => setEditing(null)}
          onSaved={message => {
            setEditing(null)
            void onChanged().then(() => onNotice({ ok: true, text: message }))
          }}
        />
      )}
    </div>
  )
}
