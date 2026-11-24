import { useTranslation } from 'react-i18next'
import type { Main34Item, WritebackPlanSlot } from '../../types'
import { HintTooltip } from './HintTooltip'
import { WorkbenchRow } from './WorkbenchRow'

export interface WorkbenchTableProps {
  storeId: string
  items: Main34Item[]
  loading: boolean
  selectedIds: Set<string>
  writebackPlans: Record<string, WritebackPlanSlot[]>
  actionLoading: Record<string, boolean>
  onToggleSelectAll: () => void
  onToggleSelectItem: (id: string) => void
  onGenerateOrRetry: (item: Main34Item) => void
  onRetrySlot: (item: Main34Item, slotIndex: number) => void
  onOpenTask?: (taskId: string) => void
  onViewReason: (item: Main34Item) => void
  onOpenReview: (item: Main34Item, slotIndex?: number) => void
  onItemUpdated?: (item: Main34Item) => void
  onOpenLightbox: (item: Main34Item, slotIndex: number) => void
  onWriteback: (item: Main34Item) => void
  onReadback: (item: Main34Item) => void
  onViewEvidence: (item: Main34Item) => void
}

export function WorkbenchTable({
  storeId,
  items,
  loading,
  selectedIds,
  writebackPlans,
  actionLoading,
  onToggleSelectAll,
  onToggleSelectItem,
  onGenerateOrRetry,
  onRetrySlot,
  onOpenTask,
  onViewReason,
  onOpenReview,
  onItemUpdated,
  onOpenLightbox,
  onWriteback,
  onReadback,
  onViewEvidence,
}: WorkbenchTableProps) {
  const { t } = useTranslation()

  return (
    <div className="flex-1 min-h-[300px] p-3 flex flex-col">
      <div className="w-full flex-1 min-h-0 bg-white rounded-lg border border-gray-200 shadow-sm flex flex-col overflow-hidden">
        <div
          tabIndex={0}
          role="region"
          aria-label={t('mainImageWorkbench.table.regionLabel', '商品主图补齐列表')}
          className="flex-1 min-h-0 overflow-auto focus:outline-none"
        >
          <table className="w-full min-w-[1360px] table-fixed border-separate border-spacing-0 text-left text-xs">
            <colgroup>
              <col className="w-[36px]" />
              <col className="w-[250px]" />
              <col className="w-[322px]" />
              <col className="w-[324px]" />
              <col className="w-[196px]" />
              <col className="w-[232px]" />
            </colgroup>
            <thead className="sticky top-0 z-10 bg-gray-50 text-gray-600 font-medium">
              <tr>
                <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                  <input
                    type="checkbox"
                    checked={selectedIds.size === items.length && items.length > 0}
                    onChange={onToggleSelectAll}
                    className="rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
                  />
                </th>
                <th className="py-2.5 px-2.5 border-b border-gray-200 whitespace-nowrap">
                  {t('mainImageWorkbench.table.item', '商品名称')}
                </th>
                <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                  <HintTooltip
                    text={t('mainImageWorkbench.table.originalImagesTooltip', '比例为1:1，推荐尺寸1440x1440；至多可上传5张')}
                    showTriggerIcon
                    triggerLabel={t('mainImageWorkbench.table.originalImages', '1:1主图')}
                  >
                    <span>{t('mainImageWorkbench.table.originalImages', '1:1主图')}</span>
                  </HintTooltip>
                </th>
                <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                  <HintTooltip
                    text={t('mainImageWorkbench.table.specTooltip34', '宽高比为3:4，推荐尺寸1440x1920；至多可上传5张')}
                    showTriggerIcon
                    triggerLabel={t('mainImageWorkbench.table.candidateImage', '3:4主图')}
                  >
                    <span>{t('mainImageWorkbench.table.candidateImage', '3:4主图')}</span>
                  </HintTooltip>
                </th>
                <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                  {t('mainImageWorkbench.table.status', '状态')}
                </th>
                <th className="py-2.5 px-2 border-b border-gray-200 whitespace-nowrap">
                  {t('mainImageWorkbench.table.actions', '操作')}
                </th>
              </tr>
            </thead>
            <tbody>
              {loading && items.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-12 text-center text-gray-400">
                    <div className="w-5 h-5 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin mx-auto mb-2" />
                    <span>{t('tasks.loading', '加载中…')}</span>
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-12 text-center text-gray-400">
                    <div className="text-2xl mb-1">🖼</div>
                    <p className="font-medium">{t('mainImageWorkbench.table.noItems', '暂无商品记录')}</p>
                    <p className="text-[11px] text-gray-400 mt-1">
                      {t('mainImageWorkbench.table.noItemsHint', '点击上方「盘点缺图」或「重新盘点」扫描千牛商品装修页面')}
                    </p>
                  </td>
                </tr>
              ) : (
                items.map(item => (
                  <WorkbenchRow
                    key={item.id}
                    item={item}
                    storeId={storeId}
                    writebackPlanSlots={writebackPlans[item.item_id]}
                    isChecked={selectedIds.has(item.id)}
                    onToggleSelect={onToggleSelectItem}
                    actionLoading={actionLoading[item.id] || false}
                    onGenerateOrRetry={onGenerateOrRetry}
                    onRetrySlot={onRetrySlot}
                    onOpenTask={onOpenTask}
                    onViewReason={onViewReason}
                    onOpenReview={onOpenReview}
                    onItemUpdated={onItemUpdated}
                    onOpenLightbox={onOpenLightbox}
                    onWriteback={onWriteback}
                    onReadback={onReadback}
                    onViewEvidence={onViewEvidence}
                  />
                ))
              )}
            </tbody>
          </table>
        </div>
        {items.length > 0 && (
          <div className="px-3 py-2 border-t border-gray-100 bg-gray-50/70 text-[11px] text-gray-500 shrink-0 flex items-center justify-between">
            <span>
              {t('mainImageWorkbench.table.totalItems', {
                count: items.length,
                defaultValue: `共 ${items.length} 件商品`,
              })}
            </span>
          </div>
        )}
      </div>
    </div>
  )
}
