import {
  checkImageModelAspect,
  getModelImageSizeProfile,
  listAspectOptions,
  listResolutionOptions,
  type ImageSizeChoice,
} from '../../constants/modelImageSizes'
import type { ModelCapability } from './types'

export const ALL_RESOLUTION_TIERS = ['1k', '2k', '4k'] as const
export const ALL_ASPECT_CHOICES = [
  '1:1',
  '3:4',
  '4:3',
  '16:9',
  '9:16',
  '3:2',
  '2:3',
  '21:9',
] as const

export type ResolutionFilterOption = {
  value: string
  label: string
  enabled: boolean
  reason?: string
  aspects: string[]
}

export type AspectFilterOption = {
  value: string
  label: string
  enabled: boolean
  reason?: string
  dimensions?: string
}

export type ModelSizingSummary = {
  isVideo: boolean
  unsupportedModelTier: boolean
  knownProfile: boolean
  allowsAutoAspect: boolean
  resolutions: ResolutionFilterOption[]
  defaultResolution: string
  defaultAspect: string
  getAspectOptions: (selectedOutputSize: string) => AspectFilterOption[]
}

function normalizeStrategyFromModel(modelId: string | undefined): {
  strategy: string
  explicitTier: string | null
  state: ReturnType<typeof checkImageModelAspect>['state']
} {
  const check = checkImageModelAspect(modelId, '1:1')
  const bare = (modelId ?? '').trim().toLowerCase().split(/[:/]/).at(-1) ?? ''
  const norm = bare.replace(/[.-]/g, '_')
  const tierMatch = norm.match(/_(\d+k)$/)
  const explicitTier = tierMatch ? tierMatch[1].toLowerCase() : null
  let strategy = norm.replace(/_\d+k$/, '')
  strategy = strategy
    .replace(/_(?:\d{6}|\d{8}|\d{4}_\d{2}_\d{2})$/, '')
    .replace(/^(seedream|seedance)_/, 'doubao_$1_')
    .replace(/^doubao_seedream_5_0(?=_|$)/, 'doubao_seedream_5')
    .replace(/^doubao_seedance_2_0(?=_|$)/, 'doubao_seedance_2')
  return { strategy, explicitTier, state: check.state }
}

function tierDisplayLabel(value: string): string {
  if (value === 'rec') return '官方推荐'
  return value.toUpperCase()
}

export function getFreeStudioModelSizing(
  modelId: string | undefined,
  backendCap?: ModelCapability,
): ModelSizingSummary {
  const cleanModel = (modelId ?? '').trim()
  const { strategy, explicitTier, state } = normalizeStrategyFromModel(cleanModel)

  if (state === 'video' || backendCap?.is_video) {
    return {
      isVideo: true,
      unsupportedModelTier: false,
      knownProfile: true,
      allowsAutoAspect: false,
      resolutions: ALL_RESOLUTION_TIERS.map(v => ({
        value: v,
        label: tierDisplayLabel(v),
        enabled: false,
        reason: '视频模型不支持图片生成',
        aspects: [],
      })),
      defaultResolution: '',
      defaultAspect: '',
      getAspectOptions: () => [],
    }
  }

  if (state !== 'unknown') {
    const profile = getModelImageSizeProfile(strategy)
    const profileResolutions = listResolutionOptions(profile)
    const legalValues = new Set(
      explicitTier
        ? profileResolutions.some(r => r.value.toLowerCase() === explicitTier)
          ? [explicitTier]
          : []
        : profileResolutions.map(r => r.value.toLowerCase()),
    )

    if (explicitTier && legalValues.size === 0) {
      return {
        isVideo: false,
        unsupportedModelTier: true,
        knownProfile: true,
        allowsAutoAspect: false,
        resolutions: ALL_RESOLUTION_TIERS.map(v => ({
          value: v,
          label: tierDisplayLabel(v),
          enabled: false,
          reason: `模型 ${cleanModel} 的档位不在规格表内`,
          aspects: [],
        })),
        defaultResolution: '',
        defaultAspect: '',
        getAspectOptions: () => [],
      }
    }

    const displayTierKeys: string[] = [...ALL_RESOLUTION_TIERS]
    for (const r of profileResolutions) {
      const lower = r.value.toLowerCase()
      if (!displayTierKeys.includes(lower)) {
        displayTierKeys.push(lower)
      }
    }

    const sizeLookup = (tierLower: string): ImageSizeChoice[] => {
      const matchKey = profileResolutions.find(r => r.value.toLowerCase() === tierLower)?.value
      if (!matchKey) return []
      return listAspectOptions(profile, matchKey)
    }

    const legalLabels = [...legalValues].map(tierDisplayLabel).join(' / ')
    const resolutions: ResolutionFilterOption[] = displayTierKeys.map(tier => {
      const enabled = legalValues.has(tier)
      const choices = enabled ? sizeLookup(tier) : []
      return {
        value: tier,
        label: tierDisplayLabel(tier),
        enabled,
        reason: enabled ? undefined : `当前模型仅支持 ${legalLabels}`,
        aspects: choices.map(c => c.aspect),
      }
    })

    const defRes = explicitTier ?? profile.defaultResolution.toLowerCase()
    const defAspects = sizeLookup(defRes).map(c => c.aspect)
    const defAspect = defAspects.includes(profile.defaultAspect)
      ? profile.defaultAspect
      : (defAspects[0] ?? '1:1')

    return {
      isVideo: false,
      unsupportedModelTier: false,
      knownProfile: true,
      allowsAutoAspect: false,
      resolutions,
      defaultResolution: defRes,
      defaultAspect: defAspect,
      getAspectOptions: (selectedOutputSize: string) => {
        const activeTier = selectedOutputSize.toLowerCase()
        const choices = sizeLookup(activeTier)
        const byAspect = new Map(choices.map(c => [c.aspect, c]))
        const allAspects: string[] = [...ALL_ASPECT_CHOICES]
        for (const c of choices) {
          if (!allAspects.includes(c.aspect)) allAspects.push(c.aspect)
        }
        return allAspects.map(aspect => {
          const hit = byAspect.get(aspect)
          return {
            value: aspect,
            label: aspect,
            enabled: Boolean(hit),
            reason: hit ? undefined : `${tierDisplayLabel(activeTier)} 档位不支持 ${aspect}`,
            dimensions: hit ? `${hit.width}×${hit.height}` : undefined,
          }
        })
      },
    }
  }

  // Backend-reported capabilities (e.g. kie catalog models or gemini-2.5) or generic fallback
  if (backendCap && backendCap.resolutions.length > 0) {
    const legalMap = new Map(backendCap.resolutions.map(r => [r.value.toLowerCase(), r]))
    const displayTiers: string[] = [...ALL_RESOLUTION_TIERS]
    for (const r of backendCap.resolutions) {
      const lower = r.value.toLowerCase()
      if (!displayTiers.includes(lower)) displayTiers.push(lower)
    }
    const legalLabels = backendCap.resolutions.map(r => r.label).join(' / ')
    const resolutions: ResolutionFilterOption[] = displayTiers.map(tier => {
      const hit = legalMap.get(tier)
      return {
        value: tier,
        label: hit?.label ?? tierDisplayLabel(tier),
        enabled: Boolean(hit),
        reason: hit ? undefined : `当前模型仅支持 ${legalLabels}`,
        aspects: hit ? hit.aspects : [],
      }
    })
    return {
      isVideo: false,
      unsupportedModelTier: backendCap.unsupported_model_tier,
      knownProfile: backendCap.known_profile,
      allowsAutoAspect: backendCap.allows_auto_aspect,
      resolutions,
      defaultResolution: backendCap.default_resolution || backendCap.resolutions[0].value,
      defaultAspect: backendCap.default_aspect || '1:1',
      getAspectOptions: (selectedOutputSize: string) => {
        const hit = legalMap.get(selectedOutputSize.toLowerCase())
        const legal = new Set(hit?.aspects ?? [])
        const all: string[] = [...ALL_ASPECT_CHOICES]
        for (const a of legal) {
          if (!all.includes(a)) all.push(a)
        }
        const out: AspectFilterOption[] = []
        if (backendCap.allows_auto_aspect) {
          out.push({ value: '', label: '自动', enabled: true })
        }
        for (const aspect of all) {
          const ok = legal.has(aspect)
          out.push({
            value: aspect,
            label: aspect,
            enabled: ok,
            reason: ok ? undefined : `当前档位不支持 ${aspect}`,
          })
        }
        return out
      },
    }
  }

  const isGemini25 = cleanModel.toLowerCase().includes('gemini-2.5')
  const genericLegal = new Set<string>(isGemini25 ? ['1k'] : ALL_RESOLUTION_TIERS)
  return {
    isVideo: false,
    unsupportedModelTier: false,
    knownProfile: false,
    allowsAutoAspect: true,
    resolutions: ALL_RESOLUTION_TIERS.map(tier => {
      const enabled = genericLegal.has(tier)
      return {
        value: tier,
        label: tierDisplayLabel(tier),
        enabled,
        reason: enabled ? undefined : 'Gemini 2.5 仅支持默认 1K 档位',
        aspects: enabled ? [...ALL_ASPECT_CHOICES] : [],
      }
    }),
    defaultResolution: isGemini25 ? '1k' : '2k',
    defaultAspect: '',
    getAspectOptions: () => [
      { value: '', label: '自动', enabled: true },
      ...ALL_ASPECT_CHOICES.slice(0, 7).map(aspect => ({
        value: aspect,
        label: aspect,
        enabled: true,
      })),
    ],
  }
}

export function clampModelSizeSelection(
  modelId: string | undefined,
  outputSize: string,
  aspectRatio: string,
  backendCap?: ModelCapability,
): { outputSize: string; aspectRatio: string } {
  const sizing = getFreeStudioModelSizing(modelId, backendCap)
  if (sizing.isVideo || sizing.unsupportedModelTier) {
    return { outputSize: '', aspectRatio: '' }
  }
  const enabledRes = sizing.resolutions.filter(r => r.enabled)
  const chosenRes =
    enabledRes.find(r => r.value === outputSize.toLowerCase())?.value ??
    enabledRes.find(r => r.value === sizing.defaultResolution)?.value ??
    enabledRes[0]?.value ??
    '2k'

  const aspectOpts = sizing.getAspectOptions(chosenRes).filter(a => a.enabled)
  const hasMatch = aspectOpts.some(a => a.value === aspectRatio)
  const chosenAspect = hasMatch
    ? aspectRatio
    : (aspectOpts.find(a => a.value === sizing.defaultAspect)?.value ?? aspectOpts[0]?.value ?? '1:1')

  return { outputSize: chosenRes, aspectRatio: chosenAspect }
}
