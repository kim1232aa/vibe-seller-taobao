import type { CollectedDetailPayload, PublishedStoreSummary } from '../../types'

export const PLATFORM_LABELS: Record<string, { label: string; cls: string }> = {
  taobao: { label: '淘宝', cls: 'bg-orange-100 text-orange-800' },
  tmall: { label: '天猫', cls: 'bg-red-100 text-red-800' },
  '1688': { label: '1688', cls: 'bg-amber-100 text-amber-800' },
  douyin: { label: '抖音', cls: 'bg-slate-900 text-white' },
  jd: { label: '京东', cls: 'bg-red-100 text-red-800' },
  kuaishou: { label: '快手', cls: 'bg-orange-100 text-orange-800' },
}

export const PUBLISH_STATUS_LABELS: Record<string, { label: string; cls: string }> = {
  published: { label: '已发布', cls: 'bg-emerald-100 text-emerald-800 border-emerald-200' },
  item_created: { label: '已建品(待补详情)', cls: 'bg-sky-100 text-sky-800 border-sky-200' },
  needs_desc_backfill: { label: '待回填详情', cls: 'bg-amber-100 text-amber-800 border-amber-200' },
  warehoused: { label: '已入仓', cls: 'bg-emerald-100 text-emerald-800 border-emerald-200' },
  already_warehoused: { label: '已在仓库', cls: 'bg-emerald-100 text-emerald-800 border-emerald-200' },
  submitting: { label: '发布中', cls: 'bg-indigo-100 text-indigo-800 border-indigo-200' },
  gate_required: { label: '待过验证/风控', cls: 'bg-amber-100 text-amber-800 border-amber-200' },
  awaiting_verification: { label: '待核查仓库', cls: 'bg-amber-100 text-amber-800 border-amber-200' },
  confirmed_not_created: { label: '已核查未建品', cls: 'bg-gray-100 text-gray-700 border-gray-200' },
  filtered: { label: '已过滤拦截', cls: 'bg-gray-100 text-gray-700 border-gray-200' },
  precheck_failed: { label: '预检未通过', cls: 'bg-rose-100 text-rose-800 border-rose-200' },
  failed: { label: '发布失败', cls: 'bg-rose-100 text-rose-800 border-rose-200' },
  prepared: { label: '已预备(待入仓)', cls: 'bg-slate-100 text-slate-700 border-slate-200' },
  draft: { label: '草稿/预检', cls: 'bg-gray-100 text-gray-600 border-gray-200' },
}

export const SUCCEEDED_PUBLISH_STATUSES = new Set([
  'published',
  'warehoused',
  'already_warehoused',
  'item_created',
  'needs_desc_backfill',
])

export function isSucceededPublishStatus(status?: string | null): boolean {
  return SUCCEEDED_PUBLISH_STATUSES.has(String(status || '').trim().toLowerCase())
}

export function partitionPublishedStores(
  publishedStores: PublishedStoreSummary[],
): {
  published: PublishedStoreSummary[]
  records: PublishedStoreSummary[]
} {
  const published: PublishedStoreSummary[] = []
  const records: PublishedStoreSummary[] = []
  for (const ps of publishedStores) {
    if (isSucceededPublishStatus(ps.status)) {
      published.push(ps)
    } else {
      records.push(ps)
    }
  }
  return { published, records }
}

export function endpointModeLabel(mode?: string | null): string {
  const raw = String(mode || '').trim()
  if (!raw) return '--'
  if (raw === 'warehouse_copy') return '本店入仓 (warehouse_copy)'
  return raw
}

export function platformBadge(platform?: string | null) {
  const key = String(platform || 'taobao').toLowerCase()
  return PLATFORM_LABELS[key] || { label: key.toUpperCase(), cls: 'bg-gray-100 text-gray-700' }
}

export function publishStatusBadge(status?: string | null, mode?: string) {
  const key = String(status || 'draft').toLowerCase()
  if (key === 'awaiting_verification' && mode && mode !== 'warehouse_copy') {
    return { ...PUBLISH_STATUS_LABELS.awaiting_verification, label: '待核查发布结果' }
  }
  return PUBLISH_STATUS_LABELS[key] || { label: key, cls: 'bg-gray-100 text-gray-700 border-gray-200' }
}

export function formatShortTime(iso?: string | null): string {
  if (!iso) return '--'
  const d = new Date(iso)
  if (isNaN(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function buildInitialOverrides(detail: CollectedDetailPayload) {
  const rawWeight = detail.editWeight ?? detail.edit_weight
  const weight = rawWeight && typeof rawWeight === 'object'
    ? rawWeight as Record<string, unknown> : {}
  const dimension = (name: string): string | number => {
    const value = weight[name]
    return typeof value === 'number' || typeof value === 'string' ? value : ''
  }
  return {
    title: String(detail.title ?? ''),
    shortTitle: String(detail.shortTitle ?? detail.sub_title ?? ''),
    notes: String(detail.notes ?? detail.keywords ?? ''),
    huoHao: String(detail.huoHao ?? detail.outer_id ?? ''),
    cateId: String(detail.cateId ?? detail.category_id ?? ''),
    shopCateName: String(detail.shopCateName ?? detail.shop_cate_name ?? ''),
    editWeight: {
      long: dimension('long'), width: dimension('width'),
      height: dimension('height'), weight: dimension('weight'),
    },
  }
}

export function storePublishStatusSummary(
  publishedStores: PublishedStoreSummary[],
  storeId: string,
): PublishedStoreSummary | undefined {
  return publishedStores.find(s => s.store_id === storeId)
}
