import type { MissingCategoryProp, PublishRecordOut, Store } from '../../types'
import { CollectSection } from './CollectedDetailOverviewTab'

export interface PublishOverridesState {
  title: string
  shortTitle: string
  notes: string
  huoHao: string
  cateId: string
  shopCateName: string
  editWeight: {
    long: string | number
    width: string | number
    height: string | number
    weight: string | number
  }
}

export function PublishOverridesFields({
  overrides,
  onChange,
}: {
  overrides: PublishOverridesState
  onChange: (next: PublishOverridesState) => void
}) {
  return (
    <CollectSection title="2. 编辑五段发布字段（baseInfo / editWeight mm+kg）">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
        <div>
          <label className="block text-gray-500 mb-1">商品标题 (baseInfo.title)</label>
          <input
            value={overrides.title}
            onChange={e => onChange({ ...overrides, title: e.target.value })}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          />
        </div>
        <div>
          <label className="block text-gray-500 mb-1">短标题 (baseInfo.shortTitle)</label>
          <input
            value={overrides.shortTitle}
            onChange={e => onChange({ ...overrides, shortTitle: e.target.value })}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          />
        </div>
        <div>
          <label className="block text-gray-500 mb-1">关键词 (notes → keywords)</label>
          <input
            value={overrides.notes}
            onChange={e => onChange({ ...overrides, notes: e.target.value })}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          />
        </div>
        <div>
          <label className="block text-gray-500 mb-1">货号 (baseInfo.huoHao)</label>
          <input
            value={overrides.huoHao}
            onChange={e => onChange({ ...overrides, huoHao: e.target.value })}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          />
        </div>
        <div>
          <label className="block text-gray-500 mb-1">类目 ID (baseInfo.cateId)</label>
          <input
            value={overrides.cateId}
            onChange={e => onChange({ ...overrides, cateId: e.target.value })}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          />
        </div>
        <div>
          <label className="block text-gray-500 mb-1">店铺分类 (shopCateName)</label>
          <input
            value={overrides.shopCateName}
            onChange={e => onChange({ ...overrides, shopCateName: e.target.value })}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          />
        </div>
      </div>
      <div className="grid grid-cols-4 gap-2 mt-3 text-xs">
        {(
          [
            ['long', '长 (mm)'],
            ['width', '宽 (mm)'],
            ['height', '高 (mm)'],
            ['weight', '重量 (kg)'],
          ] as const
        ).map(([field, label]) => (
          <div key={field}>
            <label className="block text-gray-500 mb-1">{label}</label>
            <input
              type="number"
              value={overrides.editWeight[field]}
              onChange={e =>
                onChange({
                  ...overrides,
                  editWeight: { ...overrides.editWeight, [field]: e.target.value },
                })
              }
              className="w-full px-2 py-1 border border-gray-300 rounded bg-white"
            />
          </div>
        ))}
      </div>
    </CollectSection>
  )
}

export function PublishSavedDefaultsSection({
  selectedStores,
  listingContext,
  savedDefaults,
  defaultsBusy,
  publishBusy,
  onLoadDefaults,
  onRemoveDefault,
}: {
  selectedStores: Store[]
  listingContext: string
  savedDefaults: {
    context: string
    props: Record<string, Record<string, string | string[]>>
  } | null
  defaultsBusy: boolean
  publishBusy: boolean
  onLoadDefaults: () => void
  onRemoveDefault: (storeId: string, name: string) => void
}) {
  return (
    <CollectSection title="店铺类目默认值">
      <button
        type="button"
        disabled={defaultsBusy || publishBusy}
        onClick={onLoadDefaults}
        className="px-2.5 py-1.5 border rounded text-xs hover:bg-gray-50 disabled:opacity-50"
      >
        查看已保存的默认值
      </button>
      {savedDefaults?.context === listingContext && (
        <div className="mt-2 space-y-2 text-xs">
          {selectedStores
            .filter(store => store.id in savedDefaults.props)
            .map(store => (
              <div key={store.id} className="rounded border p-2">
                <p className="font-medium">{store.name}</p>
                {Object.entries(savedDefaults.props[store.id]).map(([name, value]) => (
                  <div key={name} className="flex items-center justify-between gap-2 py-1">
                    <span>
                      {name} · {Array.isArray(value) ? value.join('、') : value}
                    </span>
                    <button
                      type="button"
                      aria-label={`移除默认值 ${name}`}
                      disabled={defaultsBusy || publishBusy}
                      onClick={() => onRemoveDefault(store.id, name)}
                      className="text-rose-700 hover:underline disabled:opacity-50"
                    >
                      移除
                    </button>
                  </div>
                ))}
                {Object.keys(savedDefaults.props[store.id]).length === 0 && (
                  <p className="text-gray-500">暂无默认值</p>
                )}
              </div>
            ))}
        </div>
      )}
    </CollectSection>
  )
}

export function PublishMissingCatPropsSection({
  pickedStoreIds,
  missingCatProps,
  execResults,
  catPropValues,
  publishBusy,
  catPropSaved,
  submitBlocked,
  onSetCatChoice,
  onRetryPublish,
  onSaveDefaults,
}: {
  pickedStoreIds: string[]
  missingCatProps: Record<string, MissingCategoryProp[]>
  execResults: PublishRecordOut[] | null
  catPropValues: Record<string, Record<string, string | string[]>>
  publishBusy: boolean
  catPropSaved: string | null
  submitBlocked: boolean
  onSetCatChoice: (storeId: string, name: string, value: string | string[]) => void
  onRetryPublish: (storeIds: string[]) => void
  onSaveDefaults: () => void
}) {
  return (
    <CollectSection title="待补充的类目属性">
      <div className="space-y-3 text-xs">
        <p className="text-gray-600">
          请核对目标类目的选项。填写后可以仅用于本次发布，也可以保存给同店同类目缺少该属性的商品。
        </p>
        {Object.entries(missingCatProps)
          .filter(([id]) => pickedStoreIds.includes(id))
          .map(([storeId, props]) => (
            <div key={storeId} className="p-2.5 bg-white border border-amber-200 rounded space-y-2">
              <div className="font-medium text-gray-900">
                {execResults?.find(r => r.store_id === storeId)?.store_name || storeId}
              </div>
              {props.map(prop => (
                <label key={prop.name} className="flex items-center gap-2">
                  <span className="w-40 shrink-0 text-gray-700" title={prop.field}>
                    {prop.label}
                  </span>
                  {prop.reason === 'platform_locked' ? (
                    <span className="text-amber-700">平台锁定，请在目标店铺核对该属性</span>
                  ) : prop.options.length > 0 ? (
                    <select
                      aria-label={prop.label}
                      multiple={prop.multiple}
                      className="border border-gray-300 rounded px-2 py-1 bg-white"
                      value={catPropValues[storeId]?.[prop.name] ?? (prop.multiple ? [] : '')}
                      onChange={event =>
                        onSetCatChoice(
                          storeId,
                          prop.name,
                          prop.multiple
                            ? Array.from(
                                event.currentTarget.selectedOptions,
                                option => option.value,
                              )
                            : event.currentTarget.value,
                        )
                      }
                    >
                      {!prop.multiple && <option value="">请选择</option>}
                      {prop.options.map(option => (
                        <option key={String(option.value)} value={option.text}>
                          {option.text}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      aria-label={prop.label}
                      className="border border-gray-300 rounded px-2 py-1 flex-1"
                      placeholder={prop.multiple ? '多个值用、或逗号分隔' : '填写属性值'}
                      value={catPropValues[storeId]?.[prop.name] ?? ''}
                      onChange={event =>
                        onSetCatChoice(
                          storeId,
                          prop.name,
                          prop.multiple
                            ? event.currentTarget.value.split(/[、,，;；]/)
                            : event.currentTarget.value,
                        )
                      }
                    />
                  )}
                </label>
              ))}
            </div>
          ))}
        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            disabled={publishBusy || submitBlocked}
            onClick={() => onRetryPublish(pickedStoreIds.filter(id => missingCatProps[id]?.length))}
            className="px-3 py-1.5 rounded bg-amber-600 text-white disabled:opacity-50"
          >
            填好了，重试发布
          </button>
          <button
            type="button"
            disabled={publishBusy}
            onClick={onSaveDefaults}
            className="px-3 py-1.5 rounded bg-gray-700 text-white disabled:opacity-50"
          >
            保存为该店该类目默认值
          </button>
          {catPropSaved && <span className="text-emerald-700">{catPropSaved}</span>}
        </div>
      </div>
    </CollectSection>
  )
}
