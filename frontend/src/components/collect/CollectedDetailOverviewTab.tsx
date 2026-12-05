import type { ReactNode } from 'react'
import type { CollectedDetailPayload } from '../../types'
import { CollectedExtraFieldsSection } from './CollectedExtraFieldsSection'

export function CollectSection({
  title,
  children,
}: {
  title: string
  children: ReactNode
}) {
  return (
    <div className="bg-white border border-gray-200 rounded-lg p-3.5 space-y-2.5">
      <div className="text-xs font-semibold text-gray-700">{title}</div>
      {children}
    </div>
  )
}

export function StatCard({ label, value }: { label: string; value: unknown }) {
  const text = value === null || value === undefined || value === '' ? '—' : String(value)
  return (
    <div className="p-2.5 bg-white border border-gray-200 rounded-lg">
      <div className="text-[11px] text-gray-500">{label}</div>
      <div className="text-xs font-medium text-gray-900 truncate mt-0.5" title={text}>
        {text}
      </div>
    </div>
  )
}

export function CollectedDetailOverviewTab({ det }: { det: CollectedDetailPayload }) {
  return (
    <>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-sm">
        <StatCard label="销售价" value={det.price} />
        <StatCard label="划线价/原价" value={det.origin_price} />
        <StatCard label="库存" value={det.stock_text ?? det.stock} />
        <StatCard label="销量" value={det.sold_vague ?? det.sold} />
        <StatCard label="类目 ID" value={det.category_id} />
        <StatCard label="SPU ID" value={det.spu_id} />
        <StatCard label="来源店铺" value={det.shop_name} />
        <StatCard
          label="卖家/信用"
          value={[det.seller_nick, det.credit_level].filter(Boolean).join(' · ') || null}
        />
        <StatCard label="发货地" value={det.send_city} />
        <StatCard label="副标题" value={det.sub_title} />
        <StatCard label="提取来源" value={det.source} />
        <StatCard label="PC 详情链接" value={det.pc_desc_url} />
      </div>

      {(det.images?.length ?? 0) > 0 && (
        <CollectSection title={`1:1 主图 (${det.images!.length})`}>
          <div className="flex gap-2 overflow-x-auto pb-1">
            {det.images!.map((src, i) => (
              <img
                key={i}
                src={src}
                alt={`main-${i}`}
                className="h-24 w-24 object-cover rounded border border-gray-200 bg-white shrink-0"
              />
            ))}
          </div>
        </CollectSection>
      )}

      {(det.images_3_4?.length ?? 0) > 0 && (
        <CollectSection title={`3:4 主图 (${det.images_3_4!.length})`}>
          <div className="flex gap-2 overflow-x-auto pb-1">
            {det.images_3_4!.map((src, i) => (
              <img
                key={i}
                src={src}
                alt={`34-${i}`}
                className="h-28 w-21 object-cover rounded border border-gray-200 bg-white shrink-0"
              />
            ))}
          </div>
        </CollectSection>
      )}

      {det.video_url && (
        <CollectSection title="主图视频">
          <div className="text-xs text-indigo-700 break-all">{det.video_url}</div>
        </CollectSection>
      )}

      {(det.sku_props?.length ?? 0) > 0 && (
        <CollectSection title={`销售属性树 (${det.sku_props!.length})`}>
          <div className="space-y-2">
            {det.sku_props!.map((prop, pi) => (
              <div key={pi} className="p-2.5 bg-gray-50 rounded border border-gray-200">
                <div className="text-xs font-medium text-gray-800 mb-1.5">
                  {prop.name || '属性'} (pid: {prop.pid || '-'})
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {(prop.values || []).map((v, vi) => (
                    <span
                      key={vi}
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-xs bg-white border border-gray-200 rounded"
                    >
                      {v.image && (
                        <img src={v.image} alt="" className="w-4 h-4 rounded object-cover" />
                      )}
                      <span>{v.name}</span>
                      {v.vid && <span className="text-[10px] text-gray-400">({v.vid})</span>}
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </CollectSection>
      )}

      {(det.skus?.length ?? 0) > 0 && (
        <CollectSection title={`SKU 明细 (${det.skus!.length})`}>
          <div className="overflow-x-auto max-h-72 border border-gray-200 rounded">
            <table className="w-full text-xs text-left">
              <thead className="bg-gray-100 text-gray-600 sticky top-0">
                <tr>
                  <th className="px-2 py-1.5">skuId</th>
                  <th className="px-2 py-1.5">propPath</th>
                  <th className="px-2 py-1.5">价格</th>
                  <th className="px-2 py-1.5">原价/券前</th>
                  <th className="px-2 py-1.5">库存</th>
                  <th className="px-2 py-1.5">物流时效</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100 bg-white">
                {det.skus!.map((sku, idx) => (
                  <tr key={idx}>
                    <td className="px-2 py-1 font-mono">{String(sku.skuId ?? '-')}</td>
                    <td className="px-2 py-1 font-mono text-gray-500">
                      {String(sku.propPath ?? '-')}
                    </td>
                    <td className="px-2 py-1 text-gray-900">{String(sku.price ?? '-')}</td>
                    <td className="px-2 py-1 text-gray-500">
                      {String(sku.origin_price ?? sku.sub_price ?? '-')}
                    </td>
                    <td className="px-2 py-1">
                      {String(sku.quantity_text ?? sku.quantity ?? '-')}
                    </td>
                    <td className="px-2 py-1 text-gray-600">
                      {String(sku.logistics_time ?? '-')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </CollectSection>
      )}

      {((det.props?.length ?? 0) > 0 || (det.group_props?.length ?? 0) > 0) && (
        <CollectSection title="商品属性 / 参数">
          <div className="grid grid-cols-2 gap-2 text-xs">
            {[...(det.props || []), ...(det.group_props || [])].map((p, i) => (
              <div key={i} className="p-2 bg-gray-50 rounded border border-gray-100">
                <span className="text-gray-500">{p.name}: </span>
                <span className="text-gray-900">{(p.values || []).join(', ')}</span>
              </div>
            ))}
          </div>
        </CollectSection>
      )}

      {(det.desc?.images?.length ?? 0) > 0 && (
        <CollectSection title={`详情描述图 (${det.desc!.images!.length})`}>
          <div className="flex gap-2 overflow-x-auto pb-1">
            {det.desc!.images!.map((src, i) => (
              <img
                key={i}
                src={src}
                alt={`desc-${i}`}
                className="h-24 w-auto object-contain rounded border border-gray-200 bg-white shrink-0"
              />
            ))}
          </div>
        </CollectSection>
      )}

      <CollectedExtraFieldsSection detail={det} />
    </>
  )
}
