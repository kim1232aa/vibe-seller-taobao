import { useState, type Dispatch, type SetStateAction } from 'react'

const fieldClass = 'w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white'

export interface PublishFilterSettingsValue {
  noSku: boolean
  notBaoYou: boolean
  title: string
  priceMin: string
  priceMax: string
  allViolations: boolean
  seasons: string[]
  categories: string
  brand: string
  seller: string
  description: string
  sku: string
  skuOption: 'sku' | 'goods'
  black: string
  stockMin: string
  skuPriceMin: string
  skuPriceMax: string
  skuStockMin: string
  saleMin: string
  detailImageMin: string
  titleEnglishMax: string
}

export function PublishFilterSettings({
  value,
  onChange,
}: {
  value: PublishFilterSettingsValue
  onChange: Dispatch<SetStateAction<PublishFilterSettingsValue>>
}) {
  const [expanded, setExpanded] = useState(false)
  const patch = <K extends keyof PublishFilterSettingsValue>(
    key: K,
    next: PublishFilterSettingsValue[K],
  ) => onChange(current => ({ ...current, [key]: next }))
  const toggleSeason = (season: string, checked: boolean) => {
    onChange(current => ({
      ...current,
      seasons: checked
        ? [...current.seasons, season]
        : current.seasons.filter(item => item !== season),
    }))
  }

  return (
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap gap-4">
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={value.noSku}
            onChange={event => patch('noSku', event.target.checked)}
          />
          <span>过滤无 SKU</span>
        </label>
        <label className="flex items-center gap-1.5">
          <input
            type="checkbox"
            checked={value.notBaoYou}
            onChange={event => patch('notBaoYou', event.target.checked)}
          />
          <span>过滤不包邮</span>
        </label>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        <label className="space-y-1 sm:col-span-3">
          <span>标题过滤（每行一个）</span>
          <textarea
            aria-label="标题过滤（每行一个）"
            rows={2}
            className={fieldClass}
            value={value.title}
            onChange={event => patch('title', event.target.value)}
          />
        </label>
        <label className="space-y-1">
          <span>商品最低价</span>
          <input
            aria-label="商品最低价"
            type="number"
            min={0}
            className={fieldClass}
            value={value.priceMin}
            onChange={event => patch('priceMin', event.target.value)}
          />
        </label>
        <label className="space-y-1">
          <span>商品最高价</span>
          <input
            aria-label="商品最高价"
            type="number"
            min={0}
            className={fieldClass}
            value={value.priceMax}
            onChange={event => patch('priceMax', event.target.value)}
          />
        </label>
      </div>

      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded(current => !current)}
        className="px-3 py-1.5 rounded border border-gray-300 bg-white hover:bg-gray-50"
      >
        {expanded ? '收起高级过滤' : '展开高级过滤'}
      </button>

      {expanded && (
        <div className="p-3 border border-gray-200 rounded-lg bg-gray-50/60 space-y-3">
          <div className="flex flex-wrap gap-4">
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={value.allViolations}
                onChange={event => patch('allViolations', event.target.checked)}
              />
              <span>过滤所有违规商品</span>
            </label>
            <fieldset className="flex flex-wrap items-center gap-3">
              <legend className="float-left mr-1 text-gray-600">上市季节：</legend>
              {[
                ['chun', '春季'],
                ['xia', '夏季'],
                ['qiu', '秋季'],
                ['dong', '冬季'],
              ].map(([key, label]) => (
                <label key={key} className="flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={value.seasons.includes(key)}
                    onChange={event => toggleSeason(key, event.target.checked)}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </fieldset>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {[
              ['categories', '类目过滤（每行一个）'],
              ['brand', '品牌过滤（每行一个）'],
              ['seller', '店铺过滤（每行一个）'],
              ['description', '描述过滤（每行一个）'],
              ['sku', 'SKU 过滤词（每行一个）'],
              ['black', '黑名单（标题和 SKU，每行一个）'],
            ].map(([key, label]) => (
              <label key={key} className="space-y-1">
                <span>{label}</span>
                <textarea
                  aria-label={label}
                  rows={3}
                  className={fieldClass}
                  value={String(value[key as keyof PublishFilterSettingsValue])}
                  onChange={event => patch(
                    key as keyof PublishFilterSettingsValue,
                    event.target.value as never,
                  )}
                />
              </label>
            ))}
            <label className="space-y-1">
              <span>SKU 过滤范围</span>
              <select
                aria-label="SKU 过滤范围"
                className={fieldClass}
                value={value.skuOption}
                onChange={event => patch(
                  'skuOption',
                  event.target.value as 'sku' | 'goods',
                )}
              >
                <option value="sku">只过滤命中的 SKU</option>
                <option value="goods">过滤整个商品</option>
              </select>
            </label>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            {[
              ['stockMin', '总库存下限'],
              ['skuPriceMin', 'SKU 最低价（小于等于过滤）'],
              ['skuPriceMax', 'SKU 最高价（大于等于过滤）'],
              ['skuStockMin', 'SKU 库存下限（小于等于过滤）'],
              ['saleMin', '销量下限'],
              ['detailImageMin', '详情图数量下限'],
              ['titleEnglishMax', '标题英文字母上限'],
            ].map(([key, label]) => (
              <label key={key} className="space-y-1">
                <span>{label}</span>
                <input
                  aria-label={label}
                  type="number"
                  min={0}
                  className={fieldClass}
                  value={String(value[key as keyof PublishFilterSettingsValue])}
                  onChange={event => patch(
                    key as keyof PublishFilterSettingsValue,
                    event.target.value as never,
                  )}
                />
              </label>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
