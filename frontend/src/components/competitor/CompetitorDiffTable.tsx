import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { CompetitorDiff, CompetitorDiffRow } from './competitorTypes'

type Bucket = 'added' | 'removed' | 'price_changed' | 'sold_changed'

const BUCKETS: Bucket[] = ['added', 'removed', 'price_changed', 'sold_changed']

function deltaLabel(delta: number | null | undefined): string {
  if (delta === null || delta === undefined) return '--'
  const sign = delta > 0 ? '+' : ''
  return `${sign}${delta.toFixed(2)}`
}

export function CompetitorDiffTable({ diff }: { diff: CompetitorDiff }) {
  const { t } = useTranslation()
  const [bucket, setBucket] = useState<Bucket>('added')
  const labels: Record<Bucket, string> = {
    added: t('competitor.diff.added', '新上架'),
    removed: t('competitor.diff.removed', '下架'),
    price_changed: t('competitor.diff.priceChanged', '改价'),
    sold_changed: t('competitor.diff.soldChanged', '销量变化'),
  }
  const rows: CompetitorDiffRow[] = diff[bucket] || []

  return (
    <div className="space-y-2 text-xs">
      {diff.warnings.length > 0 && (
        <div className="rounded border border-amber-300 bg-amber-50 px-2.5 py-2 text-amber-800">
          <div className="font-medium">
            {t('competitor.diff.coverageWarning', '对比范围提醒')}
          </div>
          <ul className="mt-1 list-disc space-y-0.5 pl-4">
            {diff.warnings.map(warning => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex flex-wrap gap-1.5">
        {BUCKETS.map(key => (
          <button
            key={key}
            type="button"
            onClick={() => setBucket(key)}
            className={`rounded border px-2 py-1 ${
              bucket === key
                ? 'border-slate-800 bg-slate-800 text-white'
                : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50'
            }`}
          >
            {labels[key]}（{diff.counts[key]}）
          </button>
        ))}
        <span className="self-center text-gray-500">
          {t('competitor.diff.unchanged', '未变化')}：{diff.unchanged_count}
        </span>
      </div>

      {rows.length === 0 ? (
        <div className="rounded border border-gray-200 bg-gray-50 px-2.5 py-3 text-gray-500">
          {t('competitor.diff.empty', '这一类没有变化')}
        </div>
      ) : (
        <div className="overflow-x-auto rounded border border-gray-200">
          <table className="w-full border-collapse">
            <thead className="bg-gray-50 text-gray-600">
              <tr>
                <th className="px-2 py-1.5 text-left font-medium">
                  {t('competitor.diff.item', '商品')}
                </th>
                <th className="px-2 py-1.5 text-left font-medium">
                  {t('competitor.diff.price', '价格')}
                </th>
                {bucket === 'price_changed' && (
                  <th className="px-2 py-1.5 text-left font-medium">
                    {t('competitor.diff.delta', '涨跌')}
                  </th>
                )}
                {bucket === 'sold_changed' && (
                  <th className="px-2 py-1.5 text-left font-medium">
                    {t('competitor.diff.sold', '销量展示值')}
                  </th>
                )}
                <th className="px-2 py-1.5 text-left font-medium">
                  {t('competitor.diff.listedAt', '上新时间')}
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map(row => (
                <tr key={row.item_id} className="border-t border-gray-100">
                  <td className="px-2 py-1.5">
                    <div className="flex items-center gap-2">
                      {row.image ? (
                        <img
                          src={row.image}
                          alt=""
                          className="h-8 w-8 rounded object-cover"
                        />
                      ) : (
                        <div className="h-8 w-8 rounded bg-gray-100" />
                      )}
                      <div className="min-w-0">
                        {row.url ? (
                          <a
                            href={row.url}
                            target="_blank"
                            rel="noreferrer"
                            className="block max-w-[22rem] truncate text-slate-800 underline"
                          >
                            {row.title || row.item_id}
                          </a>
                        ) : (
                          <span className="block max-w-[22rem] truncate">
                            {row.title || row.item_id}
                          </span>
                        )}
                        <span className="text-gray-400">{row.item_id}</span>
                      </div>
                    </div>
                  </td>
                  <td className="px-2 py-1.5">
                    {bucket === 'price_changed' ? (
                      <span>
                        <span className="text-gray-400 line-through">
                          {row.old_price || '--'}
                        </span>
                        {' → '}
                        <span className="font-medium">{row.new_price || '--'}</span>
                      </span>
                    ) : (
                      <span>{row.price || '--'}</span>
                    )}
                  </td>
                  {bucket === 'price_changed' && (
                    <td
                      className={`px-2 py-1.5 font-medium ${
                        (row.delta ?? 0) < 0 ? 'text-emerald-700' : 'text-rose-700'
                      }`}
                    >
                      {deltaLabel(row.delta)}
                    </td>
                  )}
                  {bucket === 'sold_changed' && (
                    <td className="px-2 py-1.5">
                      <span className="text-gray-400">{row.old_sold_text || '--'}</span>
                      {' → '}
                      <span>{row.new_sold_text || '--'}</span>
                    </td>
                  )}
                  <td className="px-2 py-1.5 text-gray-500">
                    {row.listed_at || t('competitor.diff.notShown', '页面未提供')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}