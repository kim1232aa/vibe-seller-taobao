import { useTranslation } from 'react-i18next'
import {
  BATCH_CONCURRENCY_OPTIONS,
  BATCH_LIMIT_OPTIONS,
} from './batchTypes'

export interface BuyerShowBatchControlsProps {
  concurrency: number
  onConcurrencyChange: (value: number) => void
  batchLimit: number
  onBatchLimitChange: (value: number) => void
  customBatchLimit: string
  onCustomBatchLimitChange: (value: string) => void
  circuitThreshold: number
  onCircuitThresholdChange: (value: number) => void
  busy: boolean
}

export function BuyerShowBatchControls({
  concurrency,
  onConcurrencyChange,
  batchLimit,
  onBatchLimitChange,
  customBatchLimit,
  onCustomBatchLimitChange,
  circuitThreshold,
  onCircuitThresholdChange,
  busy,
}: BuyerShowBatchControlsProps) {
  const { t } = useTranslation()

  const concurrencyLabel = (val: number): string => {
    if (val === 1) return t('buyerShow.batch.concurrency1', '1 并发（顺序执行）')
    if (val === 2) return t('buyerShow.batch.concurrency2', '2 并发')
    if (val === 3) return t('buyerShow.batch.concurrency3', '3 并发（推荐）')
    if (val === 5) return t('buyerShow.batch.concurrency5', '5 并发（高速）')
    if (val === 8) return t('buyerShow.batch.concurrency8', '8 并发（极速）')
    return `${val}`
  }

  const limitLabel = (val: number): string => {
    if (val === 0) return t('buyerShow.batch.limitUnlimited', '不限数量（全部）')
    if (val === 1) return t('buyerShow.batch.limit1', '仅生成 1 组（测试）')
    if (val === 3) return t('buyerShow.batch.limit3', '生成 3 组')
    if (val === 5) return t('buyerShow.batch.limit5', '生成 5 组')
    if (val === 10) return t('buyerShow.batch.limit10', '生成 10 组')
    if (val === 20) return t('buyerShow.batch.limit20', '生成 20 组')
    if (val === 50) return t('buyerShow.batch.limit50', '生成 50 组')
    return t('buyerShow.batch.limitCustom', '自定义数量…')
  }

  return (
    <div
      data-testid="buyershow-batch-controls"
      className="flex flex-wrap items-center gap-3 bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 text-xs"
    >
      <label className="inline-flex items-center gap-1.5">
        <span className="text-gray-600">{t('buyerShow.batch.concurrencyLabel', '并发数：')}</span>
        <select
          aria-label={t('buyerShow.batch.concurrencyAria', '并发数')}
          value={concurrency}
          disabled={busy}
          onChange={e => onConcurrencyChange(Number(e.target.value))}
          className="px-2 py-1 bg-white border border-gray-300 rounded text-gray-800 disabled:opacity-50"
        >
          {BATCH_CONCURRENCY_OPTIONS.map(opt => (
            <option key={opt} value={opt}>
              {concurrencyLabel(opt)}
            </option>
          ))}
        </select>
      </label>

      <label className="inline-flex items-center gap-1.5">
        <span className="text-gray-600">{t('buyerShow.batch.limitLabel', '批量上限：')}</span>
        <select
          aria-label={t('buyerShow.batch.limitAria', '批量上限')}
          value={batchLimit}
          disabled={busy}
          onChange={e => onBatchLimitChange(Number(e.target.value))}
          className="px-2 py-1 bg-white border border-gray-300 rounded text-gray-800 disabled:opacity-50"
        >
          {BATCH_LIMIT_OPTIONS.map(opt => (
            <option key={opt} value={opt}>
              {limitLabel(opt)}
            </option>
          ))}
        </select>
      </label>

      {batchLimit === -1 && (
        <label className="inline-flex items-center gap-1.5">
          <span className="text-gray-600">
            {t('buyerShow.batch.customLimitLabel', '自定义组数：')}
          </span>
          <input
            type="number"
            min={1}
            max={999}
            disabled={busy}
            value={customBatchLimit}
            onChange={e => onCustomBatchLimitChange(e.target.value)}
            placeholder="15"
            aria-label={t('buyerShow.batch.customLimitAria', '自定义批量上限')}
            className="w-20 px-2 py-1 bg-white border border-gray-300 rounded text-gray-800 disabled:opacity-50"
          />
        </label>
      )}

      <label
        className="inline-flex items-center gap-1.5"
        title={t('buyerShow.batch.circuitThresholdHint', '连续失败达到该次数后自动熔断剩余任务；填 0 关闭熔断')}
      >
        <span className="text-gray-600">
          {t('buyerShow.batch.circuitThresholdLabel', '连续失败熔断：')}
        </span>
        <input
          type="number"
          min={0}
          max={100}
          disabled={busy}
          value={circuitThreshold}
          onChange={e => {
            const raw = Number.parseInt(e.target.value, 10)
            onCircuitThresholdChange(Number.isFinite(raw) && raw >= 0 ? Math.min(100, raw) : 0)
          }}
          aria-label={t('buyerShow.batch.circuitThresholdAria', '熔断阈值')}
          className="w-16 px-2 py-1 bg-white border border-gray-300 rounded text-gray-800 disabled:opacity-50"
        />
        <span className="text-gray-500">
          {circuitThreshold === 0
            ? t('buyerShow.batch.circuitDisabled', '（已关闭）')
            : t('buyerShow.batch.circuitThresholdUnit', '次')}
        </span>
      </label>
    </div>
  )
}
