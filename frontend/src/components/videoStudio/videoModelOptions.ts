import type {
  VideoApiModelCapability,
  VideoApiProtocol,
  VideoModelDurationRange,
  StudioCatalog,
} from '../../videoStudioTypes'

export const SEEDANCE_FALLBACK_MODELS: VideoApiModelCapability[] = [
  {
    id: 'seedance-2.5',
    aliases: [],
    duration_range: { min: 5, max: 30, step: null, default: 10 },
    aspect_ratios: ['9:16', '16:9', '1:1'],
    resolutions: ['720p'],
    tasks: ['image_to_video'],
    protocol: 'seedance',
  },
  {
    id: 'seedance-2.0',
    aliases: [],
    duration_range: { min: 5, max: 30, step: null, default: 10 },
    aspect_ratios: ['9:16', '16:9', '1:1'],
    resolutions: ['720p'],
    tasks: ['image_to_video'],
    protocol: 'seedance',
  },
]

const SEEDANCE_DEFAULT_DURATIONS = ['5', '10', '15', '30']
const OPENAI_DEFAULT_DURATIONS = ['5', '8', '10', '15']
const OPENAI_SUPPORTED_RATIOS = ['9:16', '16:9']
const SEEDANCE_SUPPORTED_RATIOS = ['9:16', '16:9', '1:1']

export function resolveRemoteVideoModels(
  catalog: StudioCatalog | null,
  fetchedModels?: VideoApiModelCapability[] | null,
): VideoApiModelCapability[] {
  if (fetchedModels && fetchedModels.length > 0) {
    return fetchedModels
  }
  const catalogModels = catalog?.video_api?.models
  if (catalogModels && catalogModels.length > 0) {
    return catalogModels
  }
  const fallback = catalog?.video_api?.fallback_models
  if (fallback && fallback.length > 0) {
    return fallback
  }
  return SEEDANCE_FALLBACK_MODELS
}

export function findVideoModelCapability(
  modelId: string,
  models: VideoApiModelCapability[],
): VideoApiModelCapability | undefined {
  const clean = modelId.trim()
  if (!clean) return undefined
  return models.find(
    item => item.id === clean || (item.aliases ?? []).includes(clean),
  )
}

export function resolveEffectiveProtocol(
  modelId: string,
  settingsProtocol?: VideoApiProtocol,
): 'seedance' | 'openai_videos' {
  if (settingsProtocol === 'seedance' || settingsProtocol === 'openai_videos') {
    return settingsProtocol
  }
  return modelId.trim().toLowerCase().startsWith('seedance-')
    ? 'seedance'
    : 'openai_videos'
}

export function getRatioOptionsForModel(
  modelId: string,
  models: VideoApiModelCapability[],
  settingsProtocol?: VideoApiProtocol,
): string[] {
  const proto = resolveEffectiveProtocol(modelId, settingsProtocol)
  const cap = findVideoModelCapability(modelId, models)
  const capAspects = (cap?.aspect_ratios ?? []).filter(Boolean)
  if (proto === 'openai_videos') {
    if (capAspects.length > 0) {
      const supported = capAspects.filter(a => OPENAI_SUPPORTED_RATIOS.includes(a))
      if (supported.length > 0) return supported
    }
    return [...OPENAI_SUPPORTED_RATIOS]
  }
  if (capAspects.length > 0) return capAspects
  return [...SEEDANCE_SUPPORTED_RATIOS]
}

export function getDurationOptionsForModel(
  modelId: string,
  models: VideoApiModelCapability[],
  settingsProtocol?: VideoApiProtocol,
): {
  options: string[]
  defaultDuration: string
  range: VideoModelDurationRange | null
} {
  const proto = resolveEffectiveProtocol(modelId, settingsProtocol)
  const cap = findVideoModelCapability(modelId, models)
  const dr = cap?.duration_range
  if (proto === 'seedance' && (!dr || dr.step == null)) {
    return {
      options: [...SEEDANCE_DEFAULT_DURATIONS],
      defaultDuration: dr?.default != null ? String(dr.default) : '10',
      range: dr ?? null,
    }
  }
  if (dr && dr.min != null && dr.max != null && dr.max >= dr.min) {
    const step = dr.step != null && dr.step > 0 ? dr.step : 1
    const raw: string[] = []
    for (let v = dr.min; v <= dr.max; v += step) {
      raw.push(String(v))
    }
    let options = raw
    if (raw.length > 30) {
      const picked = new Set<string>([String(dr.min), String(dr.max)])
      if (dr.default != null) picked.add(String(dr.default))
      for (const preset of [5, 8, 10, 15, 20, 30, 45, 60]) {
        if (preset >= dr.min && preset <= dr.max && (preset - dr.min) % step === 0) {
          picked.add(String(preset))
        }
      }
      options = Array.from(picked).sort((a, b) => Number(a) - Number(b))
    }
    const defVal =
      dr.default != null && options.includes(String(dr.default))
        ? String(dr.default)
        : options[0] ?? '10'
    return { options, defaultDuration: defVal, range: dr }
  }
  if (proto === 'seedance') {
    return {
      options: [...SEEDANCE_DEFAULT_DURATIONS],
      defaultDuration: '10',
      range: null,
    }
  }
  return {
    options: [...OPENAI_DEFAULT_DURATIONS],
    defaultDuration: '10',
    range: null,
  }
}

export function formatDurationRangeText(
  range?: VideoModelDurationRange | null,
): string {
  if (!range) return ''
  const { min, max, step, default: defVal } = range
  if (min == null && max == null) return ''
  const span =
    min != null && max != null
      ? `${min}–${max}s`
      : min != null
        ? `>=${min}s`
        : `<=${max}s`
  const parts = [span]
  if (step != null && step > 1) parts.push(`step ${step}s`)
  if (defVal != null) parts.push(`default ${defVal}s`)
  return parts.join(', ')
}
