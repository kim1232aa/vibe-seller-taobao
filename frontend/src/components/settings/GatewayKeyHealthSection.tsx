import { useState } from 'react'
import { useTranslation } from 'react-i18next'

export interface GatewayKeyHealthRow {
  identity: string
  masked?: string
  health_score: number
  has_custom_health?: boolean
  inflight: number
  cooldown_blocked: boolean
  cooldown_until: string | null
  upload_throttled?: boolean
  status?: string
}

export interface GatewayHealthGroup {
  id: string
  name: string
  key_count: number
  cooled_count: number
  inflight_total: number
  keys: GatewayKeyHealthRow[]
}

function formatCooldownUntil(iso: string | null): string {
  if (!iso) return ''
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso
  return dt.toLocaleString()
}

export function GatewayKeyHealthSection({
  gatewayId,
  health,
  isAdmin,
  clearingIdentity,
  onClearCooldown,
}: {
  gatewayId: string
  health?: GatewayHealthGroup
  isAdmin: boolean
  clearingIdentity: string | null
  onClearCooldown: (identity: string) => void
}) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)

  if (!health || health.keys.length === 0) return null

  return (
    <div
      data-testid={`unified-health-section-${gatewayId}`}
      className="pt-1.5 border-t border-gray-100 space-y-1.5"
    >
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid={`unified-health-toggle-${gatewayId}`}
          aria-expanded={expanded}
          onClick={() => setExpanded(v => !v)}
          className="text-[11px] font-medium text-gray-600 hover:text-indigo-700 inline-flex items-center gap-1"
        >
          <span>{expanded ? '▾' : '▸'}</span>
          <span>
            {t('settings.unifiedKeyHealthToggle', 'Key 健康分与冷却状态')} ({health.key_count})
          </span>
        </button>
        {health.cooled_count > 0 && (
          <span
            data-testid={`unified-health-cooled-badge-${gatewayId}`}
            className="px-1.5 py-0.5 text-[10px] rounded-full bg-amber-100 text-amber-800 border border-amber-200"
          >
            {t('settings.unifiedKeyCooledCount', '{{count}} 把冷却中', {
              count: health.cooled_count,
            })}
          </span>
        )}
        {health.inflight_total > 0 && (
          <span className="px-1.5 py-0.5 text-[10px] rounded-full bg-blue-50 text-blue-700 border border-blue-200">
            {t('settings.unifiedKeyInflightTotal', '在途 {{count}}', {
              count: health.inflight_total,
            })}
          </span>
        )}
      </div>

      {expanded && (
        <ul
          data-testid={`unified-health-list-${gatewayId}`}
          className="divide-y divide-gray-100 rounded-md border border-gray-200 bg-white"
        >
          {health.keys.map(k => (
            <li
              key={k.identity}
              data-testid={`unified-health-row-${gatewayId}-${k.identity}`}
              className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 text-[11px]"
            >
              <div className="flex flex-wrap items-center gap-2 min-w-0">
                <span
                  data-testid={`unified-health-fp-${gatewayId}-${k.identity}`}
                  className="font-mono text-gray-800 break-all"
                >
                  {k.identity}
                </span>
                {k.masked && (
                  <span className="font-mono text-gray-400">{k.masked}</span>
                )}
                <span
                  className={`px-1.5 py-0.5 rounded border ${
                    k.upload_throttled || k.health_score < 0
                      ? 'bg-red-50 border-red-200 text-red-700'
                      : 'bg-gray-50 border-gray-200 text-gray-700'
                  }`}
                >
                  {t('settings.unifiedKeyHealthScore', '健康分')}: {k.health_score}
                </span>
                <span className="px-1.5 py-0.5 rounded border border-gray-200 bg-gray-50 text-gray-600">
                  {t('settings.unifiedKeyInflight', '在途并发')}: {k.inflight}
                </span>
                {k.cooldown_blocked ? (
                  <span
                    data-testid={`unified-health-cooldown-${gatewayId}-${k.identity}`}
                    className="px-1.5 py-0.5 rounded border border-amber-200 bg-amber-50 text-amber-800"
                  >
                    {t('settings.unifiedKeyCooldownUntil', '24h 冷却至')}{' '}
                    {formatCooldownUntil(k.cooldown_until)}
                  </span>
                ) : (
                  <span className="px-1.5 py-0.5 rounded border border-emerald-200 bg-emerald-50 text-emerald-700">
                    {t('settings.unifiedKeyHealthy', '正常')}
                  </span>
                )}
              </div>

              {isAdmin && k.cooldown_blocked && (
                <button
                  type="button"
                  data-testid={`unified-health-clear-${gatewayId}-${k.identity}`}
                  disabled={clearingIdentity === k.identity}
                  onClick={() => onClearCooldown(k.identity)}
                  className="px-2 py-0.5 text-[11px] font-medium rounded border border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100 disabled:opacity-50 shrink-0"
                >
                  {clearingIdentity === k.identity
                    ? t('common.loading', '处理中…')
                    : t('settings.unifiedKeyClearCooldown', '解除冷却')}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
