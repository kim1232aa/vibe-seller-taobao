import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../api'
import type { Profile } from '../types'
import { localizePresets } from './presetI18n'

export interface TaskAISelection {
  profileId: string
  model: string | null
}

interface Preset {
  name: string
  env: Record<string, string>
  models?: { id: string; label: string; i18n?: Record<string, { label?: string }> }[]
}

export type TaskModelPresets = Record<string, Preset>

function defaultModel(profile: Profile | undefined) {
  const env = profile?.env ?? {}
  if (profile?.backend === 'kimi') return env.KIMI_MODEL || env.ANTHROPIC_MODEL
  if (profile?.api_format === 'openai') return env.OPENAI_MODEL || env.ANTHROPIC_MODEL
  return env.ANTHROPIC_MODEL || env.OPENAI_MODEL
}

function normalizeBaseUrl(raw: string | undefined): { full: string; host: string } | null {
  const trimmed = raw?.trim().replace(/\/+$/, '')
  if (!trimmed) return null
  try {
    const parsed = new URL(trimmed.includes('://') ? trimmed : `https://${trimmed}`)
    const host = parsed.host.toLowerCase()
    const pathname = parsed.pathname.replace(/\/+$/, '')
    return { full: `${host}${pathname}`, host }
  } catch {
    const stripped = trimmed.replace(/^https?:\/\//i, '').replace(/\/+$/, '').toLowerCase()
    return { full: stripped, host: stripped.split('/')[0] || '' }
  }
}

function matchPresetByUrl(
  presets: TaskModelPresets,
  rawBaseUrl: string | undefined,
): Preset | undefined {
  const target = normalizeBaseUrl(rawBaseUrl)
  if (!target) return undefined
  const entries = Object.values(presets)
  const exact = entries.find(p => {
    const candidate = normalizeBaseUrl(p.env.ANTHROPIC_BASE_URL || p.env.OPENAI_BASE_URL)
    return candidate?.full === target.full
  })
  if (exact || !target.host) return exact
  const hostMatches = entries.filter(p => {
    const candidate = normalizeBaseUrl(p.env.ANTHROPIC_BASE_URL || p.env.OPENAI_BASE_URL)
    return candidate?.host === target.host
  })
  return hostMatches.length === 1 ? hostMatches[0] : undefined
}

const PROFILE_MODEL_ENV_KEYS = [
  'ANTHROPIC_MODEL',
  'KIMI_MODEL',
  'OPENAI_MODEL',
  'CLAUDE_CODE_SUBAGENT_MODEL',
  'ANTHROPIC_DEFAULT_OPUS_MODEL',
  'ANTHROPIC_DEFAULT_SONNET_MODEL',
  'ANTHROPIC_DEFAULT_HAIKU_MODEL',
  'ANTHROPIC_DEFAULT_FABLE_MODEL',
  'ANTHROPIC_SMALL_FAST_MODEL',
] as const

function configuredProfileModels(profile: Profile | undefined): string[] {
  if (!profile) return []
  const env = profile.env ?? {}
  const explicitModel = (profile as Profile & { model?: string }).model
  const candidates = [
    defaultModel(profile),
    explicitModel,
    ...PROFILE_MODEL_ENV_KEYS.map(key => env[key]),
  ]
  const seen = new Set<string>()
  for (const candidate of candidates) {
    const trimmed = typeof candidate === 'string' ? candidate.trim() : ''
    if (trimmed) seen.add(trimmed)
  }
  return Array.from(seen)
}

interface TaskModelPickerProps {
  profiles: Profile[]
  presets?: TaskModelPresets
  selection: TaskAISelection
  onChange: (selection: TaskAISelection) => void
  disabled?: boolean
}

export function TaskModelPicker({ profiles, presets, selection, onChange, disabled }: TaskModelPickerProps) {
  const { t, i18n } = useTranslation()
  const listId = useId()
  const [poolProfiles, setPoolProfiles] = useState<Profile[]>([])
  const options = [...profiles, ...poolProfiles]
  const profile = options.find(p => p.id === selection.profileId)

  useEffect(() => {
    let active = true
    void api.get('/api/profiles/chatgpt-pool')
      .then(data => {
        if (active && Array.isArray(data?.profiles)) setPoolProfiles(data.profiles)
      })
      .catch(() => {})
    return () => { active = false }
  }, [])
  const [remoteModels, setRemoteModels] = useState<{ id: string; label: string }[]>([])
  const [modelsLoading, setModelsLoading] = useState(false)
  const [modelsError, setModelsError] = useState(false)
  const loadedProfileRef = useRef<string | null>(null)
  const profileIdRef = useRef(selection.profileId)

  const env = profile?.env ?? {}
  const hasRemoteEndpoint = Boolean(
    env.ANTHROPIC_BASE_URL || env.OPENAI_BASE_URL || env.KIMI_BASE_URL ||
    profile?.id.startsWith('chatgpt-pool:')
  )

  useEffect(() => {
    profileIdRef.current = selection.profileId
    loadedProfileRef.current = null
    setRemoteModels([])
    setModelsError(false)
  }, [selection.profileId])

  const loadModels = async (force = false) => {
    if (!profile || disabled) return
    if (!force && loadedProfileRef.current === profile.id) return
    const requestedProfile = profile.id
    setModelsLoading(true)
    setModelsError(false)
    try {
      const data = await api.get(`/api/profiles/${encodeURIComponent(profile.id)}/models`)
      if (profileIdRef.current !== requestedProfile) return
      const hasModelsList = Array.isArray(data?.models)
      const rows = hasModelsList ? data.models : []
      const next = rows
        .filter((row: unknown): row is { id: string; label?: unknown } => (
          typeof row === 'object' && row !== null &&
          typeof (row as { id?: unknown }).id === 'string' &&
          (row as { id: string }).id.trim().length > 0
        ))
        .map((row: { id: string; label?: unknown }) => ({
          id: row.id,
          label: typeof row.label === 'string' && row.label ? row.label : row.id,
        }))
      setRemoteModels(next)
      setModelsError(Boolean(data?.error) || (hasModelsList && next.length === 0))
      loadedProfileRef.current = profile.id
    } catch {
      if (profileIdRef.current === requestedProfile) setModelsError(true)
    } finally {
      if (profileIdRef.current === requestedProfile) setModelsLoading(false)
    }
  }

  useEffect(() => {
    if (!profile || disabled || !hasRemoteEndpoint) return
    void loadModels()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile?.id, disabled, hasRemoteEndpoint])

  const localizedPresets = localizePresets(presets ?? {}, i18n.language)
  const preset = matchPresetByUrl(localizedPresets, env.ANTHROPIC_BASE_URL || env.OPENAI_BASE_URL)
  const fallbackModel = defaultModel(profile)
  const models = new Map<string, string>()
  for (const option of remoteModels) models.set(option.id, option.label)
  if (preset) for (const option of preset.models ?? []) models.set(option.id, option.label)
  for (const id of configuredProfileModels(profile)) {
    if (!models.has(id)) models.set(id, id)
  }
  const modelTitle = modelsError
    ? t('chat.modelsLoadFailed')
    : models.size > 0
      ? `${t('chat.providerDefaultModel')}（${models.size}）`
      : t('chat.providerDefaultModel')

  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <label className="flex items-center gap-1.5 rounded-lg border border-gray-200 bg-gray-50 px-2.5 py-1.5 text-xs text-gray-600">
        {t('chat.taskProvider')}
        <select
          value={selection.profileId}
          onChange={e => onChange({ profileId: e.target.value, model: null })}
          disabled={disabled || options.length === 0}
          className="max-w-40 bg-transparent text-gray-900"
        >
          {!profile && <option value={selection.profileId}>{selection.profileId}</option>}
          {options.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      </label>
      <label className="flex min-w-0 items-center gap-1.5 rounded-lg border border-gray-200 bg-gray-50 px-2.5 py-1.5 text-xs text-gray-600">
        {t('chat.taskModel')}
        <input
          list={listId}
          value={selection.model ?? ''}
          placeholder={fallbackModel || t('chat.providerDefaultModel')}
          title={modelTitle}
          onFocus={() => { void loadModels() }}
          onChange={e => onChange({ ...selection, model: e.target.value })}
          disabled={disabled || !profile}
          maxLength={200}
          className="min-w-0 w-44 bg-transparent text-gray-900"
        />
      </label>
      {selection.model && !disabled && (
        <button
          type="button"
          onClick={() => onChange({ ...selection, model: null })}
          aria-label={t('chat.clearModel', '恢复默认模型')}
          title={t('chat.clearModel', '恢复默认模型（查看全部模型）')}
          className="rounded-lg border border-gray-200 bg-gray-50 px-2 py-1.5 text-xs text-gray-400 hover:text-gray-700 leading-none"
        >
          &times;
        </button>
      )}
      <button
        type="button"
        onClick={() => { void loadModels(true) }}
        disabled={disabled || !profile || modelsLoading}
        title={modelsError ? t('chat.modelsLoadFailed') : t('chat.refreshModels')}
        aria-label={t('chat.refreshModels')}
        className="rounded-lg border border-gray-200 bg-gray-50 px-2 py-1.5 text-xs text-gray-500 hover:text-gray-900 disabled:opacity-40"
      >
        {modelsLoading ? '…' : '↻'}
      </button>
      <datalist id={listId}>
        {[...models].map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </datalist>
    </div>
  )
}
