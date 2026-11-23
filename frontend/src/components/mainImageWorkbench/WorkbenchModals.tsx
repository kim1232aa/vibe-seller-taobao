import { useTranslation } from 'react-i18next'
import type { Main34Item } from '../../types'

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

  return (
    <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl shadow-xl max-w-md w-full p-4 space-y-3">
        <h3 className="font-semibold text-gray-900 text-sm">{t('mainImageWorkbench.actions.viewReason', '查看原因')}</h3>
        <div className="p-3 bg-rose-50 text-rose-800 rounded-lg border border-rose-200 text-xs break-words">
          {reasonItem.last_error ||
            reasonItem.reject_reason ||
            (typeof (reasonItem.latest_candidate?.ai_review as Record<string, unknown> | null)?.reject_reason === 'string'
              ? ((reasonItem.latest_candidate?.ai_review as Record<string, unknown>).reject_reason as string)
              : null) ||
            t('common.none', '无')}
        </div>
        <div className="flex justify-end">
          <button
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

  return (
    <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4">
      <div className="bg-white rounded-xl shadow-xl max-w-lg w-full p-4 space-y-3">
        <h3 className="font-semibold text-red-900 text-sm flex items-center gap-1.5">
          <span>⚠</span>
          <span>{t('mainImageWorkbench.honest.readbackFailedTitle', '千牛回读不一致')}</span>
        </h3>
        <p className="text-xs text-gray-600 leading-relaxed">
          {t('mainImageWorkbench.honest.readbackFailedDesc', '千牛页面读取到的图片与上传候选图不一致或未生效，已保留现场证据，禁止自动重复上传以防损坏商品数据。')}
        </p>
        <div className="p-3 bg-red-50 text-red-800 rounded-lg border border-red-200 text-xs space-y-2">
          <div className="font-medium">{t('mainImageWorkbench.honest.readbackEvidence', '回读比对证据')}：</div>
          <div className="text-gray-700 font-mono text-[11px] break-all">
            {evidenceItem.latest_writeback?.error || evidenceItem.last_error || evidenceItem.error || t('common.none', '无')}
          </div>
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
            onClick={onClose}
            className="px-3 py-1.5 text-xs font-medium bg-gray-100 text-gray-700 rounded-lg hover:bg-gray-200"
          >
            {t('common.close', '关闭')}
          </button>
          <button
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
