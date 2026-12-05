import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'
import { SecretReveal } from '../SecretReveal'
import {
  GatewayKeyHealthSection,
  type GatewayHealthGroup,
} from './GatewayKeyHealthSection'
import type { GatewayStatus } from './WorkbenchModelsPanel'

interface GatewayRow {
  id: string
  name: string
  base_url: string
  api_key: string | null
  api_key_set?: boolean
  api_key_masked?: string
  api_key_count?: number
  extra_models_text: string
  saved?: boolean
}

interface UnifiedVisionConfig {
  kie_api_key_set?: boolean
  kie_api_key_masked?: string
  magpie_api_key_set?: boolean
  magpie_api_key_masked?: string
  magpie_base_url?: string
  magpie_base_url_set?: boolean
  default_provider?: 'kie' | 'magpie'
  birdsun_api_keys_set?: boolean
  birdsun_base_url?: string
  nano_banana_api_key_set?: boolean
  nano_banana_base_url?: string
  image_providers?: Array<{
    id: string
    name: string
    base_url: string
    api_key_set?: boolean
    api_key_masked?: string
    api_key_count?: number
    extra_models?: string[]
  }>
}

function isInvalidUrl(raw: string): boolean {
  const v = raw.trim()
  return Boolean(v) && !/^https?:\/\/[^/\s]+/i.test(v)
}

function parseExtraText(raw: string): string[] {
  return raw
    .replace(/,/g, '\n')
    .split('\n')
    .map(s => s.trim())
    .filter(Boolean)
}

function rowSignature(rows: ReadonlyArray<GatewayRow>): string {
  return JSON.stringify(
    rows.map(r => [r.id.trim(), r.name.trim(), r.base_url.trim(), parseExtraText(r.extra_models_text)]),
  )
}

export function UnifiedGatewaysPanel({
  isAdmin,
  onProfileSynced,
  onGatewaysSaved,
}: {
  isAdmin: boolean
  onProfileSynced?: () => void
  onGatewaysSaved?: () => void
}) {
  const { t } = useTranslation()
  const [config, setConfig] = useState<UnifiedVisionConfig | null>(null)
  const [statuses, setStatuses] = useState<Record<string, GatewayStatus>>({})
  const [healthByGateway, setHealthByGateway] = useState<Record<string, GatewayHealthGroup>>({})
  const [clearingIdentity, setClearingIdentity] = useState<string | null>(null)
  const [magpieBase, setMagpieBase] = useState('')
  const [magpieKey, setMagpieKey] = useState('')
  const [providers, setProviders] = useState<GatewayRow[]>([])
  const [kieKey, setKieKey] = useState('')
  const [defaultProvider, setDefaultProvider] = useState<'kie' | 'magpie'>('magpie')
  const [showLegacyKie, setShowLegacyKie] = useState(false)
  const [saving, setSaving] = useState(false)
  const [merging, setMerging] = useState(false)
  const [probing, setProbing] = useState(false)
  const [syncingId, setSyncingId] = useState<string | null>(null)
  const [notice, setNotice] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)

  const applyHealthRows = useCallback((rows: GatewayHealthGroup[] | undefined) => {
    const map: Record<string, GatewayHealthGroup> = {}
    for (const row of rows ?? []) {
      if (row?.id) map[row.id] = row
    }
    setHealthByGateway(map)
  }, [])

  const loadHealth = useCallback(async () => {
    try {
      const res = (await api.get('/api/vision/gateways/health')) as {
        gateways?: GatewayHealthGroup[]
      }
      applyHealthRows(res?.gateways)
    } catch { /* ignore */ }
  }, [applyHealthRows])

  const loadStatuses = useCallback(async (force = false) => {
    if (force) setProbing(true)
    try {
      const res = (await api.get(
        force ? '/api/vision/workbench-models?refresh=1' : '/api/vision/workbench-models',
      )) as { gateway_statuses?: GatewayStatus[] }
      const map: Record<string, GatewayStatus> = {}
      for (const st of res?.gateway_statuses ?? []) {
        if (st?.id) map[st.id] = st
      }
      setStatuses(map)
    } catch { /* ignore */ } finally {
      if (force) setProbing(false)
    }
  }, [])

  const load = useCallback(async () => {
    try {
      const cfg = (await api.get('/api/vision/config')) as UnifiedVisionConfig
      setConfig(cfg)
      setMagpieBase(cfg.magpie_base_url ?? '')
      setDefaultProvider(cfg.default_provider === 'kie' && cfg.kie_api_key_set ? 'kie' : 'magpie')
      setProviders(
        (cfg.image_providers ?? []).map(p => ({
          id: p.id,
          name: p.name,
          base_url: p.base_url,
          api_key: '',
          api_key_set: p.api_key_set,
          api_key_masked: p.api_key_masked,
          api_key_count: p.api_key_count,
          extra_models_text: (p.extra_models ?? []).join(', '),
          saved: true,
        })),
      )
    } catch { /* ignore */ }
  }, [])

  useEffect(() => {
    void load()
    void loadStatuses(false)
    void loadHealth()
  }, [load, loadStatuses, loadHealth])

  const savedRows: GatewayRow[] = (config?.image_providers ?? []).map(p => ({
    id: p.id,
    name: p.name,
    base_url: p.base_url,
    api_key: '',
    extra_models_text: (p.extra_models ?? []).join(', '),
  }))

  const hasLegacyStandalone = Boolean(
    config?.birdsun_api_keys_set || (config?.nano_banana_base_url && config?.nano_banana_api_key_set),
  )

  const providersChanged =
    providers.some(p => p.api_key === null || Boolean(p.api_key.trim())) ||
    rowSignature(providers) !== rowSignature(savedRows)

  const hasChanges =
    magpieBase.trim() !== (config?.magpie_base_url ?? '') ||
    Boolean(magpieKey.trim()) ||
    Boolean(kieKey.trim()) ||
    defaultProvider !== (config?.default_provider === 'kie' && config?.kie_api_key_set ? 'kie' : 'magpie') ||
    providersChanged

  const hasInvalidUrl =
    isInvalidUrl(magpieBase) || providers.some(p => isInvalidUrl(p.base_url))

  const save = async () => {
    setSaving(true)
    setNotice(null)
    try {
      const payload: Record<string, unknown> = {
        default_provider: defaultProvider,
        magpie_base_url: magpieBase.trim(),
      }
      if (magpieKey.trim()) payload.magpie_api_key = magpieKey.trim()
      if (kieKey.trim()) payload.kie_api_key = kieKey.trim()
      if (providersChanged) {
        payload.image_providers = providers.map(p => ({
          id: p.id.trim(),
          name: p.name.trim(),
          base_url: p.base_url.trim(),
          api_key: p.api_key === null ? null : p.api_key.trim(),
          extra_models: parseExtraText(p.extra_models_text),
        }))
      }
      await api.put('/api/vision/config', payload)
      setMagpieKey('')
      setKieKey('')
      setNotice({ type: 'ok', text: t('settings.visionSaved') })
      await load()
      await loadStatuses(true)
      await loadHealth()
      onGatewaysSaved?.()
    } catch (e) {
      setNotice({ type: 'err', text: e instanceof Error ? e.message : String(e) })
    } finally {
      setSaving(false)
    }
  }

  const mergeLegacy = async () => {
    setMerging(true)
    setNotice(null)
    try {
      await api.post('/api/vision/gateways/merge-legacy', {})
      setNotice({ type: 'ok', text: t('settings.unifiedLegacyMerged') })
      await load()
      await loadStatuses(true)
      await loadHealth()
      onGatewaysSaved?.()
    } catch (e) {
      setNotice({ type: 'err', text: e instanceof Error ? e.message : String(e) })
    } finally {
      setMerging(false)
    }
  }

  const clearCooldown = async (identity: string) => {
    setClearingIdentity(identity)
    setNotice(null)
    try {
      const res = (await api.post('/api/vision/gateways/cooldown/clear', {
        identity,
      })) as { gateways?: GatewayHealthGroup[] }
      if (Array.isArray(res?.gateways)) {
        applyHealthRows(res.gateways)
      } else {
        await loadHealth()
      }
      await loadStatuses(true)
    } catch (e) {
      setNotice({ type: 'err', text: e instanceof Error ? e.message : String(e) })
    } finally {
      setClearingIdentity(null)
    }
  }

  const syncToProfile = async (gatewayId: string, gwName: string) => {
    setSyncingId(gatewayId)
    setNotice(null)
    try {
      const res = (await api.post('/api/profiles/from-gateway', {
        gateway_id: gatewayId,
        name: `${gwName} Direct`,
      })) as { profile_id: string }
      setNotice({
        type: 'ok',
        text: t('settings.unifiedSyncedProfile', {
          name: gwName,
          profileId: res.profile_id,
        }),
      })
      onProfileSynced?.()
    } catch (e) {
      setNotice({ type: 'err', text: e instanceof Error ? e.message : String(e) })
    } finally {
      setSyncingId(null)
    }
  }

  const renderStatusBadge = (id: string) => {
    const st = statuses[id]
    if (!st) {
      return (
        <span className="px-2 py-0.5 text-[11px] rounded-full bg-gray-100 text-gray-500">
          {t('settings.unifiedStatusUnchecked')}
        </span>
      )
    }
    if (st.ok) {
      return (
        <span className="px-2 py-0.5 text-[11px] rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
          {t('settings.unifiedStatusOnline', {
            gen: st.generation_count,
            rev: st.review_count,
          })}
        </span>
      )
    }
    return (
      <span className="px-2 py-0.5 text-[11px] rounded-full bg-amber-50 text-amber-800 border border-amber-200">
        {t('settings.unifiedStatusOffline', { err: st.error || 'error' })}
      </span>
    )
  }

  const inputCls = (bad = false) =>
    `w-full px-3 py-1.5 border rounded-lg text-sm focus:outline-none focus:ring-2 focus:border-transparent ${
      bad ? 'border-red-400 focus:ring-red-500' : 'border-gray-300 focus:ring-indigo-500'
    }`

  const setRow = (index: number, patch: Partial<GatewayRow>) => {
    setProviders(prev => prev.map((row, idx) => (idx === index ? { ...row, ...patch } : row)))
    setNotice(null)
  }

  return (
    <div
      data-testid="unified-gateways-panel"
      className="bg-white rounded-lg border border-gray-200 p-4 space-y-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="font-semibold text-sm">{t('settings.unifiedGatewaysTitle')}</h3>
          <p className="text-xs text-gray-500 mt-1">{t('settings.unifiedGatewaysHint')}</p>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            data-testid="unified-refresh-probe"
            disabled={probing}
            onClick={() => {
              void loadStatuses(true)
              void loadHealth()
            }}
            className="px-2.5 py-1 text-xs rounded border border-gray-300 text-gray-700 hover:bg-gray-50 disabled:opacity-50"
          >
            {probing ? t('common.loading') : t('settings.unifiedRefreshProbe')}
          </button>
          {isAdmin && (
            <button
              type="button"
              data-testid="unified-gateway-add"
              disabled={saving}
              onClick={() => {
                setProviders(prev => [
                  ...prev,
                  { id: '', name: '', base_url: '', api_key: '', extra_models_text: '', saved: false },
                ])
                setNotice(null)
              }}
              className="px-2.5 py-1 text-xs font-medium rounded border border-indigo-300 text-indigo-700 bg-indigo-50/50 hover:bg-indigo-100 disabled:opacity-50"
            >
              {t('settings.unifiedAddGateway')}
            </button>
          )}
        </div>
      </div>

      {hasLegacyStandalone && isAdmin && (
        <div
          data-testid="unified-legacy-banner"
          className="px-3 py-2 rounded-lg bg-amber-50 border border-amber-200 text-xs text-amber-900 space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>{t('settings.unifiedLegacyBanner')}</span>
            <button
              type="button"
              data-testid="unified-legacy-merge-btn"
              disabled={merging}
              onClick={() => void mergeLegacy()}
              className="px-3 py-1 rounded bg-amber-600 text-white font-medium hover:bg-amber-700 disabled:opacity-50 whitespace-nowrap"
            >
              {merging ? t('common.loading') : t('settings.unifiedLegacyMergeBtn')}
            </button>
          </div>
          <GatewayKeyHealthSection
            gatewayId="birdsun"
            health={healthByGateway.birdsun}
            isAdmin={isAdmin}
            clearingIdentity={clearingIdentity}
            onClearCooldown={id => void clearCooldown(id)}
          />
          <GatewayKeyHealthSection
            gatewayId="nano"
            health={healthByGateway.nano}
            isAdmin={isAdmin}
            clearingIdentity={clearingIdentity}
            onClearCooldown={id => void clearCooldown(id)}
          />
        </div>
      )}

      {/* Primary gateway (Magpie) */}
      <section
        data-testid="unified-gateway-magpie"
        className="rounded-lg border border-gray-200 p-3 space-y-2.5 bg-gray-50/40"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium text-gray-900">
              {t('settings.unifiedPrimaryGateway')}
            </span>
            {renderStatusBadge('magpie')}
            <span className="px-2 py-0.5 text-[11px] rounded-full bg-gray-100 text-gray-600">
              {config?.magpie_api_key_set
                ? `${t('settings.visionKeySet')} ${config.magpie_api_key_masked ?? ''}`
                : t('settings.visionKeyMissing')}
            </span>
          </div>
          {isAdmin && config?.magpie_base_url_set && (
            <button
              type="button"
              data-testid="unified-sync-profile-magpie"
              disabled={syncingId === 'magpie'}
              onClick={() => void syncToProfile('magpie', 'Magpie')}
              className="px-2.5 py-1 text-xs font-medium rounded border border-emerald-300 text-emerald-700 bg-emerald-50 hover:bg-emerald-100 disabled:opacity-50"
            >
              {syncingId === 'magpie'
                ? t('settings.unifiedSyncingProfile')
                : t('settings.unifiedSyncToProfile')}
            </button>
          )}
        </div>

        {isAdmin ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            <label className="text-xs text-gray-600 block">
              {t('settings.gatewayProviderUrl')}
              <input
                data-testid="unified-magpie-url"
                type="url"
                value={magpieBase}
                onChange={e => { setMagpieBase(e.target.value); setNotice(null) }}
                placeholder="https://gateway.example.com"
                className={`${inputCls(isInvalidUrl(magpieBase))} mt-1 bg-white`}
              />
            </label>
            <div className="text-xs text-gray-600">
              <label>{t('settings.gatewayProviderKey')}</label>
              <div className="flex items-center gap-1.5 mt-1">
                <input
                  data-testid="unified-magpie-key"
                  type="password"
                  value={magpieKey}
                  onChange={e => { setMagpieKey(e.target.value); setNotice(null) }}
                  placeholder={
                    config?.magpie_api_key_set && config.magpie_api_key_masked
                      ? `${t('settings.leaveBlank')} (${config.magpie_api_key_masked})`
                      : t('settings.unifiedMultiKeyPlaceholder')
                  }
                  className={`${inputCls()} flex-1 bg-white`}
                />
                {config?.magpie_api_key_set && (
                  <SecretReveal resource="vision" field="magpie_api_key" compact />
                )}
              </div>
            </div>
          </div>
        ) : (
          <p className="text-xs text-gray-500 break-all">
            {config?.magpie_base_url || t('settings.visionMagpieBaseUrlMissing')}
          </p>
        )}

        <GatewayKeyHealthSection
          gatewayId="magpie"
          health={healthByGateway.magpie}
          isAdmin={isAdmin}
          clearingIdentity={clearingIdentity}
          onClearCooldown={id => void clearCooldown(id)}
        />
      </section>

      {/* Aggregated gateway pool rows */}
      <div className="space-y-3" data-testid="unified-gateway-list">
        {providers.map((p, i) => (
          <div
            key={`${p.saved ? p.id : 'new'}-${i}`}
            data-testid={`unified-gateway-row-${i}`}
            className="rounded-lg border border-gray-200 p-3 space-y-2.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium text-gray-900">
                  {p.name.trim() || p.id.trim() || t('settings.unifiedAddGateway')}
                </span>
                {p.saved && p.id.trim() && renderStatusBadge(p.id.trim())}
                {p.api_key_set && (
                  <span className="px-2 py-0.5 text-[11px] rounded-full bg-green-50 text-green-700 border border-green-200">
                    {p.api_key_count && p.api_key_count > 1
                      ? t('settings.gatewayKeyCount', {
                          count: p.api_key_count,
                          masked: p.api_key_masked ?? '',
                        })
                      : `${t('settings.visionKeySet')} ${p.api_key_masked ?? ''}`}
                  </span>
                )}
              </div>
              {isAdmin && (
                <div className="flex items-center gap-2">
                  {p.saved && p.id.trim() && p.base_url.trim() && (
                    <button
                      type="button"
                      data-testid={`unified-sync-profile-${p.id.trim()}`}
                      disabled={syncingId === p.id.trim()}
                      onClick={() => void syncToProfile(p.id.trim(), p.name.trim() || p.id.trim())}
                      className="px-2.5 py-1 text-xs font-medium rounded border border-emerald-300 text-emerald-700 bg-emerald-50 hover:bg-emerald-100 disabled:opacity-50"
                    >
                      {syncingId === p.id.trim()
                        ? t('settings.unifiedSyncingProfile')
                        : t('settings.unifiedSyncToProfile')}
                    </button>
                  )}
                  <button
                    type="button"
                    data-testid={`unified-gateway-remove-${i}`}
                    disabled={saving}
                    onClick={() => {
                      setProviders(prev => prev.filter((_, idx) => idx !== i))
                      setNotice(null)
                    }}
                    className="px-2 py-1 text-xs rounded border border-red-300 text-red-600 hover:bg-red-50 disabled:opacity-40"
                  >
                    {t('settings.gatewayProviderRemove')}
                  </button>
                </div>
              )}
            </div>

            {isAdmin ? (
              <div className="space-y-2">
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                  <label className="text-xs text-gray-600">
                    {t('settings.gatewayProviderId')}
                    <input
                      data-testid={`unified-gateway-id-${i}`}
                      value={p.id}
                      disabled={saving}
                      onChange={e => setRow(i, { id: e.target.value })}
                      placeholder="9router"
                      className={`${inputCls(
                        Boolean(p.id.trim()) && !/^[a-z][a-z0-9_-]{0,23}$/.test(p.id.trim()),
                      )} mt-1 font-mono`}
                    />
                  </label>
                  <label className="text-xs text-gray-600">
                    {t('settings.gatewayProviderName')}
                    <input
                      data-testid={`unified-gateway-name-${i}`}
                      value={p.name}
                      disabled={saving}
                      onChange={e => setRow(i, { name: e.target.value })}
                      placeholder="9Router"
                      className={`${inputCls()} mt-1`}
                    />
                  </label>
                  <label className="text-xs text-gray-600">
                    {t('settings.gatewayProviderUrl')}
                    <input
                      data-testid={`unified-gateway-url-${i}`}
                      type="url"
                      value={p.base_url}
                      disabled={saving}
                      onChange={e => setRow(i, { base_url: e.target.value })}
                      placeholder="https://gateway.example.com"
                      className={`${inputCls(isInvalidUrl(p.base_url))} mt-1`}
                    />
                  </label>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                  <label className="text-xs text-gray-600 block">
                    {t('settings.gatewayProviderKey')}
                    <textarea
                      data-testid={`unified-gateway-key-${i}`}
                      rows={2}
                      value={p.api_key ?? ''}
                      disabled={saving}
                      onChange={e => setRow(i, { api_key: e.target.value })}
                      placeholder={
                        p.api_key === null
                          ? t('settings.gatewayProviderClearPending')
                          : p.api_key_set && p.api_key_masked
                            ? `${t('settings.gatewayProviderKeepKey')} (${p.api_key_masked})`
                            : t('settings.unifiedMultiKeyPlaceholder')
                      }
                      className={`${inputCls()} mt-1 font-mono text-xs`}
                    />
                  </label>
                  <label className="text-xs text-gray-600 block">
                    {t('settings.unifiedExtraModels')}
                    <textarea
                      data-testid={`unified-gateway-extra-${i}`}
                      rows={2}
                      value={p.extra_models_text}
                      disabled={saving}
                      onChange={e => setRow(i, { extra_models_text: e.target.value })}
                      placeholder={t('settings.unifiedExtraModelsPlaceholder')}
                      className={`${inputCls()} mt-1 font-mono text-xs`}
                    />
                  </label>
                </div>

                {p.api_key_set && (
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => setRow(i, { api_key: p.api_key === null ? '' : null })}
                    className="px-2 py-0.5 text-[11px] rounded border border-red-300 text-red-600 hover:bg-red-50 disabled:opacity-40"
                  >
                    {t(p.api_key === null ? 'settings.gatewayProviderUndoClear' : 'settings.gatewayClearKey')}
                  </button>
                )}
              </div>
            ) : (
              <p className="text-xs text-gray-500 break-all">{p.base_url}</p>
            )}

            {p.saved && p.id.trim() && (
              <GatewayKeyHealthSection
                gatewayId={p.id.trim()}
                health={healthByGateway[p.id.trim()]}
                isAdmin={isAdmin}
                clearingIdentity={clearingIdentity}
                onClearCooldown={id => void clearCooldown(id)}
              />
            )}
          </div>
        ))}
      </div>

      {hasInvalidUrl && (
        <p role="alert" className="text-xs text-red-600">
          {t('settings.visionMagpieUrlInvalid')}
        </p>
      )}

      {isAdmin ? (
        <div className="flex flex-wrap items-center gap-3 pt-1">
          <button
            type="button"
            data-testid="unified-gateways-save"
            onClick={() => void save()}
            disabled={saving || !hasChanges || hasInvalidUrl}
            className="px-4 py-2 bg-indigo-600 text-white text-sm rounded-lg hover:bg-indigo-700 disabled:opacity-40"
          >
            {saving ? t('common.saving') : t('common.save')}
          </button>
          <span className="text-[11px] text-gray-400">
            {t('settings.visionKeepExistingKeyHint')}
          </span>
        </div>
      ) : (
        <p className="text-xs text-gray-400">{t('settings.visionAdminOnly')}</p>
      )}

      {notice && (
        <p
          role={notice.type === 'err' ? 'alert' : 'status'}
          data-testid="unified-gateways-notice"
          className={`text-xs rounded-md px-2.5 py-1.5 border ${
            notice.type === 'err'
              ? 'text-red-700 bg-red-50 border-red-200'
              : 'text-emerald-700 bg-emerald-50 border-emerald-200'
          }`}
        >
          {notice.text}
        </p>
      )}

      {/* Legacy kie.ai folded away by default */}
      {isAdmin && (
        <div className="pt-2 border-t border-gray-100">
          <button
            type="button"
            data-testid="unified-legacy-kie-toggle"
            onClick={() => setShowLegacyKie(v => !v)}
            className="text-xs text-gray-400 hover:text-gray-600"
          >
            {showLegacyKie ? '▾ ' : '▸ '}
            {t('settings.unifiedLegacyKieToggle')}
          </button>
          {showLegacyKie && (
            <div className="mt-2 p-3 rounded-lg bg-gray-50 border border-gray-200 space-y-2">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="text-gray-600">{t('settings.visionKieSection')}</span>
                <span className="text-gray-500">
                  {config?.kie_api_key_set
                    ? `${t('settings.visionKeySet')} ${config.kie_api_key_masked ?? ''}`
                    : t('settings.visionKeyMissing')}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <input
                  type="password"
                  value={kieKey}
                  onChange={e => { setKieKey(e.target.value); setNotice(null) }}
                  placeholder={t('settings.visionKeyPlaceholder')}
                  className={`${inputCls()} flex-1 bg-white`}
                />
                {config?.kie_api_key_set && (
                  <SecretReveal resource="vision" field="kie_api_key" compact />
                )}
              </div>
              <div className="flex items-center gap-2 text-xs text-gray-600">
                <span>{t('settings.visionDefaultProvider')}:</span>
                <button
                  type="button"
                  onClick={() => setDefaultProvider('magpie')}
                  className={`px-2 py-0.5 rounded border ${
                    defaultProvider === 'magpie'
                      ? 'bg-indigo-600 text-white border-indigo-600'
                      : 'bg-white text-gray-600 border-gray-300'
                  }`}
                >
                  {t('settings.visionProviderMagpie')}
                </button>
                <button
                  type="button"
                  onClick={() => setDefaultProvider('kie')}
                  className={`px-2 py-0.5 rounded border ${
                    defaultProvider === 'kie'
                      ? 'bg-indigo-600 text-white border-indigo-600'
                      : 'bg-white text-gray-600 border-gray-300'
                  }`}
                >
                  {t('settings.visionProviderKie')}
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
