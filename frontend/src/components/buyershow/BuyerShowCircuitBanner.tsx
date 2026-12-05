import { useTranslation } from 'react-i18next'
import type { BuyerShowCircuitState } from './batchTypes'

export interface BuyerShowCircuitBannerProps {
  circuitState: BuyerShowCircuitState | null
  skippedCount: number
  dismissed: boolean
  onDismiss: () => void
}

export function BuyerShowCircuitBanner({
  circuitState,
  skippedCount,
  dismissed,
  onDismiss,
}: BuyerShowCircuitBannerProps) {
  const { t } = useTranslation()

  if (dismissed || (!circuitState && skippedCount === 0)) {
    return null
  }

  const effectiveSkipped = circuitState?.skippedCount ?? skippedCount
  const detailText = circuitState
    ? t(
        'buyerShow.batch.circuitBannerDetail',
        '连续失败 {{failures}} 次（熔断阈值 {{threshold}} 次），剩余 {{skipped}} 组任务已停止下发并标记为「因熔断未执行」。请先排查 AI 网关或凭据后继续。',
        {
          failures: circuitState.consecutiveFailures,
          threshold: circuitState.threshold,
          skipped: effectiveSkipped,
        },
      )
    : t(
        'buyerShow.batch.circuitBannerRestored',
        '当前有 {{skipped}} 组任务处于「因熔断未执行」状态，请排查 AI 网关或凭据后点击「批量生成」继续处理。',
        { skipped: effectiveSkipped },
      )

  return (
    <div
      role="alert"
      data-testid="buyershow-circuit-banner"
      className="px-4 py-2 text-xs bg-orange-50 border-b border-orange-200 text-orange-900 flex items-center justify-between gap-2 shrink-0"
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="font-semibold">
          {t('buyerShow.batch.circuitBannerTitle', '已触发连续失败自动熔断')}：
        </span>
        <span>{detailText}</span>
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label={t('buyerShow.batch.dismissCircuitBanner', '关闭熔断提示')}
        className="font-bold text-orange-700 hover:text-orange-900 shrink-0"
      >
        ×
      </button>
    </div>
  )
}
