import { useTranslation } from 'react-i18next'
import type { PublishedStoreSummary, PublishRecordOut } from '../../types'
import {
  endpointModeLabel,
  formatShortTime,
  publishStatusBadge,
} from './collectUiHelpers'
import { CollectSection } from './CollectedDetailOverviewTab'
import { PublishShelfStatus } from './PublishListingSettings'

export function PublishSourceLink({ url }: { url: string }) {
  const { t } = useTranslation()
  if (!/^https?:\/\//i.test(url)) return null
  return (
    <div className="break-all text-indigo-700">
      {t('publishListing.source')}:{' '}
      <a href={url} target="_blank" rel="noreferrer" className="hover:underline">
        {url}
      </a>
    </div>
  )
}

export function StoreSummaryPill({ summary }: { summary: PublishedStoreSummary }) {
  const badge = publishStatusBadge(summary.status)
  return (
    <span
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${badge.cls}`}
      title={summary.error || summary.published_at || summary.updated_at || ''}
    >
      <span className="font-medium">{summary.store_name}</span>
      <span>· {badge.label}</span>
      {summary.target_item_id && (
        <span className="font-mono text-[11px]">#{summary.target_item_id}</span>
      )}
    </span>
  )
}

export function ReceiptCheckButtons({
  attempt,
  publishBusy,
  onConfirmReceipt,
}: {
  attempt: PublishRecordOut
  publishBusy: boolean
  onConfirmReceipt: (attempt: PublishRecordOut, created: boolean) => void
}) {
  if (
    attempt.status !== 'awaiting_verification' ||
    attempt.endpoint_mode === 'warehouse_copy'
  ) {
    return null
  }
  return (
    <div className="mt-1 flex flex-wrap gap-2">
      {attempt.target_item_id && (
        <button
          type="button"
          disabled={publishBusy}
          onClick={() => onConfirmReceipt(attempt, true)}
          className="px-2 py-1 border rounded"
        >
          已核对商品 {attempt.target_item_id}，确认已建品
        </button>
      )}
      <button
        type="button"
        disabled={publishBusy}
        onClick={() => onConfirmReceipt(attempt, false)}
        className="px-2 py-1 border border-amber-300 rounded text-amber-800 disabled:opacity-50"
      >
        已在目标店铺核查，确认未建品
      </button>
    </div>
  )
}

export function PublishExecutionResultsSection({
  execResults,
  publishBusy,
  onConfirmReceipt,
}: {
  execResults: PublishRecordOut[]
  publishBusy: boolean
  onConfirmReceipt: (attempt: PublishRecordOut, created: boolean) => void
}) {
  return (
    <CollectSection title="本次发布执行结果">
      <div className="space-y-2 text-xs">
        {execResults.map(r => {
          const badge = publishStatusBadge(r.status, r.endpoint_mode)
          return (
            <div
              key={r.id}
              className="p-2.5 bg-white border border-gray-200 rounded flex items-center justify-between gap-3"
            >
              <div>
                <div className="font-medium text-gray-900">
                  {r.store_name}{' '}
                  <span className={`ml-1 px-1.5 py-0.5 rounded border ${badge.cls}`}>
                    {badge.label}
                  </span>
                  {r.target_item_id && (
                    <span className="ml-2 font-mono text-emerald-700">
                      新商品 ID: {r.target_item_id}
                    </span>
                  )}
                </div>
                <PublishSourceLink url={r.source_url} />
                <PublishShelfStatus listing={r.payload?.listing} />
                {r.error && <div className="text-rose-700 mt-1">{r.error}</div>}
                <ReceiptCheckButtons
                  attempt={r}
                  publishBusy={publishBusy}
                  onConfirmReceipt={onConfirmReceipt}
                />
              </div>
              <span className="text-gray-400 shrink-0">{formatShortTime(r.updated_at)}</span>
            </div>
          )
        })}
      </div>
    </CollectSection>
  )
}

export function PublishHistoryTab({
  historyRecords,
  publishError,
  publishBusy,
  onResumeDescription,
  onConfirmReceipt,
}: {
  historyRecords: PublishRecordOut[]
  publishError: string | null
  publishBusy: boolean
  onResumeDescription: (attempt: PublishRecordOut) => void
  onConfirmReceipt: (attempt: PublishRecordOut, created: boolean) => void
}) {
  return (
    <CollectSection title={`该链接的店铺发布记录 (${historyRecords.length})`}>
      {publishError && <p role="alert" className="text-xs text-rose-700">{publishError}</p>}
      {historyRecords.length === 0 ? (
        <div className="text-xs text-gray-400 py-4 text-center">
          暂无发布记录，切换到「发布到店铺」即可发起发布并落库记录。
        </div>
      ) : (
        <div className="space-y-2.5">
          {historyRecords.map(rec => {
            const badge = publishStatusBadge(rec.status, rec.endpoint_mode)
            return (
              <div
                key={rec.id}
                className="p-3 bg-white border border-gray-200 rounded-lg text-xs space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-semibold text-gray-900">{rec.store_name}</span>
                    <span className={`px-1.5 py-0.5 rounded border ${badge.cls}`}>
                      {badge.label}
                    </span>
                    <span className="text-gray-400">
                      {rec.target_platform} · {endpointModeLabel(rec.endpoint_mode)}
                    </span>
                    {rec.target_item_id && (
                      <span className="font-mono text-emerald-700">
                        新商品 ID: {rec.target_item_id}
                      </span>
                    )}
                  </div>
                  <span className="text-gray-400">{formatShortTime(rec.created_at)}</span>
                </div>
                <PublishSourceLink url={rec.source_url} />
                <PublishShelfStatus listing={rec.payload?.listing} />
                {rec.gate_code && (
                  <div className="text-amber-700">风控门禁: {rec.gate_code}</div>
                )}
                {rec.status === 'needs_desc_backfill' && rec.target_item_id && (
                  <button
                    type="button"
                    disabled={publishBusy}
                    onClick={() => onResumeDescription(rec)}
                    className="px-2 py-1 rounded bg-amber-600 text-white disabled:opacity-50"
                  >
                    继续补详情
                  </button>
                )}
                <ReceiptCheckButtons
                  attempt={rec}
                  publishBusy={publishBusy}
                  onConfirmReceipt={onConfirmReceipt}
                />
                {rec.error && (
                  <div
                    className={
                      rec.status === 'warehoused' || rec.status === 'already_warehoused'
                        ? 'text-emerald-700'
                        : rec.status === 'awaiting_verification'
                          ? 'text-amber-700'
                          : 'text-rose-700'
                    }
                  >
                    {rec.status === 'warehoused' || rec.status === 'already_warehoused'
                      ? '说明: '
                      : rec.status === 'awaiting_verification'
                        ? '提示: '
                        : '原因: '}
                    {rec.error}
                  </div>
                )}
                {(rec.filter_result?.reasons?.length ?? 0) > 0 && (
                  <div className="text-gray-600">
                    过滤命中: {rec.filter_result!.reasons!.join('；')}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </CollectSection>
  )
}
