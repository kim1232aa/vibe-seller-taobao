import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'
import { SecretReveal } from '../SecretReveal'
import type { ImageModelOption } from '../../types'

type VisionProvider = 'kie' | 'magpie'

interface VisionConfig {
  kie_api_key_set: boolean
  kie_api_key_masked: string
  magpie_api_key_set?: boolean
  magpie_api_key_masked?: string
  magpie_base_url?: string
  magpie_base_url_set?: boolean
  default_provider?: VisionProvider
  models?: ImageModelOption[]
  magpie_models?: ImageModelOption[]
  default_model?: string
}

interface VisionPanelProps {
  isAdmin: boolean
}

function isNonHttpsBaseUrl(raw: string): boolean {
  const trimmed = raw.trim()
  if (!trimmed) return false
  if (/^http:\/\//i.test(trimmed)) return true
  return trimmed.includes('://') && !/^https:\/\//i.test(trimmed)
}

/** Settings → AI → Vision. Configure kie.ai and Magpie image generation
 *  credentials, base URL, and default provider. Self-contained. */
export function VisionPanel({ isAdmin }: VisionPanelProps) {
  const { t } = useTranslation()
  const [config, setConfig] = useState<VisionConfig | null>(null)
  const [keyInput, setKeyInput] = useState('')
  const [magpieBaseUrl, setMagpieBaseUrl] = useState('')
  const [magpieKeyInput, setMagpieKeyInput] = useState('')
  const [defaultProvider, setDefaultProvider] = useState<VisionProvider>('kie')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [saveError, setSaveError] = useState('')

  const load = useCallback(async () => {
    try {
      const cfg = (await api.get('/api/vision/config')) as VisionConfig
      setConfig(cfg)
      setMagpieBaseUrl(cfg.magpie_base_url ?? '')
      setDefaultProvider(cfg.default_provider === 'magpie' ? 'magpie' : 'kie')
    } catch { /* not configured / no access */ }
  }, [])
  useEffect(() => { void load() }, [load])

  const loadedProvider: VisionProvider =
    config?.default_provider === 'magpie' ? 'magpie' : 'kie'
  const loadedBaseUrl = config?.magpie_base_url ?? ''
  const hasChanges =
    Boolean(keyInput.trim()) ||
    Boolean(magpieKeyInput.trim()) ||
    magpieBaseUrl.trim() !== loadedBaseUrl ||
    defaultProvider !== loadedProvider

  const httpBaseWarning = isNonHttpsBaseUrl(magpieBaseUrl)

  const save = async () => {
    setSaving(true)
    setSaved(false)
    setSaveError('')
    try {
      const payload: Record<string, unknown> = {
        default_provider: defaultProvider,
      }
      const trimmedBase = magpieBaseUrl.trim()
      if (trimmedBase !== loadedBaseUrl || trimmedBase !== '') {
        payload.magpie_base_url = trimmedBase
      }
      if (keyInput.trim()) payload.kie_api_key = keyInput.trim()
      if (magpieKeyInput.trim()) payload.magpie_api_key = magpieKeyInput.trim()

      await api.put('/api/vision/config', payload)
      setKeyInput('')
      setMagpieKeyInput('')
      setSaved(true)
      await load()
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : String(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div
      data-testid="vision-panel"
      className="bg-white rounded-lg border border-gray-200 p-4 space-y-4"
    >
      <div>
        <h3 className="font-semibold text-sm">{t('settings.visionConfig')}</h3>
        <p className="text-xs text-gray-500 mt-1">{t('settings.visionHint')}</p>
      </div>

      {/* Default provider selector */}
      <div className="flex flex-wrap items-center justify-between gap-3 p-3 bg-gray-50 rounded-lg">
        <div className="min-w-0">
          <p className="text-sm font-medium">
            {t('settings.visionDefaultProvider')}
          </p>
          <p className="text-xs text-gray-500">
            {t('settings.visionDefaultProviderHint')}
          </p>
        </div>
        <div
          role="radiogroup"
          aria-label={t('settings.visionDefaultProvider')}
          className="inline-flex items-center rounded-md border border-gray-200 bg-white p-0.5"
        >
          <button
            type="button"
            role="radio"
            aria-checked={defaultProvider === 'kie'}
            data-testid="vision-provider-kie"
            disabled={!isAdmin || saving}
            onClick={() => {
              setDefaultProvider('kie')
              setSaved(false)
              setSaveError('')
            }}
            className={`px-3 py-1 text-xs font-medium rounded transition-colors disabled:opacity-50 ${
              defaultProvider === 'kie'
                ? 'bg-indigo-600 text-white shadow-sm'
                : 'text-gray-600 hover:text-gray-800'
            }`}
          >
            {t('settings.visionProviderKie')}
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={defaultProvider === 'magpie'}
            data-testid="vision-provider-magpie"
            disabled={!isAdmin || saving}
            onClick={() => {
              setDefaultProvider('magpie')
              setSaved(false)
              setSaveError('')
            }}
            className={`px-3 py-1 text-xs font-medium rounded transition-colors disabled:opacity-50 ${
              defaultProvider === 'magpie'
                ? 'bg-indigo-600 text-white shadow-sm'
                : 'text-gray-600 hover:text-gray-800'
            }`}
          >
            {t('settings.visionProviderMagpie')}
          </button>
        </div>
      </div>

      {/* kie.ai key */}
      <div className="space-y-2 pt-1 border-t border-gray-100">
        <div className="flex items-center justify-between">
          <label className="text-xs font-medium text-gray-700">
            {t('settings.visionKieSection')}
          </label>
          <span
            data-testid="vision-key-status"
            className={`px-2 py-0.5 text-xs rounded-full ${
              config?.kie_api_key_set
                ? 'bg-green-100 text-green-700'
                : 'bg-gray-100 text-gray-500'
            }`}
          >
            {config?.kie_api_key_set
              ? `${t('settings.visionKeySet')} ${config.kie_api_key_masked}`
              : t('settings.visionKeyMissing')}
          </span>
        </div>
        {isAdmin && (
          <div className="flex flex-wrap items-center gap-2">
            <input
              data-testid="vision-key-input"
              type="password"
              value={keyInput}
              onChange={e => {
                setKeyInput(e.target.value)
                setSaved(false)
                setSaveError('')
              }}
              placeholder={
                config?.kie_api_key_set && config.kie_api_key_masked
                  ? `${t('settings.leaveBlank')} (${config.kie_api_key_masked})`
                  : t('settings.visionKeyPlaceholder')
              }
              className="flex-1 min-w-[12rem] px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent"
            />
            {config?.kie_api_key_set && (
              <SecretReveal resource="vision" field="kie_api_key" compact />
            )}
          </div>
        )}
      </div>

      {/* Magpie Gateway */}
      <div className="space-y-3 pt-2 border-t border-gray-100">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-gray-700">
            {t('settings.visionMagpieSection')}
          </span>
          <span
            data-testid="vision-magpie-key-status"
            className={`px-2 py-0.5 text-xs rounded-full ${
              config?.magpie_api_key_set
                ? 'bg-green-100 text-green-700'
                : 'bg-gray-100 text-gray-500'
            }`}
          >
            {config?.magpie_api_key_set
              ? `${t('settings.visionKeySet')} ${config.magpie_api_key_masked ?? ''}`
              : t('settings.visionKeyMissing')}
          </span>
        </div>

        <div className="space-y-1">
          <div className="flex items-center justify-between">
            <label className="text-xs text-gray-600">
              {t('settings.visionMagpieBaseUrl')}
            </label>
            <span
              data-testid="vision-magpie-url-status"
              className="text-[11px] text-gray-400"
            >
              {config?.magpie_base_url_set
                ? t('settings.visionMagpieBaseUrlSet')
                : t('settings.visionMagpieBaseUrlMissing')}
            </span>
          </div>
          {isAdmin ? (
            <>
              <input
                data-testid="vision-magpie-base-url-input"
                type="url"
                value={magpieBaseUrl}
                onChange={e => {
                  setMagpieBaseUrl(e.target.value)
                  setSaved(false)
                  setSaveError('')
                }}
                placeholder={t('settings.visionMagpieBaseUrlPlaceholder')}
                className={`w-full px-3 py-2 border rounded-lg text-sm focus:outline-none focus:ring-2 focus:border-transparent ${
                  httpBaseWarning
                    ? 'border-red-400 focus:ring-red-500'
                    : 'border-gray-300 focus:ring-indigo-500'
                }`}
              />
              {httpBaseWarning && (
                <p
                  role="alert"
                  data-testid="vision-magpie-url-warning"
                  className="text-xs text-red-600 mt-1"
                >
                  {t('settings.visionMagpieHttpsRequired')}
                </p>
              )}
            </>
          ) : (
            <p className="text-xs text-gray-500 break-all">
              {config?.magpie_base_url || t('settings.visionMagpieBaseUrlMissing')}
            </p>
          )}
        </div>

        {isAdmin && (
          <div className="space-y-1">
            <label className="text-xs text-gray-600">
              {t('settings.visionMagpieKey')}
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <input
                data-testid="vision-magpie-key-input"
                type="password"
                value={magpieKeyInput}
                onChange={e => {
                  setMagpieKeyInput(e.target.value)
                  setSaved(false)
                  setSaveError('')
                }}
                placeholder={
                  config?.magpie_api_key_set && config.magpie_api_key_masked
                    ? `${t('settings.leaveBlank')} (${config.magpie_api_key_masked})`
                    : t('settings.visionMagpieKeyPlaceholder')
                }
                className="flex-1 min-w-[12rem] px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent"
              />
              {config?.magpie_api_key_set && (
                <SecretReveal resource="vision" field="magpie_api_key" compact />
              )}
            </div>
            <p className="text-[11px] text-gray-400">
              {t('settings.visionKeepExistingKeyHint')}
            </p>
          </div>
        )}
      </div>

      {isAdmin ? (
        <div className="flex items-center gap-3 pt-1">
          <button
            type="button"
            data-testid="vision-key-save"
            onClick={save}
            disabled={saving || !hasChanges}
            className="px-4 py-2 bg-indigo-600 text-white text-sm rounded-lg hover:bg-indigo-700 disabled:opacity-40"
          >
            {t('common.save')}
          </button>
          {saved && (
            <p data-testid="vision-saved" className="text-xs text-green-600">
              {t('settings.visionSaved')}
            </p>
          )}
        </div>
      ) : (
        <p className="text-xs text-gray-400">{t('settings.visionAdminOnly')}</p>
      )}

      {saveError && (
        <p
          role="alert"
          data-testid="vision-save-error"
          className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-md px-2.5 py-1.5"
        >
          {saveError}
        </p>
      )}
    </div>
  )
}
