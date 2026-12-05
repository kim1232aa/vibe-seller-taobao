import {
  CategoryFallbackSettings,
  type CategoryFallbackDecision,
  type CategoryFallbackDraft,
  type CategoryFallbackValue,
} from '../marketing/CategoryFallbackSettings'
import type { Store } from '../../types'

export interface PublishCategoryReviewSectionProps {
  recordId: string
  itemLabel: string
  selectedStores: Store[]
  activeReviewStore: Store | null
  enabledSelectedStores: Store[]
  requiresSingleStoreReview: boolean
  activeNeedsPreview: boolean
  activeAdoptionPendingPreview: boolean
  activeValue: CategoryFallbackValue | null
  activeDraft: CategoryFallbackDraft | null
  activeDecision: CategoryFallbackDecision | null
  onSelectFocusStore: (storeId: string) => void
  onChangeValue: (next: CategoryFallbackValue | null) => void
  onChangeDraft: (next: CategoryFallbackDraft) => void
}

export function PublishCategoryReviewSection({
  recordId,
  itemLabel,
  selectedStores,
  activeReviewStore,
  enabledSelectedStores,
  requiresSingleStoreReview,
  activeNeedsPreview,
  activeAdoptionPendingPreview,
  activeValue,
  activeDraft,
  activeDecision,
  onSelectFocusStore,
  onChangeValue,
  onChangeDraft,
}: PublishCategoryReviewSectionProps) {
  const scopeKey = activeReviewStore ? `${recordId}::${activeReviewStore.id}` : recordId

  return (
    <div className="space-y-2.5 pt-3 mt-3 border-t border-gray-200 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold text-gray-800">
          目标店铺类目核对（按商品 + 目标店铺隔离，默认关闭）
        </div>
        {activeReviewStore && (
          <span className="px-2 py-0.5 rounded bg-indigo-50 text-indigo-800 border border-indigo-200">
            当前核对：{itemLabel} → {activeReviewStore.name}
          </span>
        )}
      </div>

      {selectedStores.length > 1 && (
        <div className="flex flex-wrap items-center gap-2 p-2 rounded bg-gray-50 border border-gray-200">
          <label className="flex items-center gap-2 text-gray-700">
            <span>当前查看店铺核对配置：</span>
            <select
              aria-label="当前核对店铺"
              value={activeReviewStore?.id || ''}
              onChange={e => onSelectFocusStore(e.target.value)}
              className="px-2 py-1 border border-gray-300 rounded bg-white text-xs"
            >
              {selectedStores.map(store => {
                const isEnabled = enabledSelectedStores.some(s => s.id === store.id)
                return (
                  <option key={store.id} value={store.id}>
                    {store.name}{isEnabled ? '（已启用核对）' : '（未启用）'}
                  </option>
                )
              })}
            </select>
          </label>
        </div>
      )}

      {requiresSingleStoreReview && (
        <div
          role="status"
          className="p-2.5 rounded-lg border border-rose-300 bg-rose-50 text-rose-800"
        >
          已启用「{enabledSelectedStores.map(s => s.name).join('、')}」的目标店铺类目核对。为防止不同店铺的授权类目与属性配置相互混淆，当前选中 {selectedStores.length} 家店铺时禁止合并提交；请仅保留 1 家目标店铺进行单店审核并按当前配置预览后再提交。
        </div>
      )}

      {!requiresSingleStoreReview && activeNeedsPreview && (
        <div
          role="status"
          className="p-2.5 rounded-lg border border-amber-300 bg-amber-50 text-amber-800"
        >
          {activeAdoptionPendingPreview
            ? '已采纳或修改确认类目，请重新点击「预检 & 预览五段 Payload」核对最新 Payload 后再提交。'
            : '已启用或修改目标店铺类目核对配置，请先点击「预检 & 预览五段 Payload」确认核对结论后再提交。'}
        </div>
      )}

      {!activeReviewStore ? (
        <div className="p-2.5 rounded border border-gray-200 bg-gray-50 text-gray-500">
          请先在上方勾选至少 1 家目标店铺，再配置或预览该店铺的类目核对。
        </div>
      ) : (
        <CategoryFallbackSettings
          key={scopeKey}
          value={activeValue}
          draft={activeDraft}
          decision={activeDecision}
          onChange={onChangeValue}
          onDraftChange={onChangeDraft}
        />
      )}
    </div>
  )
}
