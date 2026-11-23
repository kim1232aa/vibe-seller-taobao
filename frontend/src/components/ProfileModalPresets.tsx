import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import type { ProfileApiFormat, ProfileBackend } from '../types'
import { effectiveWindowLabel } from './contextWindow'

export interface ModelChipOption {
  id: string
  label: string
  context?: string
  vision?: boolean
  i18n?: Record<string, { label?: string }>
}

/** Provider-preset picker and engine/protocol selectors for the AI
 *  profile modal.
 *
 *  Extracted from ProfileModal.tsx to keep that file under the
 *  800-line limit. Grouped presets (e.g. "Alibaba Cloud", "GLM")
 *  collapse into one top-level button that reveals its variant
 *  sub-row; everything else renders as a standalone button.
 */

export interface PresetEntry {
  kind: 'preset' | 'group'
  id?: string
  label?: string
  group?: string
  groupLabel?: string
}

/** Top-level provider entries: standalone presets stay as-is; presets
 *  sharing a `group` collapse into one entry (first occurrence wins
 *  ordering). */
function useProviderEntries(
  presets: Record<
    string,
    { name: string; group?: string; groupLabel?: string }
  >,
): PresetEntry[] {
  return useMemo(() => {
    const seen = new Set<string>()
    const entries: PresetEntry[] = []
    for (const [id, p] of Object.entries(presets)) {
      if (p.group) {
        if (!seen.has(p.group)) {
          seen.add(p.group)
          entries.push({
            kind: 'group',
            group: p.group,
            groupLabel: p.groupLabel || p.group,
          })
        }
      } else {
        entries.push({ kind: 'preset', id, label: p.name })
      }
    }
    return entries
  }, [presets])
}

export function ProfileModalPresets({
  presets,
  selectedPreset,
  selectedGroup,
  setSelectedGroup,
  applyPreset,
  selectKimiCli,
  selectCustom,
}: {
  presets: Record<
    string,
    { name: string; group?: string; groupLabel?: string; variant?: string }
  >
  selectedPreset: string
  selectedGroup: string
  setSelectedGroup: (group: string) => void
  applyPreset: (presetId: string) => void
  selectKimiCli: () => void
  selectCustom: () => void
}) {
  const { t } = useTranslation()
  const providerEntries = useProviderEntries(presets)

  const groupVariants = (group: string) =>
    Object.entries(presets)
      .filter(([, p]) => p.group === group)
      .map(([id, p]) => ({ id, label: p.variant || p.name }))

  const btn = (active: boolean) =>
    `px-4 py-2 rounded-lg text-sm font-medium transition-colors ${
      active
        ? 'bg-indigo-600 text-white'
        : 'bg-gray-100 text-gray-700 hover:bg-gray-200'
    }`

  return (
    <div data-testid="profile-modal-presets">
      <label className="block text-sm font-medium text-gray-700 mb-1">
        {t('profiles.envPresets')}
      </label>
      <div className="flex flex-wrap gap-2">
        {providerEntries.map((entry) =>
          entry.kind === 'preset' ? (
            <button
              key={entry.id}
              type="button"
              onClick={() => applyPreset(entry.id!)}
              className={btn(selectedPreset === entry.id)}
            >
              {entry.label}
            </button>
          ) : (
            <button
              key={entry.group}
              type="button"
              onClick={() => {
                // Open the group AND apply its first variant so the
                // fields populate immediately (rather than leaving the
                // previously-selected provider's values in place).
                // Re-clicking an already-open group is a no-op so a
                // typed key isn't wiped.
                if (selectedGroup === entry.group) return
                const first = groupVariants(entry.group!)[0]
                if (first) applyPreset(first.id)
                else setSelectedGroup(entry.group!)
              }}
              className={btn(selectedGroup === entry.group)}
            >
              {entry.groupLabel} ›
            </button>
          )
        )}
        <button
          type="button"
          data-testid="preset-kimi-cli"
          onClick={selectKimiCli}
          className={btn(selectedPreset === 'kimi_cli')}
        >
          {t('profiles.kimiCliPreset')}
        </button>
        <button
          type="button"
          onClick={selectCustom}
          className={btn(selectedPreset === 'custom')}
        >
          {t('profiles.custom')}
        </button>
      </div>

      {/* Variant sub-row for the selected group */}
      {selectedGroup && (
        <div className="flex flex-wrap gap-2 mt-2 pl-3 border-l-2 border-indigo-200">
          {groupVariants(selectedGroup).map((v) => (
            <button
              key={v.id}
              type="button"
              onClick={() => applyPreset(v.id)}
              className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-colors ${
                selectedPreset === v.id
                  ? 'bg-indigo-600 text-white'
                  : 'bg-gray-100 text-gray-700 hover:bg-gray-200'
              }`}
            >
              {v.label}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

const BACKEND_HINT_KEY: Record<ProfileBackend, string> = {
  auto: 'profiles.backendHintAuto',
  claude: 'profiles.backendHintClaude',
  kimi: 'profiles.backendHintKimi',
  direct: 'profiles.backendHintDirect',
}

export function ProfileEngineFields({
  backend,
  apiFormat,
  onBackendChange,
  onApiFormatChange,
}: {
  backend: ProfileBackend
  apiFormat: ProfileApiFormat
  onBackendChange: (value: ProfileBackend) => void
  onApiFormatChange: (value: ProfileApiFormat) => void
}) {
  const { t } = useTranslation()
  const showProtocol = backend === 'direct' || backend === 'auto'

  return (
    <div data-testid="profile-engine-fields" className="space-y-1.5">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label
            htmlFor="profile-backend-select"
            className="block text-sm font-medium text-gray-700 mb-1"
          >
            {t('profiles.backendLabel')}
          </label>
          <select
            id="profile-backend-select"
            data-testid="profile-backend-select"
            value={backend}
            onChange={(e) => onBackendChange(e.target.value as ProfileBackend)}
            className="w-full px-3 py-2 border rounded-lg text-sm bg-white focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
          >
            <option value="auto">{t('profiles.backendAuto')}</option>
            <option value="claude">{t('profiles.backendClaude')}</option>
            <option value="kimi">{t('profiles.backendKimi')}</option>
            <option value="direct">{t('profiles.backendDirect')}</option>
          </select>
        </div>
        {showProtocol && (
          <div>
            <label
              htmlFor="profile-api-format-select"
              className="block text-sm font-medium text-gray-700 mb-1"
            >
              {t('profiles.apiFormatLabel')}
            </label>
            <select
              id="profile-api-format-select"
              data-testid="profile-api-format-select"
              value={apiFormat}
              onChange={(e) =>
                onApiFormatChange(e.target.value as ProfileApiFormat)
              }
              className="w-full px-3 py-2 border rounded-lg text-sm bg-white focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
            >
              <option value="auto">{t('profiles.apiFormatAuto')}</option>
              <option value="anthropic">
                {t('profiles.apiFormatAnthropic')}
              </option>
              <option value="openai">{t('profiles.apiFormatOpenai')}</option>
            </select>
          </div>
        )}
      </div>
      <p className="text-xs text-gray-500">{t(BACKEND_HINT_KEY[backend])}</p>
    </div>
  )
}

export function ProfileModelChips({
  options,
  currentModel,
  maxContextOverride,
  onSelect,
}: {
  options: ModelChipOption[]
  currentModel: string
  maxContextOverride: string
  onSelect: (opt: ModelChipOption) => void
}) {
  const { t } = useTranslation()
  if (options.length === 0) return null

  return (
    <>
      <div className="flex flex-wrap gap-2 mb-2">
        {options.map((m) => {
          const active = currentModel === m.id
          const win = effectiveWindowLabel(m.id, m.context, maxContextOverride)
          return (
            <button
              key={m.id}
              type="button"
              onClick={() => onSelect(m)}
              className={`px-3 py-1.5 rounded-lg text-sm font-medium transition-colors flex items-center gap-1.5 ${
                active
                  ? 'bg-indigo-600 text-white'
                  : 'bg-gray-100 text-gray-700 hover:bg-gray-200'
              }`}
            >
              <span>{m.label}</span>
              {win && (
                <span
                  title={t('profiles.contextBadgeTitle')}
                  data-testid={`context-badge-${m.id}`}
                  className={`text-[10px] px-1 rounded ${
                    active ? 'bg-indigo-500' : 'bg-gray-200 text-gray-600'
                  }`}
                >
                  {win}
                </span>
              )}
              {m.vision === true && (
                <span
                  className={`text-[10px] px-1 rounded ${
                    active
                      ? 'bg-indigo-500'
                      : 'bg-emerald-100 text-emerald-700'
                  }`}
                >
                  {t('profiles.vision')}
                </span>
              )}
              {m.vision === false && (
                <span
                  className={`text-[10px] px-1 rounded ${
                    active ? 'bg-indigo-500' : 'bg-gray-200 text-gray-500'
                  }`}
                >
                  {t('profiles.textOnly')}
                </span>
              )}
            </button>
          )
        })}
      </div>
      <p className="text-xs text-gray-500 mb-2">
        {t('profiles.contextBadgeHint')}
      </p>
    </>
  )
}
