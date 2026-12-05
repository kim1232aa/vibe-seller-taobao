import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../api'

export interface ReusableGateway {
  id: string
  name: string
  base_url: string
  api_key_set: boolean
  models: string[]
  default_model: string
}

export function ProfileGatewayImport({
  onImported,
  setAsDefault,
}: {
  onImported: () => void | Promise<void>
  setAsDefault: boolean
}) {
  const { t } = useTranslation()
  const [gateways, setGateways] = useState<ReusableGateway[]>([])
  const [picked, setPicked] = useState<ReusableGateway | null>(null)
  const [model, setModel] = useState('')
  const [profileName, setProfileName] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    let cancelled = false
    Promise.resolve()
      .then(() => api.get('/api/profiles/gateways'))
      .then((res: { gateways?: ReusableGateway[] } | undefined) => {
        if (!cancelled && Array.isArray(res?.gateways)) {
          setGateways(res.gateways)
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  if (gateways.length === 0) return null

  const chooseGateway = (gw: ReusableGateway) => {
    setPicked(gw)
    setModel(gw.default_model || gw.models[0] || '')
    setProfileName(`${gw.name} Direct`)
    setErr('')
  }

  const doImport = async () => {
    if (!picked) return
    setBusy(true)
    setErr('')
    try {
      await api.post('/api/profiles/from-gateway', {
        gateway_id: picked.id,
        name: profileName.trim() || `${picked.name} Direct`,
        model: model.trim() || undefined,
        set_as_default: setAsDefault,
      })
      await onImported()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      data-testid="profile-gateway-import"
      className="rounded-lg border border-emerald-200 bg-emerald-50/50 p-3 space-y-2.5"
    >
      <div>
        <p className="text-xs font-semibold text-emerald-900">
          {t('settings.unifiedImportFromGateway')}
        </p>
        <p className="text-[11px] text-emerald-800/80 mt-0.5">
          {t('settings.unifiedImportFromGatewayHint')}
        </p>
      </div>

      <div className="flex flex-wrap gap-1.5">
        {gateways.map(gw => (
          <button
            key={gw.id}
            type="button"
            data-testid={`profile-import-gw-${gw.id}`}
            onClick={() => chooseGateway(gw)}
            className={`px-2.5 py-1 text-xs font-medium rounded-md border transition-colors ${
              picked?.id === gw.id
                ? 'bg-emerald-600 text-white border-emerald-600'
                : 'bg-white text-emerald-900 border-emerald-300 hover:bg-emerald-100'
            }`}
          >
            {gw.name}
          </button>
        ))}
      </div>

      {picked && (
        <div className="space-y-2 pt-2 border-t border-emerald-200/80">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <input
              type="text"
              data-testid="profile-import-name"
              value={profileName}
              onChange={e => setProfileName(e.target.value)}
              placeholder={t('profiles.namePlaceholder')}
              className="px-2.5 py-1.5 text-xs bg-white border border-emerald-300 rounded-md"
            />
            <input
              type="text"
              data-testid="profile-import-model"
              value={model}
              onChange={e => setModel(e.target.value)}
              list={`gw-models-${picked.id}`}
              placeholder={t('settings.unifiedImportModelPlaceholder')}
              className="px-2.5 py-1.5 text-xs bg-white border border-emerald-300 rounded-md font-mono"
            />
            <datalist id={`gw-models-${picked.id}`}>
              {picked.models.map(m => (
                <option key={m} value={m} />
              ))}
            </datalist>
          </div>
          {picked.models.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {picked.models.slice(0, 6).map(m => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setModel(m)}
                  className={`px-2 py-0.5 text-[11px] rounded border font-mono ${
                    model === m
                      ? 'bg-emerald-600 text-white border-emerald-600'
                      : 'bg-white text-gray-700 border-gray-300 hover:bg-gray-50'
                  }`}
                >
                  {m}
                </button>
              ))}
            </div>
          )}
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] text-emerald-800 truncate">{picked.base_url}</span>
            <button
              type="button"
              data-testid="profile-import-confirm"
              disabled={busy}
              onClick={() => void doImport()}
              className="px-3 py-1 text-xs font-medium bg-emerald-600 text-white rounded-md hover:bg-emerald-700 disabled:opacity-50 whitespace-nowrap"
            >
              {busy ? t('common.saving') : t('settings.unifiedImportConfirm')}
            </button>
          </div>
          {err && <p className="text-xs text-red-600">{err}</p>}
        </div>
      )}
    </div>
  )
}
