import type { CollectedDetailPayload } from '../../types'

interface CollectedExtraFieldsSectionProps {
  detail: CollectedDetailPayload
}

function asObj(val: unknown): Record<string, unknown> | null {
  return val && typeof val === 'object' && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null
}

function asArr(val: unknown): unknown[] {
  return Array.isArray(val) ? val : []
}

function textVal(val: unknown): string | null {
  if (val === null || val === undefined) return null
  if (typeof val === 'boolean') return val ? 'true' : 'false'
  const s = String(val).trim()
  return s || null
}

function serviceLabel(item: unknown): string {
  if (typeof item === 'string') return item
  const obj = asObj(item)
  if (!obj) return ''
  return (
    textVal(obj.name) ||
    textVal(obj.title) ||
    textVal(obj.serviceCode) ||
    textVal(obj.serviceId) ||
    JSON.stringify(obj)
  )
}

export function CollectedExtraFieldsSection({
  detail,
}: CollectedExtraFieldsSectionProps) {
  const rawPairs: Array<[string, string | null]> = [
    ['商品别名 (goodsName)', textVal(detail.goods_name)],
    ['总销量 (sellTotal)', textVal(detail.sell_total)],
    ['累计销量 (soldTotalCount)', textVal(detail.sold_total_count)],
    ['更多库存 (moreQuantity)', textVal(detail.more_quantity)],
    ['上架时间 (upShelfDate_m)', textVal(detail.up_shelf_date_m)],
    ['价格标题 (priceTitle)', textVal(detail.price_title)],
    ['价格后缀 (priceTail)', textVal(detail.price_tail)],
    ['价格颜色 (priceColor)', textVal(detail.price_color)],
    ['展示标题 (showTitle)', textVal(detail.show_title)],
    ['建议促销 (sugProm)', textVal(detail.sug_prom)],
    ['排序 (sortOrder)', textVal(detail.sort_order)],
    ['发货区域 ID (areaId)', textVal(detail.area_id)],
    ['邮费 (postage)', textVal(detail.postage)],
    ['收藏数 (favCount)', textVal(detail.fav_count)],
    ['一级类目名', textVal(detail.root_category_name)],
    ['店铺类型 (shopType)', textVal(detail.shop_type)],
  ]
  const scalarPairs = rawPairs.filter(
    (pair): pair is [string, string] => Boolean(pair[1]),
  )

  const basicService = asObj(detail.basic_service)
  const serviceProtection = asObj(detail.service_protection)
  const guaranteeFloat = asObj(detail.guarantee_item_float)
  const deliveryServices = asArr(detail.delivery_service)
  const originServices = asArr(detail.origin_service)
  const oldFloatServices = asArr(detail.old_float_service)
  const specsList = asArr(detail.specs_list)
  const diagnose = asObj(detail.diagnose_info_v2)

  const hasServices =
    Boolean(basicService && Object.keys(basicService).length > 0) ||
    Boolean(serviceProtection && Object.keys(serviceProtection).length > 0) ||
    Boolean(guaranteeFloat && Object.keys(guaranteeFloat).length > 0) ||
    deliveryServices.length > 0 ||
    originServices.length > 0 ||
    oldFloatServices.length > 0

  const hasDiagnose = Boolean(diagnose && Object.keys(diagnose).length > 0)

  if (
    scalarPairs.length === 0 &&
    !hasServices &&
    specsList.length === 0 &&
    !hasDiagnose
  ) {
    return null
  }

  return (
    <div className="space-y-4">
      {scalarPairs.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-lg p-3.5 space-y-2.5">
          <div className="text-xs font-semibold text-gray-700">补充采集字段</div>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
            {scalarPairs.map(([label, value]) => (
              <div
                key={label}
                className="p-2 bg-gray-50 rounded border border-gray-100"
              >
                <div className="text-[11px] text-gray-500">{label}</div>
                <div className="text-gray-900 font-medium truncate" title={value}>
                  {value}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {hasServices && (
        <div className="bg-white border border-gray-200 rounded-lg p-3.5 space-y-2 text-xs">
          <div className="text-xs font-semibold text-gray-700">服务保障</div>
          {basicService && Object.keys(basicService).length > 0 && (
            <div>
              <span className="text-gray-500">基础服务 (basicService): </span>
              <span className="text-gray-900">
                {textVal(basicService.name) || textVal(basicService.id) || '--'}
              </span>
              {asArr(basicService.services).length > 0 && (
                <div className="flex flex-wrap gap-1 mt-1">
                  {asArr(basicService.services).map((sv, i) => (
                    <span
                      key={i}
                      className="px-2 py-0.5 bg-gray-50 border border-gray-200 rounded"
                    >
                      {serviceLabel(sv)}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}
          {serviceProtection && asArr(serviceProtection.items).length > 0 && (
            <div>
              <span className="text-gray-500">保障项 (serviceProtection): </span>
              <div className="flex flex-wrap gap-1 mt-1">
                {asArr(serviceProtection.items).map((sv, i) => (
                  <span
                    key={i}
                    className="px-2 py-0.5 bg-gray-50 border border-gray-200 rounded"
                  >
                    {serviceLabel(sv)}
                  </span>
                ))}
              </div>
            </div>
          )}
          {guaranteeFloat && Object.keys(guaranteeFloat).length > 0 && (
            <div className="flex flex-wrap gap-1">
              {asArr(guaranteeFloat.services).map((sv, i) => (
                <span
                  key={`gf-${i}`}
                  className="px-2 py-0.5 bg-gray-50 border border-gray-200 rounded"
                >
                  {serviceLabel(sv)}
                </span>
              ))}
            </div>
          )}
          {deliveryServices.length > 0 && (
            <div>
              <span className="text-gray-500">物流服务 (deliveryService): </span>
              <span>{deliveryServices.map(serviceLabel).join('、')}</span>
            </div>
          )}
          {originServices.length > 0 && (
            <div>
              <span className="text-gray-500">产地服务 (originService): </span>
              <span>{originServices.map(serviceLabel).join('、')}</span>
            </div>
          )}
          {oldFloatServices.length > 0 && (
            <div>
              <span className="text-gray-500">旧浮层服务 (oldFloatService): </span>
              <span>{oldFloatServices.map(serviceLabel).join('、')}</span>
            </div>
          )}
        </div>
      )}

      {specsList.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-lg p-3.5 space-y-2 text-xs">
          <div className="text-xs font-semibold text-gray-700">
            规格列表 (specsList · {specsList.length})
          </div>
          <div className="space-y-1.5">
            {specsList.map((rawSpec, i) => {
              const spec = asObj(rawSpec)
              if (!spec) return null
              return (
                <div key={i} className="p-2 bg-gray-50 rounded border border-gray-100">
                  <span className="font-medium text-gray-800">
                    {textVal(spec.name) || '规格'}:{' '}
                  </span>
                  <span className="text-gray-700">
                    {asArr(spec.values)
                      .map(v => textVal(asObj(v)?.name) || '')
                      .filter(Boolean)
                      .join(' / ')}
                  </span>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {hasDiagnose && diagnose && (
        <div className="bg-white border border-gray-200 rounded-lg p-3.5 space-y-1 text-xs">
          <div className="text-xs font-semibold text-gray-700">
            商品诊断 (diagnoseInfoV2)
          </div>
          <div className="text-gray-700">
            质量分: {textVal(diagnose.qualityScore) ?? '—'} · 质量等级:{' '}
            {textVal(diagnose.qualityGrade) ?? '—'}
          </div>
        </div>
      )}
    </div>
  )
}
