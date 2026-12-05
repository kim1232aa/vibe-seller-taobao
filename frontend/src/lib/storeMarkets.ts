import type { Store } from '../types'

export const marketGroups = { domestic: ['taobao', 'tmall', 'pdd'], overseas: ['amazon', 'noon'] } as const
const defaultCountry: Record<string, string> = { taobao: 'CN', tmall: 'CN', pdd: 'CN', amazon: 'US', noon: 'AE' }

export function marketCountries(platforms: string[], saved: Record<string, string[]> = {}) {
  return Object.fromEntries(platforms.map(p => [p, saved[p] ?? (defaultCountry[p] ? [defaultCountry[p]] : [])])) as Record<string, string[]>
}

export function storeMarkets(store: Store | null) {
  return [...new Set([...(store?.platforms ?? []), ...Object.keys(store?.platform_countries ?? {})])]
}

export function operationPreset(store: Store | null, selected: string) {
  const platforms = selected ? [selected] : storeMarkets(store)
  if (!platforms.length) return 'general'
  if (platforms.every(p => p === 'taobao' || p === 'tmall')) return 'qianniu'
  if (platforms.every(p => p === 'pdd')) return 'pdd'
  if (platforms.every(p => p === 'amazon')) return 'amazon'
  if (platforms.every(p => p === 'noon')) return 'noon'
  return 'general'
}

export function orderStoreReferences<T>(items: T[], name: (item: T) => string, markets: string[]) {
  const target = markets.length ? markets : marketGroups.domestic
  const rank = (item: T) => {
    const prefix = name(item).toLowerCase().split('-')[0]
    const family = prefix === 'qianniu' || prefix === 'tmall' ? 'taobao' : prefix
    if (target.some(p => (p === 'tmall' ? 'taobao' : p) === family)) return 0
    return family in defaultCountry ? 2 : 1
  }
  return [...items].sort((a, b) => rank(a) - rank(b))
}

export const promptExamples = {
  qianniu: ['mainImages', 'daily', 'stock'],
  pdd: ['refunds', 'stock', 'listings'],
  amazon: ['listingHealth', 'ads', 'stock'],
  noon: ['listingHealth', 'daily', 'stock'],
  general: ['daily', 'stock', 'listings'],
} as const
