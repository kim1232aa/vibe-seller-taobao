import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'

type Filters = { kind: string; status: string; model: string; start_date: string; end_date: string }
interface LogItem {
  id: string
  kind: 'call' | 'account'
  account_id: string | null
  account_email: string | null
  started_at: string
  gateway: string
  model: string
  operation: string
  status: 'success' | 'failed'
  duration_ms: number
  http_status: number | null
  error_summary: string | null
}
interface LogList { items: LogItem[]; total: number }
type LogDetail = LogItem & (
  | { kind: 'call'; request_summary: {
    prompt_chars: number
    prompt_truncated: boolean
    reference_count: number
    size: string | null
  } }
  | { kind: 'account'; request_summary: {
    account_type: string
    account_status: string
    quota: number | null
  } }
)

const ENDPOINT = '/api/request-logs'
const PAGE_SIZE = 20
const EMPTY_FILTERS = { kind: '', status: '', model: '', start_date: '', end_date: '' }
const fieldClass = 'w-full rounded border border-gray-300 bg-white px-2 py-1.5 text-sm text-gray-900'
const buttonClass = 'rounded border border-gray-300 px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50 disabled:opacity-40'

function useLogData<T>(url: string, version = 0) {
  const [result, setResult] = useState<{
    url: string; version: number; value?: T; failed?: boolean
  }>()
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    api.get(url, { signal }).then((value: T) => {
      if (!signal.aborted) setResult({ url, version, value })
    }).catch(() => {
      if (!signal.aborted) setResult({ url, version, failed: true })
    })
    return () => controller.abort()
  }, [url, version])
  return result?.url === url && result.version === version ? result : undefined
}

function displayTime(value: string) {
  return value.slice(0, 19).replace('T', ' ')
}

export function RequestLogsPanel() {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<Filters>(EMPTY_FILTERS)
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS)
  const [page, setPage] = useState(1)
  const [version, setVersion] = useState(0)
  const [detailId, setDetailId] = useState<string | null>(null)
  const badRange = !!(draft.start_date && draft.end_date && draft.start_date > draft.end_date)
  const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) })
  for (const [key, value] of Object.entries(filters)) {
    if (value) params.set(key, value)
  }
  const result = useLogData<LogList>(`${ENDPOINT}?${params}`, version)
  const pages = Math.max(1, Math.ceil((result?.value?.total ?? 0) / PAGE_SIZE))

  function update(key: keyof Filters, value: string) {
    setDraft(previous => ({ ...previous, [key]: value }))
  }

  function apply(event: FormEvent) {
    event.preventDefault()
    if (badRange) return
    setFilters({ ...draft, model: draft.kind === 'account' ? '' : draft.model.trim() })
    setPage(1)
    setVersion(current => current + 1)
  }

  return (
    <section className="min-w-0 space-y-4 rounded-lg border border-gray-200 bg-white p-4">
      <header>
        <h3 className="text-sm font-semibold">{t('settings.tab_requestLogs')}</h3>
        <p className="mt-1 text-xs text-gray-600">{t('requestLogs.description')}</p>
      </header>
      <div role="search" aria-label={t('requestLogs.filters')}>
        <form onSubmit={apply} className="flex flex-wrap items-end gap-3">
          <label className="space-y-1 text-xs text-gray-700">
            <span>{t('requestLogs.kind')}</span>
            <select name="kind" value={draft.kind} onChange={e => update('kind', e.target.value)} className={fieldClass}>
              <option value="">{t('requestLogs.allKinds')}</option>
              <option value="call">{t('requestLogs.kinds.call')}</option>
              <option value="account">{t('requestLogs.kinds.account')}</option>
            </select>
          </label>
          <label className="space-y-1 text-xs text-gray-700">
            <span>{t('requestLogs.status')}</span>
            <select name="status" value={draft.status} onChange={e => update('status', e.target.value)} className={fieldClass}>
              <option value="">{t('requestLogs.allStatuses')}</option>
              <option value="success">{t('requestLogs.success')}</option>
              <option value="failed">{t('requestLogs.failed')}</option>
            </select>
          </label>
          <label className="min-w-48 flex-1 space-y-1 text-xs text-gray-700">
            <span>{t('requestLogs.model')}</span>
            <input name="model" value={draft.model} maxLength={160} disabled={draft.kind === 'account'} onChange={e => update('model', e.target.value)} className={fieldClass} />
          </label>
          <label className="space-y-1 text-xs text-gray-700">
            <span>{t('requestLogs.startDate')}</span>
            <input name="start_date" type="date" value={draft.start_date} onChange={e => update('start_date', e.target.value)} className={fieldClass} />
          </label>
          <label className="space-y-1 text-xs text-gray-700">
            <span>{t('requestLogs.endDate')}</span>
            <input name="end_date" type="date" value={draft.end_date} onChange={e => update('end_date', e.target.value)} className={fieldClass} />
          </label>
          <button type="submit" disabled={badRange} className="rounded bg-indigo-600 px-3 py-1.5 text-sm text-white hover:bg-indigo-700 disabled:opacity-40">
            {t('requestLogs.apply')}
          </button>
          <button type="button" onClick={() => setVersion(current => current + 1)} className={buttonClass}>
            {t('requestLogs.refresh')}
          </button>
        </form>
      </div>
      {badRange && <p role="alert" className="text-sm text-red-700">{t('requestLogs.badRange')}</p>}
      {!result ? (
        <p role="status" className="py-5 text-sm text-gray-600">{t('common.loading')}</p>
      ) : result.failed ? (
        <p role="alert" className="py-5 text-sm text-red-700">{t('requestLogs.listFailed')}</p>
      ) : result.value && (
        <>
          {result.value.items.length ? (
            <div className="overflow-x-auto rounded-md border border-gray-200" tabIndex={0} role="region" aria-label={t('requestLogs.table')}>
              <table className="w-full text-left text-sm">
                <thead className="bg-gray-50 text-xs font-semibold text-gray-700">
                  <tr>{['time', 'kind', 'account', 'gateway', 'model', 'operation', 'status', 'duration', 'error', 'actions'].map(key => (
                    <th key={key} scope="col" className="px-3 py-2 whitespace-nowrap">{t(`requestLogs.${key}`)}</th>
                  ))}</tr>
                </thead>
                <tbody className="divide-y divide-gray-100">
                  {result.value.items.map(row => (
                    <tr key={row.id}>
                      <td className="whitespace-nowrap px-3 py-2 tabular-nums">
                        <time dateTime={row.started_at}>{displayTime(row.started_at)}</time>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2">{t(`requestLogs.kinds.${row.kind}`)}</td>
                      <td className="whitespace-nowrap px-3 py-2">
                        {row.account_email || row.account_id || '—'}
                        {row.account_email && row.account_id && (
                          <span className="block text-xs text-gray-600">{row.account_id}</span>
                        )}
                      </td>
                      <td className="max-w-40 break-all px-3 py-2">{row.gateway}</td>
                      <td className="max-w-56 break-all px-3 py-2">{row.model || '—'}</td>
                      <td className="px-3 py-2">{t(`requestLogs.operations.${row.operation}`)}</td>
                      <td className="whitespace-nowrap px-3 py-2">
                        <span className={row.status === 'failed' ? 'text-red-700' : 'text-emerald-700'}>
                          {t(`requestLogs.${row.status}`)}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2 tabular-nums">{row.kind === 'call' ? t('requestLogs.millis', { count: row.duration_ms }) : '—'}</td>
                      <td className="px-3 py-2">{row.error_summary ? t(`requestLogs.errors.${row.error_summary}`) : '—'}</td>
                      <td className="px-3 py-2">
                        <button type="button" className="whitespace-nowrap rounded px-1.5 py-1 text-indigo-700 hover:bg-indigo-50" onClick={() => setDetailId(row.id)}>
                          {t('requestLogs.viewDetail')}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p role="status" className="py-5 text-center text-sm text-gray-600">{t('requestLogs.empty')}</p>
          )}
          {(pages > 1 || page > 1) && (
            <nav aria-label={t('requestLogs.pagination')} className="flex flex-wrap items-center justify-end gap-2 text-xs text-gray-600">
              <button type="button" disabled={page === 1} onClick={() => setPage(p => p - 1)} className={buttonClass}>{t('requestLogs.previous')}</button>
              <span>{t('requestLogs.page', { page, pages })}</span>
              <button type="button" disabled={page >= pages} onClick={() => setPage(p => p + 1)} className={buttonClass}>{t('requestLogs.next')}</button>
            </nav>
          )}
        </>
      )}
      {detailId && <RequestDetail id={detailId} onClose={() => setDetailId(null)} />}
    </section>
  )
}

function RequestDetail({ id, onClose }: { id: string; onClose: () => void }) {
  const { t, i18n } = useTranslation()
  const result = useLogData<LogDetail>(`${ENDPOINT}/${encodeURIComponent(id)}`)
  const row = result?.value
  const titleId = useId()
  const ref = useRef<HTMLDialogElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const dialog = ref.current
    const previous = document.activeElement
    if (!dialog) return
    if (typeof dialog.showModal === 'function') dialog.showModal()
    else dialog.setAttribute('open', '')
    closeRef.current?.focus()
    return () => {
      if (typeof dialog.close === 'function') dialog.close()
      else dialog.removeAttribute('open')
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus()
    }
  }, [])

  return (
    <dialog
      ref={ref} aria-labelledby={titleId} aria-modal="true"
      onCancel={event => { event.preventDefault(); onClose() }}
      onKeyDown={event => {
        if (event.key === 'Escape') { event.preventDefault(); onClose() }
      }}
      className="fixed inset-y-0 right-0 left-auto m-0 h-dvh max-h-dvh w-full max-w-lg overflow-y-auto border-l border-gray-200 bg-white p-0 text-gray-900 shadow-xl backdrop:bg-black/40"
    >
      <div className="flex items-center justify-between gap-3 border-b border-gray-200 p-4">
        <h3 id={titleId} className="font-semibold">{t('requestLogs.details')}</h3>
        <button ref={closeRef} type="button" onClick={onClose} className={buttonClass}>{t('common.close')}</button>
      </div>
      <div className="space-y-4 p-4 text-sm">
        {!result ? (
          <p role="status">{t('common.loading')}</p>
        ) : result.failed ? (
          <p role="alert" className="text-red-700">{t('requestLogs.detailFailed')}</p>
        ) : row && (
          <>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 break-all">
              <dt>{t('requestLogs.time')}</dt><dd><time dateTime={row.started_at}>{displayTime(row.started_at)}</time></dd>
              <dt>{t('requestLogs.kind')}</dt><dd>{t(`requestLogs.kinds.${row.kind}`)}</dd>
              <dt>{t('requestLogs.gateway')}</dt><dd>{row.gateway}</dd>
              {row.kind === 'call' && <><dt>{t('requestLogs.model')}</dt><dd>{row.model}</dd></>}
              <dt>{t('requestLogs.operation')}</dt><dd>{t(`requestLogs.operations.${row.operation}`)}</dd>
              <dt>{t('requestLogs.status')}</dt><dd>{t(`requestLogs.${row.status}`)}</dd>
              {row.kind === 'call' && <>
                <dt>{t('requestLogs.duration')}</dt><dd>{t('requestLogs.millis', { count: row.duration_ms })}</dd>
                <dt>{t('requestLogs.httpStatus')}</dt><dd>{row.http_status ?? '—'}</dd>
              </>}
              {row.error_summary && <><dt>{t('requestLogs.error')}</dt><dd>{t(`requestLogs.errors.${row.error_summary}`)}</dd></>}
            </dl>
            {row.kind === 'account' ? (
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 rounded-md border border-gray-200 bg-gray-50 p-3">
                <dt>{t('requestLogs.account')}</dt><dd>{row.account_email || '—'}</dd>
                <dt>{t('requestLogs.accountId')}</dt><dd>{row.account_id || '—'}</dd>
                <dt>{t('requestLogs.accountType')}</dt><dd>{row.request_summary.account_type || '—'}</dd>
                <dt>{t('requestLogs.accountStatus')}</dt><dd>{row.request_summary.account_status ? t(`requestLogs.accountStates.${row.request_summary.account_status}`) : '—'}</dd>
                <dt>{t('requestLogs.accountQuota')}</dt><dd>{row.request_summary.quota ?? '—'}</dd>
              </dl>
            ) : (
              <div className="space-y-2 rounded-md border border-gray-200 bg-gray-50 p-3">
                <h4 className="font-medium">{t('requestLogs.summary')}</h4>
                <p className="text-xs text-gray-600">{t('requestLogs.summaryHint')}</p>
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
                  <dt>{t('requestLogs.promptChars')}</dt>
                  <dd>{row.request_summary.prompt_chars?.toLocaleString(i18n.language) ?? '—'}{row.request_summary.prompt_truncated ? '+' : ''}</dd>
                  <dt>{t('requestLogs.references')}</dt><dd>{row.request_summary.reference_count ?? '—'}</dd>
                  <dt>{t('requestLogs.size')}</dt><dd>{row.request_summary.size ?? '—'}</dd>
                </dl>
              </div>
            )}
          </>
        )}
      </div>
    </dialog>
  )
}
