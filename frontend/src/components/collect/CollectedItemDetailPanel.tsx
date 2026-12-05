import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  PublishImageSettings,
  PublishListingSettings,
  PublishShelfStatus,
} from './PublishListingSettings'
import type {
  CollectedItemDetail,
  PublishedStoreSummary,
  Store,
} from '../../types'
import {
  formatShortTime,
  partitionPublishedStores,
  platformBadge,
} from './collectUiHelpers'
import { WarehousePublishPanelView } from './WarehousePublishPanel'
import { PublishFilterSettings } from './PublishFilterSettings'
import { CollectedDetailOverviewTab, CollectSection } from './CollectedDetailOverviewTab'
import { PublishChannelSettings } from './PublishChannelSettings'
import {
  PublishExecutionResultsSection,
  PublishHistoryTab,
  StoreSummaryPill,
} from './PublishHistoryTab'
import {
  PublishMissingCatPropsSection,
  PublishOverridesFields,
  PublishSavedDefaultsSection,
} from './PublishExtrasSections'
import { PublishCategoryReviewSection } from './PublishCategoryReviewSection'
import { useCollectPublishController } from './useCollectPublishController'

type DetailTab = 'detail' | 'publish' | 'history'

export interface CollectedItemDetailPanelProps {
  record: CollectedItemDetail
  stores: Store[]
  selectedStore?: Store | null
  refreshing?: boolean
  onRefreshCollect: (record: CollectedItemDetail) => void
  onRecordUpdated: (recordId: string, publishedStores?: PublishedStoreSummary[]) => void
  onClose?: () => void
}

export function CollectedItemDetailPanel({
  record,
  stores,
  selectedStore,
  refreshing = false,
  onRefreshCollect,
  onRecordUpdated,
  onClose,
}: CollectedItemDetailPanelProps) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<DetailTab>('detail')

  const ctrl = useCollectPublishController({
    record,
    stores,
    selectedStore,
    refreshing,
    onRecordUpdated,
  })

  const plat = platformBadge(record.platform)
  const det = record.detail || { item_id: record.item_id }
  const publishedStores = useMemo(() => record.published_stores || [], [record.published_stores])
  const historyRecords = (record.publish_records || []).map(
    row => ctrl.confirmedRecords[row.id] ?? row,
  )
  const { published: succeededStores, records: attemptStores } = useMemo(
    () => partitionPublishedStores(publishedStores),
    [publishedStores],
  )
  const previewData = ctrl.categoryReview.activePreviewData
  const ld = ctrl.listingAndDefaults

  return (
    <div className="flex-1 flex flex-col min-h-0 bg-white">
      <div className="px-5 py-3.5 border-b border-gray-200 space-y-2.5 bg-white">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 flex-wrap">
              <span className={`text-[11px] font-medium px-2 py-0.5 rounded ${plat.cls}`}>
                {plat.label}
              </span>
              <span className="text-xs font-mono text-gray-500">ID: {record.item_id}</span>
              <span className="text-xs text-gray-400">
                采集 {record.collect_count} 次 · {formatShortTime(record.collected_at)}
              </span>
              {record.collect_store_name && (
                <span className="text-xs text-gray-400">来源店铺: {record.collect_store_name}</span>
              )}
            </div>
            <h2 className="text-base font-semibold text-gray-900 mt-1 break-words">
              {det.title || record.title || record.item_id}
            </h2>
            <div className="text-xs text-indigo-600 truncate mt-0.5">
              <a
                href={record.canonical_url || record.source_url}
                target="_blank"
                rel="noreferrer"
                className="hover:underline"
              >
                {record.canonical_url || record.source_url}
              </a>
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => onRefreshCollect(record)}
              disabled={refreshing}
              className="px-2.5 py-1 text-xs border border-gray-300 rounded-md hover:bg-gray-50 disabled:opacity-50"
            >
              {refreshing ? '重新采集中…' : '重新采集'}
            </button>
            {onClose && (
              <button
                type="button"
                onClick={onClose}
                className="px-2 py-1 text-xs text-gray-400 hover:text-gray-700"
              >
                ✕
              </button>
            )}
          </div>
        </div>

        <div className="space-y-1.5 pt-1 border-t border-gray-100 text-xs">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-gray-500 font-medium shrink-0">已发布店铺：</span>
            {succeededStores.length === 0 ? (
              <span className="text-gray-400">暂无任何店铺发布过此链接</span>
            ) : (
              succeededStores.map(ps => <StoreSummaryPill key={ps.record_id} summary={ps} />)
            )}
          </div>
          {attemptStores.length > 0 && (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-gray-500 font-medium shrink-0">发布记录：</span>
              {attemptStores.map(ps => (
                <StoreSummaryPill key={ps.record_id} summary={ps} />
              ))}
            </div>
          )}
        </div>

        <div className="flex gap-2 pt-1">
          {(
            [
              ['detail', '采集详情'],
              ['publish', '发布到店铺'],
              ['history', `发布记录 (${historyRecords.length})`],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => setTab(k)}
              className={`px-3 py-1 text-xs font-medium rounded-md border transition-colors ${
                tab === k
                  ? 'bg-indigo-600 text-white border-indigo-600'
                  : 'bg-white text-gray-600 border-gray-200 hover:bg-gray-50'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-5 bg-gray-50">
        {tab === 'detail' && <CollectedDetailOverviewTab det={det} />}

        {tab === 'publish' && (
          <div className="space-y-4">
            <PublishChannelSettings
              taobaoStores={ctrl.taobaoStores}
              pickedStoreIds={ctrl.pickedStoreIds}
              publishedStores={publishedStores}
              onToggleStore={ctrl.toggleStorePick}
              publishChannel={ctrl.publishChannel}
              onChangeChannel={ctrl.setPublishChannel}
              targetPlatform={ctrl.targetPlatform}
              onChangeTargetPlatform={ctrl.setTargetPlatform}
              endpointMode={ctrl.endpointMode}
              onChangeEndpointMode={ctrl.setEndpointMode}
              autoSolveSlider={ctrl.autoSolveSlider}
              onChangeAutoSolveSlider={ctrl.setAutoSolveSlider}
              relayBase={ctrl.relayBase}
              onChangeRelayBase={ctrl.setRelayBase}
              relaySession={ctrl.relaySession}
              onChangeRelaySession={ctrl.setRelaySession}
              cloudRefreshBusy={ctrl.cloudRefreshBusy}
              cloudRefreshNote={ctrl.cloudRefreshNote}
              onRefreshCloudHosts={() => void ctrl.refreshCloudRelayHosts()}
              xwbBase={ctrl.xwbBase}
              onChangeXwbBase={ctrl.setXwbBase}
              xwbStoreName={ctrl.xwbStoreName}
              onChangeXwbStoreName={ctrl.setXwbStoreName}
              xwbCheckCookie={ctrl.xwbCheckCookie}
              onChangeXwbCheckCookie={ctrl.setXwbCheckCookie}
              xwbStatusBusy={ctrl.xwbStatusBusy}
              xwbStatusResult={ctrl.xwbStatusResult}
              onCheckXwbStatus={() => void ctrl.checkXwbStatus()}
            />

            <WarehousePublishPanelView controller={ctrl.warehouse} />

            {ctrl.isLocalChannel && (
              <>
                <CollectSection title={t('publishListing.title')}>
                  <div className="space-y-3 text-xs">
                    <button
                      type="button"
                      disabled={
                        ld.listingBusy || ctrl.publishBusy || ctrl.pickedStoreIds.length === 0
                      }
                      className="px-3 py-1.5 rounded border border-gray-300 disabled:opacity-50"
                      onClick={() => void ld.loadListingOptions()}
                    >
                      {t(ld.listingBusy ? 'publishListing.reading' : 'publishListing.read')}
                    </button>
                    {ld.optionsContext === ctrl.listingContext &&
                      ctrl.selectedStores.map(
                        store =>
                          ld.optionsByStore[store.id] && (
                            <fieldset key={store.id} className="p-2 space-y-2 border rounded">
                              <legend>{store.name}</legend>
                              <PublishListingSettings
                                options={ld.optionsByStore[store.id]}
                                onCategory={category => {
                                  if (category.leaf === false) {
                                    ld.setCategoryParent(category.id)
                                    void ld.loadListingOptions(category.id)
                                  } else {
                                    ctrl.setOverrides(previous => ({
                                      ...previous,
                                      cateId: category.id,
                                    }))
                                  }
                                }}
                                selection={ld.listingByStore[store.id] || {}}
                                mapping={ld.skuMappingByStore[store.id] || {}}
                                onChoice={(field, value) =>
                                  ld.updateListingChoice(store.id, field, value)
                                }
                                onMap={(pid, key, value) =>
                                  ld.updateSkuMapping(store.id, pid, key, value)
                                }
                              />
                            </fieldset>
                          ),
                      )}
                  </div>
                </CollectSection>
                <CollectSection title={t('publishListing.images')}>
                  <PublishImageSettings
                    settings={ctrl.releaseImages}
                    onChange={ctrl.setReleaseImages}
                    hasVertical={Boolean(det.images_3_4?.length)}
                  />
                </CollectSection>
              </>
            )}

            <PublishOverridesFields overrides={ctrl.overrides} onChange={ctrl.setOverrides} />

            <CollectSection title="3. 过滤与修补规则（filter* + Fix*）">
              <PublishFilterSettings
                value={ctrl.publishFilters}
                onChange={ctrl.setPublishFilters}
              />
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs mt-3 pt-3 border-t border-gray-200">
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={ctrl.taobaoNoBrand}
                    onChange={e => ctrl.setTaobaoNoBrand(e.target.checked)}
                  />
                  <span>强制设无品牌 (taobaoNoBrand)</span>
                </label>
                <label className="space-y-1">
                  <span>标题前缀</span>
                  <input
                    aria-label="标题前缀"
                    value={ctrl.titlePrefix}
                    onChange={e => ctrl.setTitlePrefix(e.target.value)}
                    className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
                  />
                </label>
                <label className="space-y-1">
                  <span>标题后缀</span>
                  <input
                    aria-label="标题后缀"
                    value={ctrl.titleSuffix}
                    onChange={e => ctrl.setTitleSuffix(e.target.value)}
                    className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
                  />
                </label>
              </div>

              <PublishCategoryReviewSection
                recordId={record.id}
                itemLabel={det.title || record.title || record.item_id}
                selectedStores={ctrl.selectedStores}
                activeReviewStore={ctrl.categoryReview.activeReviewStore}
                enabledSelectedStores={ctrl.categoryReview.enabledSelectedStores}
                requiresSingleStoreReview={ctrl.categoryReview.requiresSingleStoreReview}
                activeNeedsPreview={ctrl.categoryReview.activeNeedsPreview}
                activeAdoptionPendingPreview={ctrl.categoryReview.activeAdoptionPendingPreview}
                activeValue={ctrl.categoryReview.activeValue}
                activeDraft={ctrl.categoryReview.activeDraft}
                activeDecision={ctrl.categoryReview.activeDecision}
                onSelectFocusStore={ctrl.categoryReview.setFocusStoreId}
                onChangeValue={ctrl.categoryReview.updateActiveValue}
                onChangeDraft={ctrl.categoryReview.updateActiveDraft}
              />
            </CollectSection>

            {ctrl.publishError && (
              <div className="p-3 text-xs bg-rose-50 border border-rose-200 text-rose-800 rounded-lg">
                {ctrl.publishError}
              </div>
            )}

            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void ctrl.runPreview()}
                disabled={ctrl.previewBusy || ctrl.publishBusy}
                className="px-4 py-2 text-xs font-medium bg-white border border-gray-300 text-gray-800 rounded-lg hover:bg-gray-50 disabled:opacity-50"
              >
                {ctrl.previewBusy ? '预检生成中…' : '预检 & 预览五段 Payload'}
              </button>
              <button
                type="button"
                onClick={() => void ctrl.runPublish()}
                disabled={
                  ctrl.publishBusy ||
                  ctrl.previewBusy ||
                  ld.listingBusy ||
                  ctrl.pickedStoreIds.length === 0 ||
                  Boolean(ctrl.categoryReview.submitBlockReason)
                }
                className="px-4 py-2 text-xs font-medium bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50"
              >
                {ctrl.publishBusy
                  ? '正在提交发布…'
                  : `提交发布到选中的 ${ctrl.pickedStoreIds.length} 家店铺`}
              </button>
            </div>

            {previewData && (
              <CollectSection title="预检结果与五段 Payload 预览">
                <div className="text-xs space-y-2">
                  <div className="flex items-center gap-2">
                    <span
                      className={`px-2 py-0.5 rounded font-medium ${
                        previewData.passed_filters
                          ? 'bg-emerald-100 text-emerald-800'
                          : 'bg-rose-100 text-rose-800'
                      }`}
                    >
                      {previewData.passed_filters ? '过滤规则通过' : '被过滤拦截'}
                    </span>
                    <span className="text-gray-500">
                      已应用修补: {previewData.applied_fixes.length} 项
                    </span>
                  </div>
                  {previewData.filter_reasons.length > 0 && (
                    <div className="text-rose-700 bg-rose-50 p-2 rounded">
                      {previewData.filter_reasons.join('；')}
                    </div>
                  )}
                  {previewData.fix_warnings.length > 0 && (
                    <div className="text-amber-700 bg-amber-50 p-2 rounded">
                      {previewData.fix_warnings.join('；')}
                    </div>
                  )}
                  <PublishShelfStatus listing={previewData.payload?.listing} />
                  <pre className="text-[11px] bg-gray-900 text-gray-100 p-3 rounded max-h-64 overflow-auto">
                    {JSON.stringify(previewData.payload, null, 2)}
                  </pre>
                </div>
              </CollectSection>
            )}

            {ctrl.execResults && (
              <PublishExecutionResultsSection
                execResults={ctrl.execResults}
                publishBusy={ctrl.publishBusy}
                onConfirmReceipt={(attempt, created) => void ctrl.confirmReceipt(attempt, created)}
              />
            )}

            {ctrl.isLocalChannel &&
              ld.optionsContext === ctrl.listingContext &&
              ctrl.pickedStoreIds.some(id => ld.optionsByStore[id]?.category_id) && (
                <PublishSavedDefaultsSection
                  selectedStores={ctrl.selectedStores}
                  listingContext={ctrl.listingContext}
                  savedDefaults={ld.savedDefaults}
                  defaultsBusy={ld.defaultsBusy}
                  publishBusy={ctrl.publishBusy}
                  onLoadDefaults={() => void ld.loadCatPropDefaults()}
                  onRemoveDefault={(storeId, name) => void ld.removeCatPropDefault(storeId, name)}
                />
              )}

            {ctrl.isLocalChannel &&
              ld.activeCatProps &&
              ld.optionsContext === ctrl.listingContext &&
              ctrl.pickedStoreIds.some(id => ctrl.missingCatProps[id]?.length) && (
                <PublishMissingCatPropsSection
                  pickedStoreIds={ctrl.pickedStoreIds}
                  missingCatProps={ctrl.missingCatProps}
                  execResults={ctrl.execResults}
                  catPropValues={ld.catPropValues}
                  publishBusy={ctrl.publishBusy}
                  catPropSaved={ld.catPropSaved}
                  submitBlocked={Boolean(ctrl.categoryReview.submitBlockReason)}
                  onSetCatChoice={ld.setCatChoice}
                  onRetryPublish={storeIds => void ctrl.runPublish(storeIds)}
                  onSaveDefaults={() => void ld.saveCatPropDefaults()}
                />
              )}
          </div>
        )}

        {tab === 'history' && (
          <PublishHistoryTab
            historyRecords={historyRecords}
            publishError={ctrl.publishError}
            publishBusy={ctrl.publishBusy}
            onResumeDescription={rec => void ctrl.resumeDescription(rec)}
            onConfirmReceipt={(attempt, created) => void ctrl.confirmReceipt(attempt, created)}
          />
        )}
      </div>
    </div>
  )
}
