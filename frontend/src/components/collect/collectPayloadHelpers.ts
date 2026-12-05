import type { CollectedDetailPayload, MissingCategoryProp, PublishRecordOut, Store } from '../../types'
import { buildInitialOverrides } from './collectUiHelpers'
import type { PublishFilterSettingsValue } from './PublishFilterSettings'
import type { ReleaseImages } from './PublishListingSettings'
import type { PublishOverridesState } from './PublishExtrasSections'
import type { PayloadConfigBundle } from './useCategoryFallbackReview'

export const INITIAL_PUBLISH_FILTERS: PublishFilterSettingsValue = {
  noSku: false,
  notBaoYou: false,
  title: '',
  priceMin: '',
  priceMax: '',
  allViolations: false,
  seasons: [],
  categories: '',
  brand: '',
  seller: '',
  description: '',
  sku: '',
  skuOption: 'sku',
  black: '',
  stockMin: '',
  skuPriceMin: '',
  skuPriceMax: '',
  skuStockMin: '',
  saleMin: '',
  detailImageMin: '',
  titleEnglishMax: '',
}

function parseNum(v: string | number): number | null {
  const s = String(v ?? '').trim()
  if (!s) return null
  const n = Number(s)
  return Number.isFinite(n) ? n : null
}

function splitLines(value: string): string[] {
  return value.split(/\r?\n/).map(item => item.trim()).filter(Boolean)
}

export function missingCatPropsFrom(
  results: PublishRecordOut[],
): Record<string, MissingCategoryProp[]> {
  const out: Record<string, MissingCategoryProp[]> = {}
  for (const row of results) {
    const log = Array.isArray(row.fix_log) ? row.fix_log : []
    const entry = log.find(
      item =>
        item &&
        typeof item === 'object' &&
        typeof (item as Record<string, unknown>).missing_props === 'string',
    )
    if (!entry) continue
    try {
      const parsed = JSON.parse(
        String((entry as Record<string, unknown>).missing_props),
      )
      if (Array.isArray(parsed) && parsed.length) {
        out[row.store_id] = parsed as MissingCategoryProp[]
      }
    } catch {
      // A malformed log line must never block the publish screen.
    }
  }
  return out
}

export function resolveStoreListingTarget(params: {
  store: Store
  targetPlatform: 'taobao' | 'tmall'
  endpointMode: string
  sourcePlatform: string
}) {
  const { store, targetPlatform, endpointMode, sourcePlatform } = params
  const platforms = Object.keys(store.platform_countries || {})
  const supported = (platforms.length ? platforms : store.platforms || [])
    .map(platform => platform.trim().toLowerCase())
    .filter(platform => platform === 'taobao' || platform === 'tmall')
  const platform = supported.includes(targetPlatform)
    ? targetPlatform
    : supported.find(p => p === sourcePlatform) || supported[0] || targetPlatform
  return {
    target_platform: platform,
    endpoint_mode:
      platform === targetPlatform ? endpointMode : platform === 'tmall' ? 'tmall' : 'v2',
  }
}

export function buildBasePayloadConfig(params: {
  detail: CollectedDetailPayload
  publishFilters: PublishFilterSettingsValue
  taobaoNoBrand: boolean
  titlePrefix: string
  titleSuffix: string
  isLocalChannel: boolean
  releaseImages: ReleaseImages
  overrides: PublishOverridesState
}): PayloadConfigBundle {
  const {
    detail,
    publishFilters,
    taobaoNoBrand,
    titlePrefix,
    titleSuffix,
    isLocalChannel,
    releaseImages,
    overrides,
  } = params

  const filterConfig: Record<string, unknown> = {
    noSku: publishFilters.noSku,
    notBaoYou: publishFilters.notBaoYou,
    type: publishFilters.allViolations ? ['all'] : [],
    jiJie: publishFilters.seasons,
    cat: splitLines(publishFilters.categories),
    brand: publishFilters.brand,
    seller: publishFilters.seller,
    title: publishFilters.title,
    desc: publishFilters.description,
    sku: publishFilters.sku,
    skuOption: publishFilters.skuOption,
    price: {
      min: parseNum(publishFilters.priceMin) ?? 0,
      max: parseNum(publishFilters.priceMax) ?? 9999999,
    },
    kuCun: { min: parseNum(publishFilters.stockMin) ?? 0 },
    skuPrice: {
      min: parseNum(publishFilters.skuPriceMin) ?? 0,
      max: parseNum(publishFilters.skuPriceMax) ?? 9999999,
    },
    skuKuCun: { min: parseNum(publishFilters.skuStockMin) ?? 0 },
    sale: { min: parseNum(publishFilters.saleMin) ?? 0 },
    detailImg: { min: parseNum(publishFilters.detailImageMin) ?? 0 },
    titleEng: { max: parseNum(publishFilters.titleEnglishMax) ?? 999 },
    black: publishFilters.black,
  }

  const fixConfig: Record<string, unknown> = {
    taobaoNoBrand: taobaoNoBrand ? 1 : 0,
    formatTitle: {
      prefix: titlePrefix,
      suffix: titleSuffix,
      replace: [],
      delete: '',
      rand: 0,
      deleteType: [],
    },
  }

  if (isLocalChannel && Object.keys(releaseImages).length) {
    const { CustomMainImages, ...rest } = releaseImages
    fixConfig.release_images = {
      ...rest,
      ...(typeof CustomMainImages === 'string' && {
        CustomMainImages: CustomMainImages.split('\n').map(url => url.trim()).filter(Boolean),
      }),
    }
  }

  const initial = buildInitialOverrides(detail)
  const { editWeight, ...fields } = overrides
  const changes: Record<string, unknown> = {}
  for (const name of Object.keys(fields) as Array<keyof typeof fields>) {
    if (fields[name] !== initial[name]) changes[name] = fields[name]
  }
  const weightChanges: Record<string, number> = {}
  for (const name of Object.keys(editWeight) as Array<keyof typeof editWeight>) {
    const value = parseNum(editWeight[name])
    if (value !== null && value !== parseNum(initial.editWeight[name])) weightChanges[name] = value
  }
  if (Object.keys(weightChanges).length) changes.editWeight = weightChanges

  return { filter_config: filterConfig, fix_config: fixConfig, overrides: changes }
}
