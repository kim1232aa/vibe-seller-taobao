import { useTranslation } from 'react-i18next'
import { main34Api } from '../../api'
import type { Main34Item, WritebackPlanSlot } from '../../types'
import {
  DEFAULT_MANUAL_UPLOAD_URL,
  manualGateKind,
  resolveItemManualSlots,
} from './statusConfig'

export function WritebackPlanFilesList({
  item,
  planSlots,
}: {
  item: Main34Item
  planSlots?: WritebackPlanSlot[]
}) {
  const { t } = useTranslation()
  const slots = resolveItemManualSlots(item, planSlots)
  if (slots.length === 0) return null

  return (
    <ul
      data-testid={`writeback-plan-files-${item.id}`}
      className="mt-1 space-y-0.5 text-[10px] text-gray-600 w-full"
    >
      {slots.map(s => (
        <li key={`${s.target_aspect ?? '3:4'}-${s.slot_index}`} className="flex items-center gap-1.5 flex-wrap">
          {s.target_aspect && <span className="font-mono text-gray-500">{s.target_aspect}</span>}
          <span className="font-mono text-gray-800">{s.filename}</span>
          <span className="text-gray-400">
            {t('mainImageWorkbench.honest.slotSourceShort', {
              slot: s.slot_index,
              source: s.source_index,
              defaultValue: `第 #${s.slot_index} 格 · 对应第 ${s.source_index} 张原图`,
            })}
          </span>
          {s.download_url && (
            <a
              href={s.download_url}
              download={s.filename}
              target="_blank"
              rel="noreferrer"
              className="text-blue-600 hover:underline"
            >
              {t('mainImageWorkbench.actions.downloadSlotFile', {
                slot: s.slot_index,
                defaultValue: `下载 #${s.slot_index}`,
              })}
            </a>
          )}
        </li>
      ))}
    </ul>
  )
}

export function ManualFallbackBanner({
  storeId,
  items,
  writebackPlans,
  onOpenStore,
  opening,
}: {
  storeId: string
  items: Main34Item[]
  writebackPlans: Record<string, WritebackPlanSlot[]>
  onOpenStore: (code?: string | null) => void
  opening: boolean
}) {
  const { t } = useTranslation()
  const humanRequiredItems = items.filter(
    i => i.store_id === storeId && i.latest_writeback?.gate_resolution === 'human_required' && i.status !== 'done',
  )
  if (humanRequiredItems.length === 0) return null

  return (
    <div
      data-testid="manual-fallback-banner"
      className="mx-3 mt-3 p-3 rounded-lg border border-amber-300 bg-amber-50 text-amber-950 text-xs space-y-2 shrink-0"
    >
      <div className="font-semibold flex items-center gap-1.5">
        <span>⚠</span>
        <span>{t('mainImageWorkbench.honest.humanRequiredTitle', '需要人工补图')}</span>
      </div>
      <p className="text-[11px] text-amber-900">
        {t('mainImageWorkbench.honest.humanRequiredDesc', '请按商品提示处理，再从原商品行继续。')}
      </p>

      <div className="space-y-2">
        {humanRequiredItems.map(item => {
          const wb = item.latest_writeback
          const kind = manualGateKind(wb?.gate_code)
          const slots = resolveItemManualSlots(item, writebackPlans[item.item_id])
          const slotCount = wb?.manual_fallback?.slot_count ?? slots.length
          const archiveUrl =
            wb?.manual_fallback?.archive_url ||
            wb?.archive_url ||
            main34Api.getArchiveUrl(storeId, item.item_id)
          const storePageUrl =
            wb?.manual_fallback?.manual_upload_url ||
            wb?.manual_upload_url ||
            DEFAULT_MANUAL_UPLOAD_URL

          return (
            <div
              key={item.id}
              className="p-2 bg-white/80 rounded border border-amber-200 space-y-1.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-medium text-gray-900">
                  {item.title}（ID: {item.item_id}） · {t(`mainImageWorkbench.honest.gate.${kind}`)}
                  {slotCount > 0 && <span className="ml-2 text-amber-800">{t('mainImageWorkbench.honest.manualSlotsCount', { count: slotCount })}</span>}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {(kind === 'verification' || kind === 'login') && <button
                    type="button" disabled={opening} onClick={() => onOpenStore(wb?.gate_code)}
                    className="rounded bg-amber-100 px-2 py-1 font-medium text-amber-950 hover:bg-amber-200 disabled:opacity-50"
                  >{t(`mainImageWorkbench.honest.${kind === 'login' ? 'openLogin' : 'openVerification'}`)}</button>}
                  {wb?.after_snapshot?.human_direct !== true && (
                    <a
                      href={archiveUrl}
                      download={`main34_${item.item_id}.zip`}
                      className="px-2 py-0.5 text-[11px] font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700"
                    >
                      {t('mainImageWorkbench.actions.downloadAllZip', '下载全部（zip）')}
                    </a>
                  )}
                  <a
                    href={storePageUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="px-2 py-0.5 text-[11px] font-medium bg-gray-100 text-gray-700 rounded border border-gray-200 hover:bg-gray-200"
                  >
                    {t('mainImageWorkbench.actions.openQianniuUploadPage', '打开千牛上传页')}
                  </a>
                </div>
              </div>

              {slots.length > 0 && (
                <ul className="space-y-0.5 text-[11px] text-gray-700">
                  {slots.map(s => (
                    <li key={`${s.target_aspect ?? '3:4'}-${s.slot_index}`} className="flex items-center gap-2 flex-wrap">
                      {s.target_aspect && <span className="font-mono">{s.target_aspect}</span>}
                      <span>
                        {t('mainImageWorkbench.honest.slotMappingLine', {
                          slot: s.slot_index,
                          filename: s.filename,
                          source: s.source_index,
                          defaultValue: `第 #${s.slot_index} 格：${s.filename}（对应第 ${s.source_index} 张原图）`,
                        })}
                      </span>
                      {s.download_url && (
                        <a
                          href={s.download_url}
                          download={s.filename}
                          target="_blank"
                          rel="noreferrer"
                          className="text-blue-600 hover:underline"
                        >
                          {t('mainImageWorkbench.actions.downloadSlotFile', {
                            slot: s.slot_index,
                            defaultValue: `下载 #${s.slot_index}`,
                          })}
                        </a>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
