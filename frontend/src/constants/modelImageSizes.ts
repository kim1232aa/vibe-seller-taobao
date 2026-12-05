/**
 * Official size / resolution capabilities of image & video models.
 * Ported from OneMix_Fusion `frontend/src/constants/modelImageSizes.ts`.
 * Do not invent widths/heights outside these profiles.
 */

export type ImageSizeChoice = {
  aspect: string
  label: string
  width: number
  height: number
}

export type ImageResolutionChoice = {
  value: string
  label: string
}

export type ModelImageSizeProfile = {
  sizeFormat: 'seedream' | 'qwen' | 'tier'
  resolutions: ImageResolutionChoice[]
  sizesByResolution: Record<string, ImageSizeChoice[]>
  defaultResolution: string
  defaultAspect: string
  source: string
}

function choice(aspect: string, width: number, height: number, label?: string): ImageSizeChoice {
  return { aspect, width, height, label: label ?? `${aspect}（${width}×${height}）` }
}

const SEEDREAM_5_LITE_2K: ImageSizeChoice[] = [
  choice('1:1', 2048, 2048),
  choice('4:3', 2304, 1728),
  choice('3:4', 1728, 2304),
  choice('16:9', 2848, 1600),
  choice('9:16', 1600, 2848),
  choice('3:2', 2496, 1664),
  choice('2:3', 1664, 2496),
  choice('21:9', 3136, 1344),
]

const SEEDREAM_5_LITE_3K: ImageSizeChoice[] = [
  choice('1:1', 3072, 3072),
  choice('4:3', 3456, 2592),
  choice('3:4', 2592, 3456),
  choice('16:9', 4096, 2304),
  choice('9:16', 2304, 4096),
  choice('3:2', 3744, 2496),
  choice('2:3', 2496, 3744),
  choice('21:9', 4704, 2016),
]

const SEEDREAM_4_5_2K: ImageSizeChoice[] = [
  choice('1:1', 2048, 2048),
  choice('4:3', 2304, 1728),
  choice('3:4', 1728, 2304),
  choice('16:9', 2560, 1440),
  choice('9:16', 1440, 2560),
  choice('3:2', 2496, 1664),
  choice('2:3', 1664, 2496),
  choice('21:9', 3024, 1296),
]

const SEEDREAM_4_4K: ImageSizeChoice[] = [
  choice('1:1', 4096, 4096),
  choice('4:3', 4694, 3520),
  choice('3:2', 4992, 3328),
  choice('16:9', 5404, 3040),
  choice('21:9', 6198, 2656),
]

const SEEDREAM_4_1K: ImageSizeChoice[] = [choice('1:1', 1024, 1024)]

const SEEDREAM_4_2K: ImageSizeChoice[] = [
  choice('1:1', 2048, 2048),
  choice('4:3', 2304, 1728),
  choice('3:2', 2496, 1664),
  choice('16:9', 2560, 1440),
  choice('21:9', 3024, 1296),
]

const SEEDREAM_5_PRO_1K = SEEDREAM_4_1K
const SEEDREAM_5_PRO_2K = SEEDREAM_4_2K

const QWEN_IMAGE_2_RECOMMENDED: ImageSizeChoice[] = [
  choice('1:1', 2048, 2048, '1:1 · 2048×2048（默认）'),
  choice('16:9', 2688, 1536, '16:9 · 2688×1536'),
  choice('9:16', 1536, 2688, '9:16 · 1536×2688'),
  choice('4:3', 2368, 1728, '4:3 · 2368×1728'),
  choice('3:4', 1728, 2368, '3:4 · 1728×2368'),
]

const PROFILE_SEEDREAM_5_LITE: ModelImageSizeProfile = {
  sizeFormat: 'seedream',
  resolutions: [
    { value: '2K', label: '2K' },
    { value: '3K', label: '3K' },
  ],
  sizesByResolution: { '2K': SEEDREAM_5_LITE_2K, '3K': SEEDREAM_5_LITE_3K },
  defaultResolution: '2K',
  defaultAspect: '1:1',
  source: 'Volcengine Seedream 5.0 lite size（2K/3K + 推荐宽高）',
}

const PROFILE_SEEDREAM_5_PRO: ModelImageSizeProfile = {
  sizeFormat: 'seedream',
  resolutions: [
    { value: '1K', label: '1K' },
    { value: '2K', label: '2K' },
  ],
  sizesByResolution: { '1K': SEEDREAM_5_PRO_1K, '2K': SEEDREAM_5_PRO_2K },
  defaultResolution: '2K',
  defaultAspect: '1:1',
  source: 'Volcengine Seedream 5.0 pro size（1K/2K）',
}

const PROFILE_SEEDREAM_4_5: ModelImageSizeProfile = {
  sizeFormat: 'seedream',
  resolutions: [
    { value: '2K', label: '2K' },
    { value: '4K', label: '4K' },
  ],
  sizesByResolution: { '2K': SEEDREAM_4_5_2K, '4K': SEEDREAM_4_4K },
  defaultResolution: '2K',
  defaultAspect: '1:1',
  source: 'Volcengine Seedream 4.5 size（2K/4K + 推荐宽高）',
}

const PROFILE_SEEDREAM_4_0: ModelImageSizeProfile = {
  sizeFormat: 'seedream',
  resolutions: [
    { value: '1K', label: '1K' },
    { value: '2K', label: '2K' },
    { value: '4K', label: '4K' },
  ],
  sizesByResolution: { '1K': SEEDREAM_4_1K, '2K': SEEDREAM_4_2K, '4K': SEEDREAM_4_4K },
  defaultResolution: '2K',
  defaultAspect: '1:1',
  source: 'Volcengine Seedream 4.0 size（1K/2K/4K + 推荐宽高）',
}

const PROFILE_QWEN_IMAGE_2: ModelImageSizeProfile = {
  sizeFormat: 'qwen',
  resolutions: [{ value: 'rec', label: '官方推荐' }],
  sizesByResolution: { rec: QWEN_IMAGE_2_RECOMMENDED },
  defaultResolution: 'rec',
  defaultAspect: '1:1',
  source: '阿里云百炼 qwen-image-api 推荐分辨率',
}

const SEEDANCE_ASPECTS: ImageSizeChoice[] = [
  choice('16:9', 1280, 720),
  choice('9:16', 720, 1280),
  choice('1:1', 720, 720),
  choice('4:3', 960, 720),
  choice('3:4', 720, 960),
  choice('21:9', 1680, 720),
  choice('adaptive', 720, 1280, 'adaptive（按首帧自适应）'),
]

export const PROFILE_SEEDANCE_VIDEO: ModelImageSizeProfile = {
  sizeFormat: 'tier',
  resolutions: [
    { value: '720p', label: '720p' },
    { value: '480p', label: '480p' },
  ],
  sizesByResolution: { '720p': SEEDANCE_ASPECTS, '480p': SEEDANCE_ASPECTS },
  defaultResolution: '720p',
  defaultAspect: '9:16',
  source: '火山方舟 Seedance 2.0 /contents/generations/tasks',
}

const STRATEGY_SIZE_PROFILES: Record<string, ModelImageSizeProfile> = {
  doubao_seedream_5: PROFILE_SEEDREAM_5_LITE,
  doubao_seedream_5_lite: PROFILE_SEEDREAM_5_LITE,
  doubao_seedream_5_pro: PROFILE_SEEDREAM_5_PRO,
  doubao_seedream_4_5: PROFILE_SEEDREAM_4_5,
  doubao_seedream_4_0: PROFILE_SEEDREAM_4_0,
  doubao_seedance_2_mini: PROFILE_SEEDANCE_VIDEO,
  doubao_seedance_2_fast: PROFILE_SEEDANCE_VIDEO,
  doubao_seedance_2: PROFILE_SEEDANCE_VIDEO,
  qwen_image_2_0_pro: PROFILE_QWEN_IMAGE_2,
  qwen_image_2_0_pro_2026_06_22: PROFILE_QWEN_IMAGE_2,
  qwen_image_2_0: PROFILE_QWEN_IMAGE_2,
}

export const FALLBACK_IMAGE_SIZE_PROFILE = PROFILE_SEEDREAM_5_LITE

export function getModelImageSizeProfile(strategy: string): ModelImageSizeProfile {
  return STRATEGY_SIZE_PROFILES[strategy] ?? FALLBACK_IMAGE_SIZE_PROFILE
}

export function listAspectOptions(profile: ModelImageSizeProfile, resolution: string): ImageSizeChoice[] {
  return profile.sizesByResolution[resolution] ?? profile.sizesByResolution[profile.defaultResolution] ?? []
}

export function listResolutionOptions(profile: ModelImageSizeProfile): ImageResolutionChoice[] {
  return profile.resolutions
}

export function defaultAspectForKind(
  strategy: string,
  kind: 'main' | 'detail' | 'video',
  resolution?: string,
): string {
  const profile = getModelImageSizeProfile(strategy)
  if (kind === 'main') return profile.defaultAspect
  const res = resolution && profile.sizesByResolution[resolution] ? resolution : profile.defaultResolution
  const aspects = listAspectOptions(profile, res)
  for (const prefer of ['9:16', '2:3', '3:4'] as const) {
    if (aspects.some(a => a.aspect === prefer)) return prefer
  }
  return profile.defaultAspect
}

export function clampSlotImageSize(
  strategy: string,
  aspect_ratio?: string,
  resolution?: string,
  options?: { kind?: 'main' | 'detail' | 'video' },
): { aspect_ratio: string; resolution: string } {
  const profile = getModelImageSizeProfile(strategy)
  const res = resolution && profile.sizesByResolution[resolution] ? resolution : profile.defaultResolution
  const aspects = listAspectOptions(profile, res)
  const fallback = defaultAspectForKind(strategy, options?.kind ?? 'main', res)
  const aspect = aspect_ratio && aspects.some(a => a.aspect === aspect_ratio) ? aspect_ratio : fallback
  return { aspect_ratio: aspect, resolution: res }
}

export function resolveModelSizeString(
  strategy: string,
  aspect_ratio?: string,
  resolution?: string,
  options?: { kind?: 'main' | 'detail' | 'video' },
): string {
  const profile = getModelImageSizeProfile(strategy)
  const clamped = clampSlotImageSize(strategy, aspect_ratio, resolution, options)
  if (profile.sizeFormat === 'tier') return clamped.resolution
  const hit = listAspectOptions(profile, clamped.resolution).find(a => a.aspect === clamped.aspect_ratio)
  const w = hit?.width ?? 2048
  const h = hit?.height ?? 2048
  if (profile.sizeFormat === 'qwen') return `${w}*${h}`
  return `${w}x${h}`
}

export function defaultsForStrategy(strategy: string): { aspect_ratio: string; resolution: string } {
  const p = getModelImageSizeProfile(strategy)
  return { aspect_ratio: p.defaultAspect, resolution: p.defaultResolution }
}

export function describeSizeProfile(strategy: string): string {
  const p = getModelImageSizeProfile(strategy)
  const res = p.resolutions.map(r => r.label).join(' / ')
  return `${res} · ${p.source}`
}

export type ImageModelAspectCheck =
  | { state: 'unknown' }
  | { state: 'video' }
  | { state: 'unsupportedTier'; resolutions: string[] }
  | { state: 'unsupported'; aspects: string[] }
  | { state: 'supported'; resolution: string; size: ImageSizeChoice }

/** Workbench model IDs can carry a gateway prefix, a vendor path and a release date. */
export function checkImageModelAspect(modelId: string | undefined, aspect: string): ImageModelAspectCheck {
  const bare = (modelId ?? '').trim().toLowerCase().split(/[:/]/).at(-1) ?? ''
  const model = bare.replace(/[.-]/g, '_')
  const tier = model.match(/_(\d+k)$/)?.[1]?.toUpperCase()
  let strategy = model.replace(/_\d+k$/, '')
  if (!Object.hasOwn(STRATEGY_SIZE_PROFILES, strategy)) {
    strategy = strategy.replace(/_(?:\d{6}|\d{8}|\d{4}_\d{2}_\d{2})$/, '')
      .replace(/^(seedream|seedance)_/, 'doubao_$1_')
      .replace(/^doubao_seedream_5_0(?=_|$)/, 'doubao_seedream_5')
      .replace(/^doubao_seedance_2_0(?=_|$)/, 'doubao_seedance_2')
  }
  if (!Object.hasOwn(STRATEGY_SIZE_PROFILES, strategy)) return { state: 'unknown' }
  const profile = getModelImageSizeProfile(strategy)
  if (profile.sizeFormat === 'tier') return { state: 'video' }
  const resolution = tier ?? profile.defaultResolution
  if (!Object.hasOwn(profile.sizesByResolution, resolution)) return { state: 'unsupportedTier', resolutions: profile.resolutions.map(r => r.label) }
  const choices = listAspectOptions(profile, resolution)
  const size = choices.find(choice => choice.aspect === aspect)
  return size ? { state: 'supported', size, resolution }
    : { state: 'unsupported', aspects: choices.map(choice => choice.aspect) }
}
