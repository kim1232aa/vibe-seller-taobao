import { useTranslation } from 'react-i18next'
import type { Main34Item, PerSlotReadbackResult } from '../../types'
import { resolveItemSlots } from './statusConfig'
import { localizeReviewReason } from './workbenchGuidance'

function formatSnapshot(snap?: Record<string, unknown> | string | null): string {
  if (!snap) return ''
  if (typeof snap === 'object') {
    const s = snap as Record<string, unknown>
    if (Array.isArray(s.images_3_4) && s.images_3_4.length > 0) {
      return s.images_3_4
        .map((img: unknown) => {
          if (typeof img === 'string') return img
          if (img && typeof img === 'object') {
            const entry = img as Record<string, unknown>
            return String(entry.url || entry.src || entry.picture_path || JSON.stringify(img))
          }
          return String(img)
        })
        .join(', ')
    }
    return JSON.stringify(snap, null, 2)
  }
  return String(snap)
}

export function ReasonModal({
  reasonItem,
  onClose,
}: {
  reasonItem: Main34Item
  onClose: () => void
}) {
  const { t } = useTranslation()
  const slotReasons = resolveItemSlots(reasonItem)
    .filter(s => s.isRejected && (s.aiReasons.length > 0 || s.humanNote))
    .map(s => ({
      slotIndex: s.slotIndex,
      reason: s.humanNote || s.aiReasons.join('；'),
    }))

  const itemReason =
    reasonItem.last_error ||
    reasonItem.reject_reason ||
    (typeof (reasonItem.latest_candidate?.ai_review as Record<string, unknown> | null)?.reject_reason === 'string'
      ? ((reasonItem.latest_candidate?.ai_review as Record<string, unknown>).reject_reason as string)
      : null)

  return (
    <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl shadow-xl max-w-md w-full p-4 space-y-3">
        <h3 className="font-semibold text-gray-900 text-sm">{t('mainImageWorkbench.actions.viewReason', '查看原因')}</h3>
        <div className="p-3 bg-rose-50 text-rose-800 rounded-lg border border-rose-200 text-xs break-words space-y-1.5">
          <div>{itemReason ? localizeReviewReason(itemReason, t) : t('common.none', '无')}</div>
          {slotReasons.length > 0 && (
            <ul className="list-disc list-inside space-y-0.5 text-[11px] pt-1 border-t border-rose-200/70">
              {slotReasons.map(sr => (
                <li key={sr.slotIndex}>
                  #{sr.slotIndex}: {localizeReviewReason(sr.reason, t)}
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="flex justify-end">
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 text-xs font-medium bg-gray-100 text-gray-700 rounded-lg hover:bg-gray-200"
          >
            {t('common.close', '关闭')}
          </button>
        </div>
      </div>
    </div>
  )
}

function extractPerSlotEvidence(evidenceItem: Main34Item): PerSlotReadbackResult[] {
  const wb = evidenceItem.latest_writeback
  if (Array.isArray(wb?.per_slot) && wb.per_slot.length > 0) {
    return wb.per_slot
  }
  const snap = wb?.after_snapshot as Record<string, unknown> | undefined
  if (snap && Array.isArray(snap.per_slot) && snap.per_slot.length > 0) {
    return snap.per_slot as PerSlotReadbackResult[]
  }
  return []
}

export function EvidenceModal({
  evidenceItem,
  onClose,
  onReadback,
}: {
  evidenceItem: Main34Item
  onClose: () => void
  onReadback: (item: Main34Item) => void
}) {
  const { t } = useTranslation()
  const perSlotRows = extractPerSlotEvidence(evidenceItem)

  return (
    <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl shadow-xl max-w-2xl w-full p-4 space-y-3 max-h-[90vh] overflow-y-auto">
        <h3 className="font-semibold text-red-900 text-sm flex items-center gap-1.5">
          <span>⚠</span>
          <span>{t('mainImageWorkbench.honest.readbackFailedTitle', '千牛回读不一致')}</span>
        </h3>
        <p className="text-xs text-gray-600 leading-relaxed">
          {t('mainImageWorkbench.honest.readbackFailedDesc', '千牛页面读取到的图片与上传候选图不一致或未生效，已保留现场证据，禁止自动重复上传以防损坏商品数据。')}
        </p>
        <div className="p-3 bg-red-50 text-red-800 rounded-lg border border-red-200 text-xs space-y-2.5">
          <div className="font-medium">{t('mainImageWorkbench.honest.readbackEvidence', '回读比对证据')}：</div>
          <div className="text-gray-700 font-mono text-[11px] break-all">
            {evidenceItem.latest_writeback?.error || evidenceItem.last_error || evidenceItem.error || t('common.none', '无')}
          </div>

          {perSlotRows.length > 0 && (
            <div className="space-y-1">
              <div className="font-medium text-red-900">
                {t('mainImageWorkbench.honest.perSlotEvidenceTitle', '逐格回读比对')}
              </div>
              <div className="overflow-x-auto bg-white rounded border border-red-200">
                <table className="w-full text-left text-[11px] border-collapse">
                  <thead className="bg-red-100/60 text-red-900">
                    <tr>
                      <th className="px-2 py-1 border-b border-red-200">{t('mainImageWorkbench.honest.slotCol', '格位')}</th>
                      <th className="px-2 py-1 border-b border-red-200">{t('mainImageWorkbench.honest.resultCol', '核对结果')}</th>
                      <th className="px-2 py-1 border-b border-red-200">{t('mainImageWorkbench.honest.expectedCol', '期望图片')}</th>
                      <th className="px-2 py-1 border-b border-red-200">{t('mainImageWorkbench.honest.observedCol', '千牛实际')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {perSlotRows.map(row => (
                      <tr key={`${row.target_aspect ?? '3:4'}-${row.slot_index}`} className="border-b border-red-100 last:border-b-0">
                        <td className="px-2 py-1 font-mono">{row.target_aspect && `${row.target_aspect} `}#{row.slot_index}</td>
                        <td className="px-2 py-1">
                          <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                            row.matched ? 'bg-green-100 text-green-800' : 'bg-red-100 text-red-800'
                          }`}>
                            {row.matched
                              ? t('mainImageWorkbench.honest.matched', '一致')
                              : t('mainImageWorkbench.honest.mismatched', '不一致')}
                          </span>
                          {row.reason && <span className="ml-1 text-red-700">{row.reason}</span>}
                        </td>
                        <td className="px-2 py-1 font-mono break-all text-gray-700">
                          {row.expected_url || row.expected_image_id || '--'}
                        </td>
                        <td className="px-2 py-1 font-mono break-all text-gray-700">
                          {row.observed_url || row.observed_image_id || '--'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {evidenceItem.latest_writeback?.before_snapshot && (
            <div>
              <span className="font-medium">{t('mainImageWorkbench.honest.before', '补图前快照')}：</span>
              <pre className="font-mono text-[11px] bg-white/70 p-1 rounded mt-0.5 overflow-x-auto whitespace-pre-wrap">
                {formatSnapshot(evidenceItem.latest_writeback.before_snapshot)}
              </pre>
            </div>
          )}
          {evidenceItem.latest_writeback?.after_snapshot && (
            <div>
              <span className="font-medium">{t('mainImageWorkbench.honest.after', '回读后快照')}：</span>
              <pre className="font-mono text-[11px] bg-white/70 p-1 rounded mt-0.5 overflow-x-auto whitespace-pre-wrap">
                {formatSnapshot(evidenceItem.latest_writeback.after_snapshot)}
              </pre>
            </div>
          )}
        </div>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 text-xs font-medium bg-gray-100 text-gray-700 rounded-lg hover:bg-gray-200"
          >
            {t('common.close', '关闭')}
          </button>
          <button
            type="button"
            onClick={() => {
              onClose()
              onReadback(evidenceItem)
            }}
            className="px-3 py-1.5 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700"
          >
            {t('mainImageWorkbench.actions.rereadback', '重新回读')}
          </button>
        </div>
      </div>
    </div>
  )
}
