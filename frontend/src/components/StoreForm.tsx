import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../api'
import type {
  ExternalBrowserMeta,
  ExternalBrowserOwnership,
  Store,
  ZiniaoAccount,
  ZiniaoBrowserProfile,
} from '../types'

type ExternalBrowserProbeStatus =
  | 'ready'
  | 'login_wall'
  | 'no_qianniu_page'
  | 'not_browser'
  | 'unreachable'
  | 'unsafe_endpoint'

interface ExternalBrowserPage {
  title: string
  url: string
  is_seller_page: boolean
  is_login_wall: boolean
}

export interface ExternalBrowserProbeResult {
  port: number
  host: string
  alive: boolean
  is_cdp_browser: boolean
  status: ExternalBrowserProbeStatus
  browser: string | null
  protocol_version: string | null
  ws_url_valid: boolean
  total_pages: number
  taobao_pages: ExternalBrowserPage[]
  has_qianniu_page: boolean
  login_wall_detected: boolean
  ownership: ExternalBrowserOwnership
  ownership_detail: {
    ownership: ExternalBrowserOwnership
    pid: number | null
    user_data_dir: string | null
    listen_address: string | null
    non_loopback_warning?: boolean
    remote_allow_origins_warning: boolean
    checked_at: string
  }
  error: string | null
}

interface ExternalBrowserBindResult {
  store_id: string
  external_cdp_port: number | null
  host: string | null
  ownership: ExternalBrowserOwnership
  meta: ExternalBrowserMeta | null
  active_session_source: 'managed' | 'external' | 'none'
  shadowed_by_managed: boolean
  probe: ExternalBrowserProbeResult
}

interface StoreFormProps {
  mode: 'create' | 'edit'
  initialValues?: Partial<Store>
  onSubmit: (data: {
    name: string
    browser_backend: string
    browser_config: Record<string, string>
    ziniao_account_id?: string
    browser_oauth?: string
    platforms: string[]
    countries: string[]
    platform_countries: Record<string, string[]>
  }) => void
  onCancel: () => void
  onExternalBrowserChanged?: () => void
  // Ziniao props (only needed for create mode)
  ziniaoAccounts?: ZiniaoAccount[]
  selectedZiniaoAccountId?: string
  setSelectedZiniaoAccountId?: (v: string) => void
  ziniaoBrowsers?: ZiniaoBrowserProfile[]
  selectedBrowserOauth?: string
  setSelectedBrowserOauth?: (v: string) => void
  fetchingBrowsers?: boolean
  browserFetchError?: string
  setBrowserFetchError?: (v: string) => void
  fetchBrowserProfiles?: (accountId: string) => void
  showAddAccount?: boolean
  setShowAddAccount?: (v: boolean) => void
  showAccountPassword?: boolean
  setShowAccountPassword?: React.Dispatch<React.SetStateAction<boolean>>
  editingAccountId?: string
  setEditingAccountId?: (v: string) => void
  newAccount?: { name: string; company: string; username: string; password: string }
  setNewAccount?: React.Dispatch<React.SetStateAction<{ name: string; company: string; username: string; password: string }>>
  createZiniaoAccount?: () => void
  updateZiniaoAccount?: () => void
  deleteZiniaoAccount?: (id: string) => void
}

export function StoreForm({
  mode,
  initialValues,
  onSubmit,
  onCancel,
  onExternalBrowserChanged,
  ...ziniaoProps
}: StoreFormProps) {
  const { t } = useTranslation()
  const [name, setName] = useState(initialValues?.name || '')
  const [backend] = useState(initialValues?.browser_backend || 'chrome')
  const [platforms, setPlatforms] = useState<string[]>(
    initialValues?.platforms || ['amazon']
  )
  const [showProxy, setShowProxy] = useState(
    !!(initialValues?.browser_config?.proxy_server || initialValues?.browser_config?.proxy_bypass)
  )
  const [proxyServer, setProxyServer] = useState(
    (initialValues?.browser_config?.proxy_server as string) || ''
  )
  const [proxyBypass, setProxyBypass] = useState(
    (initialValues?.browser_config?.proxy_bypass as string) || ''
  )
  const [extPortInput, setExtPortInput] = useState(
    initialValues?.external_cdp_port ? String(initialValues.external_cdp_port) : ''
  )
  const [boundPort, setBoundPort] = useState<number | null>(
    initialValues?.external_cdp_port ?? null
  )
  const [boundMeta, setBoundMeta] = useState<ExternalBrowserMeta | null>(
    initialValues?.external_cdp_meta ?? null
  )
  const [shadowedByManaged, setShadowedByManaged] = useState(false)
  const [probeResult, setProbeResult] = useState<ExternalBrowserProbeResult | null>(null)
  const [extLoading, setExtLoading] = useState<'probe' | 'bind' | 'unbind' | null>(null)
  const [extError, setExtError] = useState('')
  const [extNotice, setExtNotice] = useState('')

  const storeId = initialValues?.id
  const isTaobaoFamily = platforms.includes('taobao') || platforms.includes('tmall')

  const parseExternalPort = (): number | null => {
    const trimmed = extPortInput.trim()
    if (!/^\d+$/.test(trimmed)) {
      setExtError(t('stores.externalBrowser.invalidPort'))
      return null
    }
    const parsed = Number.parseInt(trimmed, 10)
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
      setExtError(t('stores.externalBrowser.invalidPort'))
      return null
    }
    return parsed
  }

  const ownershipBadgeClass = (owner: ExternalBrowserOwnership): string => {
    if (owner === 'mine') return 'bg-green-100 text-green-700'
    if (owner === 'other') return 'bg-blue-100 text-blue-700'
    return 'bg-amber-100 text-amber-800'
  }

  const probeStatusClass = (status: ExternalBrowserProbeResult['status']): string => {
    if (status === 'ready') return 'bg-green-100 text-green-800'
    if (status === 'login_wall' || status === 'no_qianniu_page') {
      return 'bg-amber-100 text-amber-800'
    }
    return 'bg-red-100 text-red-700'
  }

  const handleProbeExternal = async () => {
    if (!storeId) return
    setExtError('')
    setExtNotice('')
    const port = parseExternalPort()
    if (port === null) return
    setExtLoading('probe')
    try {
      const res: ExternalBrowserProbeResult = await api.post(
        `/api/stores/${storeId}/external-browser/probe`,
        { cdp_port: port }
      )
      setProbeResult(res)
    } catch (e) {
      setExtError(e instanceof Error ? e.message : String(e))
    } finally {
      setExtLoading(null)
    }
  }

  const handleBindExternal = async () => {
    if (!storeId) return
    setExtError('')
    setExtNotice('')
    const port = parseExternalPort()
    if (port === null) return
    setExtLoading('bind')
    try {
      const res: ExternalBrowserBindResult = await api.put(
        `/api/stores/${storeId}/external-browser`,
        { cdp_port: port }
      )
      setBoundPort(res.external_cdp_port)
      setBoundMeta(res.meta)
      setShadowedByManaged(res.shadowed_by_managed)
      setProbeResult(res.probe)
      onExternalBrowserChanged?.()
    } catch (e) {
      setExtError(e instanceof Error ? e.message : String(e))
    } finally {
      setExtLoading(null)
    }
  }

  const handleUnbindExternal = async () => {
    if (!storeId) return
    setExtError('')
    setExtNotice('')
    setExtLoading('unbind')
    try {
      const res: { message?: string } = await api.del(
        `/api/stores/${storeId}/external-browser`
      )
      setBoundPort(null)
      setBoundMeta(null)
      setShadowedByManaged(false)
      setProbeResult(null)
      setExtPortInput('')
      if (res?.message) setExtNotice(res.message)
      onExternalBrowserChanged?.()
    } catch (e) {
      setExtError(e instanceof Error ? e.message : String(e))
    } finally {
      setExtLoading(null)
    }
  }

  const handleSubmit = () => {
    if (!name.trim() || platforms.length === 0) return
    const bc: Record<string, string> = {}
    if (backend === 'chrome' && proxyServer.trim()) bc.proxy_server = proxyServer.trim()
    if (backend === 'chrome' && proxyBypass.trim()) bc.proxy_bypass = proxyBypass.trim()
    const platformCountries: Record<string, string[]> = { ...(initialValues?.platform_countries || {}) }
    if (platforms.includes('taobao') && !(platformCountries.taobao?.length)) platformCountries.taobao = ['CN']
    if (platforms.includes('tmall') && !(platformCountries.tmall?.length)) platformCountries.tmall = ['CN']
    const defaultCountries: string[] = []
    if (platforms.some(p => p === 'amazon' || p === 'noon')) defaultCountries.push('US')
    if (platforms.some(p => p === 'taobao' || p === 'tmall')) defaultCountries.push('CN')
    onSubmit({
      name: name.trim(),
      browser_backend: backend,
      browser_config: bc,
      platforms,
      countries: initialValues?.countries?.length ? initialValues.countries : defaultCountries,
      platform_countries: platformCountries,
      ...(backend === 'ziniao' && ziniaoProps.selectedZiniaoAccountId ? {
        ziniao_account_id: ziniaoProps.selectedZiniaoAccountId,
        browser_oauth: ziniaoProps.selectedBrowserOauth,
      } : {}),
    })
  }

  const submitDisabled = !name.trim() || platforms.length === 0

  // Per-backend label — don't show every anti-detect backend as "Ziniao".
  const backendLabel =
    backend === 'chrome'
      ? 'Chrome'
      : backend === 'yuehulian'
      ? `${t('tasks.yuehulian')} (${t('tasks.browserBackend')})`
      : `${t('tasks.ziniao')} (${t('tasks.browserBackend')})`

  return (
    <div className="space-y-3">
      <div>
        <label className="block text-xs font-medium text-gray-600 mb-1">{t('settings.storeName')}</label>
        <input
          value={name}
          onChange={e => setName(e.target.value)}
          onKeyDown={e => e.key === 'Enter' && !submitDisabled && backend === 'chrome' && handleSubmit()}
          placeholder={t('settings.storeName') + '...'}
          className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm"
          autoFocus
        />
      </div>

      <div>
        <label className="block text-xs font-medium text-gray-600 mb-1">{t('settings.storePlatforms')}</label>
        <div className="flex flex-wrap gap-2">
          {(['amazon', 'noon', 'taobao', 'tmall'] as const).map(p => (
            <button
              key={p}
              type="button"
              onClick={() =>
                setPlatforms(prev =>
                  prev.includes(p) ? prev.filter(x => x !== p) : [...prev, p]
                )
              }
              className={`px-3 py-1.5 rounded-lg text-xs font-medium border ${
                platforms.includes(p)
                  ? 'bg-indigo-600 text-white border-indigo-600'
                  : 'bg-white text-gray-600 border-gray-300 hover:border-indigo-400'
              }`}
            >
              {t(`settings.platform_${p}`)}
            </button>
          ))}
        </div>
        <p className="text-[10px] text-gray-400 mt-1">{t('settings.storePlatformsHint')}</p>
      </div>

      {mode === 'edit' && (
        <div>
          <label className="block text-xs font-medium text-gray-600 mb-1">{t('tasks.browserBackend')}</label>
          <div className="px-3 py-2 bg-gray-100 rounded-lg text-sm text-gray-600">
            {backendLabel}
            <span className="text-xs text-gray-400 ml-2">({t('stores.immutable')})</span>
          </div>
        </div>
      )}

      {mode === 'create' && (
        <div>
          <label className="block text-xs font-medium text-gray-600 mb-1">{t('tasks.browserBackend')}</label>
          <div className="px-3 py-2 bg-gray-100 rounded-lg text-sm text-gray-600">
            {backendLabel}
          </div>
        </div>
      )}

      {backend === 'chrome' && (
        <div>
          <label className="flex items-center gap-2 text-xs text-gray-600 cursor-pointer mb-1">
            <input
              type="checkbox"
              checked={showProxy}
              onChange={e => setShowProxy(e.target.checked)}
              className="rounded border-gray-300"
            />
            {t('settings.needProxy')}
          </label>
          {showProxy && (
            <div className="space-y-1">
              <input
                value={proxyServer}
                onChange={e => setProxyServer(e.target.value)}
                placeholder={`${t('settings.proxyServer')} (http://127.0.0.1:7890)`}
                className="w-full px-2 py-1.5 border border-gray-300 rounded text-xs"
              />
              <input
                value={proxyBypass}
                onChange={e => setProxyBypass(e.target.value)}
                placeholder={`${t('settings.proxyBypass')} (.amazon.com,.google.com)`}
                className="w-full px-2 py-1.5 border border-gray-300 rounded text-xs"
              />
              <p className="text-[10px] text-gray-400">{t('settings.proxyHint')}</p>
            </div>
          )}
        </div>
      )}

      {mode === 'edit' && backend === 'ziniao' && initialValues?.browser_oauth && (
        <div>
          <label className="block text-xs font-medium text-gray-600 mb-1">{t('settings.ziniaoSelectProfile')}</label>
          <div className="px-3 py-2 bg-gray-100 rounded-lg text-sm text-gray-600">
            {initialValues.browser_oauth}
            <span className="text-xs text-gray-400 ml-2">({t('stores.immutable')})</span>
          </div>
        </div>
      )}

      {mode === 'edit' && backend === 'yuehulian' && initialValues?.browser_oauth && (
        <div>
          <label className="block text-xs font-medium text-gray-600 mb-1">{t('settings.yuehulianSelectStore')}</label>
          <div className="px-3 py-2 bg-gray-100 rounded-lg text-sm text-gray-600">
            {initialValues.browser_oauth}
            <span className="text-xs text-gray-400 ml-2">({t('stores.immutable')})</span>
          </div>
        </div>
      )}

      {mode === 'edit' && storeId && isTaobaoFamily && (
        <div className="rounded-lg border border-gray-200 bg-gray-50 p-3 space-y-2.5">
          <div>
            <label
              htmlFor="external-cdp-port-input"
              className="block text-xs font-medium text-gray-700"
            >
              {t('stores.externalBrowser.title')}
            </label>
            <p className="text-[11px] text-gray-500 mt-0.5">
              {t('stores.externalBrowser.hint')}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center border border-gray-300 rounded-lg bg-white overflow-hidden">
              <span className="px-2 py-1.5 text-xs text-gray-500 bg-gray-100 border-r border-gray-200 font-mono">
                127.0.0.1:
              </span>
              <input
                id="external-cdp-port-input"
                type="number"
                min={1}
                max={65535}
                value={extPortInput}
                onChange={e => setExtPortInput(e.target.value)}
                placeholder={t('stores.externalBrowser.portPlaceholder')}
                className="w-28 px-2 py-1.5 text-xs font-mono focus:outline-none"
              />
            </div>
            <button
              type="button"
              onClick={handleProbeExternal}
              disabled={extLoading !== null || !extPortInput.trim()}
              className="px-3 py-1.5 text-xs font-medium border border-indigo-300 text-indigo-700 bg-white rounded-lg hover:bg-indigo-50 disabled:opacity-50"
            >
              {extLoading === 'probe'
                ? t('stores.externalBrowser.testing')
                : t('stores.externalBrowser.testConnection')}
            </button>
            <button
              type="button"
              onClick={handleBindExternal}
              disabled={extLoading !== null || !extPortInput.trim()}
              className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
            >
              {extLoading === 'bind'
                ? t('stores.externalBrowser.binding')
                : t('stores.externalBrowser.bindPort')}
            </button>
            {boundPort !== null && (
              <button
                type="button"
                onClick={handleUnbindExternal}
                disabled={extLoading !== null}
                className="px-3 py-1.5 text-xs font-medium border border-gray-300 text-gray-700 bg-white rounded-lg hover:bg-gray-100 disabled:opacity-50"
              >
                {extLoading === 'unbind'
                  ? t('stores.externalBrowser.unbinding')
                  : t('stores.externalBrowser.unbind')}
              </button>
            )}
          </div>

          {boundPort !== null && (
            <div className="rounded border border-indigo-100 bg-white p-2 text-xs space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-gray-700 font-mono">
                  {t('stores.externalBrowser.boundSummary', { port: boundPort })}
                </span>
                <span
                  className={`px-2 py-0.5 rounded-full text-[10px] font-medium ${ownershipBadgeClass(boundMeta?.ownership ?? 'unknown')}`}
                >
                  {t(`stores.externalBrowser.ownership_${boundMeta?.ownership ?? 'unknown'}`)}
                </span>
              </div>
              <div className="flex flex-wrap gap-3 text-[11px] text-gray-500">
                {boundMeta?.pid != null && (
                  <span>{t('stores.externalBrowser.pidLabel')}: {boundMeta.pid}</span>
                )}
                {boundMeta?.bound_at && (
                  <span>{t('stores.externalBrowser.boundAt')}: {boundMeta.bound_at}</span>
                )}
              </div>
              {boundMeta?.user_data_dir && (
                <div className="text-[11px] text-gray-500 break-all font-mono">
                  {t('stores.externalBrowser.profileDirLabel')}: {boundMeta.user_data_dir}
                </div>
              )}
              {shadowedByManaged && (
                <p className="text-[11px] text-amber-700">
                  {t('stores.externalBrowser.shadowedWarning')}
                </p>
              )}
            </div>
          )}

          {extError && (
            <div className="rounded bg-red-50 border border-red-200 p-2 text-xs text-red-700">
              {extError}
            </div>
          )}

          {extNotice && (
            <div className="rounded bg-blue-50 border border-blue-200 p-2 text-xs text-blue-700">
              {extNotice}
            </div>
          )}

          {probeResult && (
            <div className="rounded border border-gray-200 bg-white p-2.5 text-xs space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${probeStatusClass(probeResult.status)}`}
                >
                  {t(`stores.externalBrowser.status_${probeResult.status}`)}
                </span>
                <span
                  className={`px-2 py-0.5 rounded-full text-[10px] font-medium ${ownershipBadgeClass(probeResult.ownership)}`}
                >
                  {t(`stores.externalBrowser.ownership_${probeResult.ownership}`)}
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-1 text-[11px] text-gray-600">
                <div>
                  <span className="text-gray-400">{t('stores.externalBrowser.portLabel')}: </span>
                  <span className="font-mono">{probeResult.host}:{probeResult.port}</span>
                </div>
                <div>
                  <span className="text-gray-400">{t('stores.externalBrowser.browserVersionLabel')}: </span>
                  <span className="font-mono">
                    {probeResult.browser
                      ? `${probeResult.browser}${probeResult.protocol_version ? ` (CDP ${probeResult.protocol_version})` : ''}`
                      : '—'}
                  </span>
                </div>
                <div>
                  <span className="text-gray-400">{t('stores.externalBrowser.ownershipLabel')}: </span>
                  <span>
                    {t(`stores.externalBrowser.ownership_${probeResult.ownership}`)}
                    {probeResult.ownership_detail.pid != null
                      ? ` (PID ${probeResult.ownership_detail.pid})`
                      : ''}
                  </span>
                </div>
                <div>
                  <span className="text-gray-400">{t('stores.externalBrowser.loginWallLabel')}: </span>
                  <span className={probeResult.login_wall_detected ? 'text-amber-700 font-medium' : 'text-green-700'}>
                    {probeResult.login_wall_detected
                      ? t('stores.externalBrowser.loginWallDetected')
                      : t('stores.externalBrowser.loginWallClear')}
                  </span>
                </div>
              </div>
              {probeResult.ownership_detail.user_data_dir && (
                <div className="text-[11px] text-gray-500 break-all font-mono">
                  {t('stores.externalBrowser.profileDirLabel')}: {probeResult.ownership_detail.user_data_dir}
                </div>
              )}
              {probeResult.ownership_detail.non_loopback_warning && (
                <div className="rounded bg-red-50 border border-red-200 p-1.5 text-[11px] text-red-700">
                  {t('stores.externalBrowser.nonLoopbackWarning')}
                </div>
              )}
              {probeResult.ownership_detail.remote_allow_origins_warning && (
                <div className="rounded bg-amber-50 border border-amber-200 p-1.5 text-[11px] text-amber-800">
                  {t('stores.externalBrowser.remoteAllowOriginsWarning')}
                </div>
              )}
              <div>
                <p className="text-[11px] font-medium text-gray-600 mb-1">
                  {t('stores.externalBrowser.qianniuPagesLabel')} ({probeResult.taobao_pages.length})
                </p>
                {probeResult.taobao_pages.length === 0 ? (
                  <p className="text-[11px] text-gray-400">
                    {t('stores.externalBrowser.noQianniuPages')}
                  </p>
                ) : (
                  <ul className="space-y-1">
                    {probeResult.taobao_pages.map((p, idx) => (
                      <li key={`${p.url}-${idx}`} className="text-[11px] text-gray-700 flex flex-wrap items-center gap-1.5">
                        <span className={`px-1.5 py-0.5 rounded text-[10px] ${
                          p.is_login_wall
                            ? 'bg-amber-100 text-amber-800'
                            : 'bg-green-100 text-green-800'
                        }`}>
                          {p.is_login_wall
                            ? t('stores.externalBrowser.pageLoginTag')
                            : t('stores.externalBrowser.pageSellerTag')}
                        </span>
                        <span className="font-medium truncate max-w-[14rem]">{p.title || p.url}</span>
                        <span className="text-gray-400 font-mono truncate max-w-[18rem]">{p.url}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              {probeResult.error && (
                <p className="text-[11px] text-red-600">{probeResult.error}</p>
              )}
            </div>
          )}
        </div>
      )}

      <div className="flex gap-2 pt-1">
        <button
          onClick={handleSubmit}
          disabled={submitDisabled}
          className={`px-4 py-2 rounded-lg text-sm font-medium ${submitDisabled ? 'bg-gray-300 text-gray-500 cursor-not-allowed' : 'bg-indigo-600 text-white hover:bg-indigo-700'}`}
        >
          {mode === 'create' ? t('common.create') : t('common.save')}
        </button>
        <button onClick={onCancel} className="px-4 py-2 bg-gray-200 rounded-lg text-sm">{t('common.cancel')}</button>
      </div>
    </div>
  )
}
