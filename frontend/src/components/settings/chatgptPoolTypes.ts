export interface PoolAccount {
  token_id: string
  type?: string
  status?: string
  email?: string | null
  quota?: number
  initial_quota?: number
  image_quota_unknown?: boolean
  success?: number
  fail?: number
  health_score?: number
  status_confidence?: 'verified' | 'unverified' | 'stale' | 'cooldown' | 'disabled'
  health_status?: 'alive' | 'deactivated'
  restore_at?: string | number | null
  last_used_at?: string | null
  proxy_enabled?: boolean
}

export const ACCOUNT_STATUSES = ['正常', '限流', '异常', '禁用', '待刷新'] as const

const UNLIMITED_TYPES = new Set(['pro', 'prolite'])

export function isUnlimited(account: PoolAccount): boolean {
  return UNLIMITED_TYPES.has(String(account.type || '').toLowerCase())
}

export function quotaLabel(account: PoolAccount): string {
  if (isUnlimited(account)) return '∞'
  if (account.image_quota_unknown) return '?'
  return String(Math.max(0, account.quota ?? 0))
}

/** Sum of remaining quota over usable accounts, as chatgpt2api shows it. */
export function quotaSummary(accounts: PoolAccount[]): string {
  const usable = accounts.filter(a => a.status === '正常')
  if (usable.some(isUnlimited)) return '∞'
  if (usable.some(a => a.image_quota_unknown)) return '?'
  const total = usable.reduce((sum, a) => sum + Math.max(0, a.quota ?? 0), 0)
  return total >= 1000 ? `${(total / 1000).toFixed(1)}k` : String(total)
}

/** Remaining share 0–100; null when the cap is unknown or unlimited. */
export function quotaPercent(account: PoolAccount): number | null {
  if (isUnlimited(account) || account.image_quota_unknown) return null
  const cap = Math.max(account.initial_quota ?? 0, account.quota ?? 0)
  if (cap <= 0) return 0
  return Math.round((Math.max(0, account.quota ?? 0) / cap) * 100)
}

export function formatRestoreAt(
  value: string | number | null | undefined,
  now: number = Date.now(),
): { absolute: string; remainingMs: number } | null {
  if (!value) return null
  const epoch = Number(value)
  const date = Number.isFinite(epoch) ? new Date(epoch * 1000) : new Date(value)
  if (Number.isNaN(date.getTime())) return { absolute: String(value), remainingMs: 0 }
  const pad = (n: number) => String(n).padStart(2, '0')
  const absolute = `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
  return { absolute, remainingMs: Math.max(0, date.getTime() - now) }
}

export function downloadText(filename: string, content: string, type: string) {
  const blob = new Blob([content], { type })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}
