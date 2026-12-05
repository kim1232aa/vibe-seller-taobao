import { useTranslation } from 'react-i18next'
import { HintTooltip } from '../mainImageWorkbench/HintTooltip'
import type {
  MaterialCenterCandidate,
  MaterialCenterItem,
  MaterialTypeKey,
} from '../../materialCenterTypes'
import { MaterialCenterRow } from './MaterialCenterRow'

export interface MaterialCenterTableProps {
  storeId: string
  items: MaterialCenterItem[]
  loading: boolean
  selectedIds: Set<string>
  busyMap: Record<string, boolean>
  busyLabelMap?: Record<string, string>
  onToggleSelectAll: () => void
  onToggleSelect: (id: string) => void
  onGenerate: (
    item: MaterialCenterItem,
    mt: MaterialTypeKey,
    opts?: { referenceSlots?: number[]; targetAspect?: '1:1' | '3:4'; customPrompt?: string },
  ) => void
  onOneClickFill: (item: MaterialCenterItem) => void
  onCutoutFromWhite: (item: MaterialCenterItem, whiteCandId: string) => void
  onPurifyWhite: (item: MaterialCenterItem, candId: string) => void
  onUploadFile: (item: MaterialCenterItem, mt: MaterialTypeKey, file: File, aspect: '1:1' | '3:4') => void
  onOpenReview: (item: MaterialCenterItem, cand: MaterialCenterCandidate) => void
  onOpenCopy: (item: MaterialCenterItem) => void
  onApprove: (item: MaterialCenterItem, cand: MaterialCenterCandidate) => void
  onWithdraw: (item: MaterialCenterItem, cand: MaterialCenterCandidate) => void
  onWriteback: (item: MaterialCenterItem) => void
}

export function MaterialCenterTable(p: MaterialCenterTableProps) {
  const { t } = useTranslation()
  const allSelected = p.items.length > 0 && p.items.every(i => p.selectedIds.has(i.id))

  return (
    <div className="flex-1 min-h-[280px] p-3 flex flex-col">
      <div className="flex-1 min-h-0 bg-white rounded-lg border border-gray-200 shadow-sm flex flex-col overflow-hidden">
        <div
          tabIndex={0}
          role="region"
          aria-label="商品素材中心管理列表"
          className="flex-1 min-h-0 overflow-auto focus:outline-none"
        >
          <table className="w-full min-w-[820px] table-fixed border-separate border-spacing-0 text-left text-xs">
            <colgroup>
              <col className="w-[32px]" />
              <col className="w-[23%]" />
              <col className="w-[13%]" />
              <col className="w-[13%]" />
              <col className="w-[13%]" />
              <col className="w-[19%]" />
              <col className="w-[19%]" />
            </colgroup>
            <thead className="sticky top-0 z-10 bg-gray-50 text-gray-600 font-medium">
              <tr>
                <th className="py-2.5 px-2 border-b border-gray-200">
                  <input
                    type="checkbox"
                    checked={allSelected}
                    onChange={p.onToggleSelectAll}
                    aria-label="全选当前页"
                    className="rounded border-gray-300 text-indigo-600"
                  />
                </th>
                <th className="py-2.5 px-2.5 border-b border-gray-200">商品与参考主图</th>
                <th className="py-2.5 px-2 border-b border-gray-200 text-center">
                  <HintTooltip
                    text={t('materialCenter.spec.white', '纯白背景（RGB 255）、无牛皮癣、无人体或肢体；1:1 推荐 1440×1440，最低 750×750；JPG/JPEG/PNG，≤3MB。')}
                    showTriggerIcon
                    triggerLabel="白底图规范"
                  >
                    <span>白底图</span>
                  </HintTooltip>
                </th>
                <th className="py-2.5 px-2 border-b border-gray-200 text-center">
                  <HintTooltip
                    text={t('materialCenter.spec.transparent', '真透明通道 PNG（RGBA）、边缘无白边、无牛皮癣与人体；1:1 推荐 1440×1440，最低 750×750；≤3MB。')}
                    showTriggerIcon
                    triggerLabel="透明图规范"
                  >
                    <span>透明图</span>
                  </HintTooltip>
                </th>
                <th className="py-2.5 px-2 border-b border-gray-200 text-center">
                  <HintTooltip
                    text={t('materialCenter.spec.scene', '自然场景背景、无牛皮癣、不拼图合图不留白边；1:1 推荐 1440×1440，最低 750×750；3:4 推荐 1440×1920，最低 750×1000；JPG/PNG，≤3MB。')}
                    showTriggerIcon
                    triggerLabel="场景图规范"
                  >
                    <span>场景图</span>
                  </HintTooltip>
                </th>
                <th className="py-2.5 px-2.5 border-b border-gray-200">卖点文案（12/10/8/10字）</th>
                <th className="py-2.5 px-2.5 border-b border-gray-200">操作</th>
              </tr>
            </thead>
            <tbody>
              {p.loading && p.items.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-12 text-center text-gray-400">加载中…</td>
                </tr>
              ) : p.items.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-12 text-center text-gray-400">
                    暂无素材记录。请在上方「从千牛定向同步」输入商品 ID（如单个 ID）或同步当前页。
                  </td>
                </tr>
              ) : (
                p.items.map(item => (
                  <MaterialCenterRow
                    key={item.id}
                    storeId={p.storeId}
                    item={item}
                    checked={p.selectedIds.has(item.id)}
                    busy={!!p.busyMap[item.item_id]}
                    busyLabel={p.busyLabelMap?.[item.item_id]}
                    onToggleSelect={p.onToggleSelect}
                    onGenerate={p.onGenerate}
                    onOneClickFill={p.onOneClickFill}
                    onCutoutFromWhite={p.onCutoutFromWhite}
                    onPurifyWhite={p.onPurifyWhite}
                    onUploadFile={p.onUploadFile}
                    onOpenReview={p.onOpenReview}
                    onOpenCopy={p.onOpenCopy}
                    onApprove={p.onApprove}
                    onWithdraw={p.onWithdraw}
                    onWriteback={p.onWriteback}
                  />
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
