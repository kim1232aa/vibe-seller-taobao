import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'
import type {
  VideoApiModelCapability,
  VideoApiModelsResponse,
  VideoApiProtocol,
  VideoApiSettings,
} from '../../videoStudioTypes'
import {
  formatDurationRangeText,
  SEEDANCE_FALLBACK_MODELS,
} from '../videoStudio/videoModelOptions'

const videoApi = {
  get: () => api.get('/api/video-studio/video-api/settings') as Promise<VideoApiSettings>,
  save: (body: Record<string, unknown>) =>
    api.put('/api/video-studio/video-api/settings', body) as Promise<VideoApiSettings>,
  fetchModels: () =>
    api.get('/api/video-studio/video-api/models') as Promise<VideoApiModelsResponse>,
}

function errorMessage(error: unknown): string {
  if (error && typeof error === 'object' && 'detail' in error) {
    const detail = error.detail
    if (typeof detail === 'string') return detail
    if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') {
      return detail.message
    }
  }
  return error instanceof Error ? error.message : String(error)
}

export function VideoApiPanel({ isAdmin }: { isAdmin: boolean }) {
  const { t } = useTranslation()
  const id = useId()
  const [state, setState] = useState<VideoApiSettings | null>(null)
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [protocol, setProtocol] = useState<VideoApiProtocol>('auto')
  const [defaultModel, setDefaultModel] = useState('')
  const [fetchedModels, setFetchedModels] = useState<VideoApiModelCapability[]>([])
  const [fetchingModels, setFetchingModels] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    let cancelled = false
    void videoApi.get()
      .then(next => {
        if (cancelled) return
        setState(next)
        setProtocol(next.protocol || 'auto')
        setDefaultModel(next.default_model || '')
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [])

  const run = async (operation: () => Promise<void>) => {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await operation()
    } catch (failure) {
      setError(errorMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  const savedProtocol = state?.protocol ?? 'auto'
  const savedDefaultModel = state?.default_model ?? ''
  const modelChanged = defaultModel.trim() !== savedDefaultModel
  const protocolChanged = protocol !== savedProtocol
  const hasChanges = Boolean(
    baseUrl.trim() || apiKey.trim() || protocolChanged || modelChanged,
  )

  const save = () => run(async () => {
    const patch: Record<string, unknown> = {}
    if (baseUrl.trim()) patch.base_url = baseUrl.trim()
    if (apiKey.trim()) patch.api_key = apiKey.trim()
    if (protocolChanged) patch.protocol = protocol
    if (modelChanged) {
      const cleaned = defaultModel.trim()
      if (cleaned) {
        patch.default_model = cleaned
      } else {
        patch.clear_fields = ['default_model']
      }
    }
    const next = await videoApi.save(patch)
    setState(next)
    setProtocol(next.protocol || 'auto')
    setDefaultModel(next.default_model || '')
    if (baseUrl.trim()) {
      setFetchedModels([])
    }
    setBaseUrl('')
    setApiKey('')
    setNotice(t('videoApi.saved'))
  })

  const clearKey = () => run(async () => {
    const next = await videoApi.save({ clear_fields: ['api_key'] })
    setState(next)
    setApiKey('')
    setFetchedModels([])
    setNotice(t('videoApi.cleared'))
  })

  const handleFetchModels = async () => {
    if (!state?.configured) {
      setError(t('videoApi.fetchModelsNeedConfig'))
      setNotice('')
      return
    }
    setFetchingModels(true)
    setError('')
    setNotice('')
    try {
      const res = await videoApi.fetchModels()
      const list = Array.isArray(res?.models) ? res.models : []
      setFetchedModels(list)
      if (list.length > 0) {
        if (!defaultModel.trim()) {
          setDefaultModel(list[0].id)
        }
        setNotice(t('videoApi.fetchedModelsCount', { count: list.length }))
      } else {
        setNotice(t('videoApi.fetchedModelsEmpty'))
      }
    } catch (failure) {
      setError(errorMessage(failure))
    } finally {
      setFetchingModels(false)
    }
  }

  if (!isAdmin) {
    return (
      <div className="bg-white rounded-lg border border-gray-200 p-4">
        <p className="text-sm text-gray-600">{t('videoApi.adminOnly')}</p>
      </div>
    )
  }

  const selectableModels =
    fetchedModels.length > 0 ? fetchedModels : SEEDANCE_FALLBACK_MODELS
  const selectValue = selectableModels.some(m => m.id === defaultModel.trim())
    ? defaultModel.trim()
    : ''
  const selectedCap = fetchedModels.find(
    m => m.id === defaultModel.trim() || (m.aliases ?? []).includes(defaultModel.trim()),
  )

  return (
    <div className="bg-white rounded-lg border border-gray-200 p-4 space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="font-semibold text-sm">{t('videoApi.title')}</h3>
          <p className="text-xs text-gray-500 mt-1">{t('videoApi.hint')}</p>
        </div>
        <span className={`px-2 py-0.5 rounded text-[11px] ${state?.configured ? 'bg-emerald-50 text-emerald-700 border border-emerald-200' : 'bg-gray-50 text-gray-500 border border-gray-200'}`}>
          {state?.configured
            ? t('videoApi.configured')
            : t('videoApi.notConfigured')}
        </span>
      </div>

      <form onSubmit={event => { event.preventDefault(); void save() }} className="space-y-3">
        <div>
          <label htmlFor={`${id}-base`} className="mb-1 block text-xs font-medium text-gray-700">
            {t('videoApi.baseUrl')}
          </label>
          <input
            id={`${id}-base`}
            type="url"
            value={baseUrl}
            disabled={busy}
            placeholder={state?.base_url || state?.default_base_url || 'https://video.example.com'}
            onChange={event => setBaseUrl(event.target.value)}
            className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
          />
          <p className="mt-1 text-[11px] text-gray-400">
            {t('videoApi.baseUrlHint')}{state?.base_url || '—'}
          </p>
        </div>

        <div>
          <label htmlFor={`${id}-key`} className="mb-1 block text-xs font-medium text-gray-700">
            {t('videoApi.apiKey')}
          </label>
          <input
            id={`${id}-key`}
            type="password"
            autoComplete="new-password"
            maxLength={8192}
            value={apiKey}
            disabled={busy}
            placeholder={state?.api_key_masked || t('videoApi.notSet')}
            onChange={event => setApiKey(event.target.value)}
            className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
          />
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label htmlFor={`${id}-protocol`} className="mb-1 block text-xs font-medium text-gray-700">
              {t('videoApi.protocol')}
            </label>
            <select
              id={`${id}-protocol`}
              data-testid="video-api-protocol-select"
              value={protocol}
              disabled={busy}
              onChange={event => setProtocol(event.target.value as VideoApiProtocol)}
              className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500"
            >
              <option value="auto">{t('videoApi.protocolAuto')}</option>
              <option value="seedance">{t('videoApi.protocolSeedance')}</option>
              <option value="openai_videos">{t('videoApi.protocolOpenaiVideos')}</option>
            </select>
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between gap-2">
              <label htmlFor={`${id}-model`} className="block text-xs font-medium text-gray-700">
                {t('videoApi.defaultModel')}
              </label>
              <button
                type="button"
                data-testid="video-api-fetch-models-btn"
                disabled={busy || fetchingModels || !state?.configured}
                onClick={() => void handleFetchModels()}
                className="rounded border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-40"
              >
                {fetchingModels ? t('videoApi.fetchingModels') : t('videoApi.fetchModels')}
              </button>
            </div>
            <div className="space-y-1.5">
              <select
                aria-label={t('videoApi.modelSelectLabel')}
                data-testid="video-api-model-select"
                value={selectValue}
                disabled={busy || fetchingModels}
                onChange={event => {
                  if (event.target.value) setDefaultModel(event.target.value)
                }}
                className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500"
              >
                <option value="">{t('videoApi.modelSelectPlaceholder')}</option>
                {selectableModels.map(item => (
                  <option key={item.id} value={item.id}>
                    {item.id}
                  </option>
                ))}
              </select>
              <input
                id={`${id}-model`}
                type="text"
                data-testid="video-api-default-model"
                value={defaultModel}
                disabled={busy}
                maxLength={80}
                placeholder={t('videoApi.defaultModelPlaceholder')}
                onChange={event => setDefaultModel(event.target.value)}
                className="w-full rounded-lg border border-gray-300 px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </div>
          </div>
        </div>

        {selectedCap && (
          <p data-testid="video-api-model-caps" className="rounded-lg border border-gray-200 bg-gray-50 px-3 py-1.5 text-[11px] text-gray-600">
            {t('videoApi.modelCapsSummary', {
              duration: formatDurationRangeText(selectedCap.duration_range) || '—',
              ratios: selectedCap.aspect_ratios.length > 0 ? selectedCap.aspect_ratios.join(' / ') : '—',
              resolutions: selectedCap.resolutions.length > 0 ? selectedCap.resolutions.join(' / ') : '—',
              tasks: selectedCap.tasks.length > 0 ? selectedCap.tasks.join(', ') : '—',
            })}
          </p>
        )}

        <p className="text-[11px] text-gray-500">{t('videoApi.keepSecret')}</p>
        {state?.env_override && (
          <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-900">
            {t('videoApi.envOverride')}
          </p>
        )}
        <div className="flex items-center gap-2">
          <button
            type="submit"
            data-testid="video-api-save-btn"
            disabled={busy || !hasChanges}
            className="rounded-lg bg-indigo-600 px-3 py-2 text-xs text-white disabled:opacity-40"
          >
            {t('videoApi.save')}
          </button>
          <button
            type="button"
            disabled={busy || !state?.api_key_set}
            onClick={() => void clearKey()}
            className="rounded-lg border border-gray-300 px-3 py-2 text-xs disabled:opacity-40"
          >
            {t('videoApi.clearKey')}
          </button>
        </div>
      </form>
      {error && <p role="alert" className="break-words text-xs text-red-600">{error}</p>}
      {notice && <p role="status" className="text-xs text-green-700">{notice}</p>}
    </div>
  )
}
