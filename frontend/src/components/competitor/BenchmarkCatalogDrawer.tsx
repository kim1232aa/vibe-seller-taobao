import { useState } from 'react'
import type { BenchmarkCatalogItem } from './benchmarkTypes'

export function BenchmarkCatalogDrawer({
  platformLabel,
  items,
  overviewCount,
  trafficCount,
}: {
  platformLabel: string
  items: BenchmarkCatalogItem[]
  overviewCount: number
  trafficCount: number
}) {
  const [group, setGroup] = useState<'all' | 'overview' | 'traffic'>('all')
  const [q, setQ] = useState('')

  const filtered = items.filter(it => {
    if (group !== 'all' && it.group !== group) return false
    const needle = q.trim().toLowerCase()
    if (!needle) return true
    return (
      it.metric_id.toLowerCase().includes(needle) ||
      it.name.toLowerCase().includes(needle) ||
      String(it.src || '').toLowerCase().includes(needle)
    )
  })

  return (
    <div className="space-y-2 rounded border border-gray-200 bg-gray-50 p-2.5 text-xs">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="font-medium text-gray-800">
          {platformLabel}「竞争洞察」{overviewCount + trafficCount} 项参考目录
        </span>
        <select
          aria-label="目录分组"
          className="rounded border border-gray-300 bg-white px-2 py-1 text-xs"
          value={group}
          onChange={e => setGroup(e.target.value as 'all' | 'overview' | 'traffic')}
        >
          <option value="all">全部（{overviewCount + trafficCount}）</option>
          <option value="overview">店铺概览对标（{overviewCount}）</option>
          <option value="traffic">流量来源同行环比（{trafficCount}）</option>
        </select>
        <input
          aria-label="搜索目录指标"
          className="min-w-[12rem] flex-1 rounded border border-gray-300 bg-white px-2 py-1 text-xs"
          placeholder="筛选指标名、指标ID或来源..."
          value={q}
          onChange={e => setQ(e.target.value)}
        />
        <span className="text-gray-500">显示 {filtered.length} / {items.length}</span>
      </div>
      <div className="max-h-56 overflow-auto rounded border border-gray-200 bg-white">
        <table className="w-full border-collapse text-left text-xs">
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th className="p-1.5">指标 ID</th>
              <th className="p-1.5">指标名称</th>
              <th className="p-1.5">建议单位</th>
              <th className="p-1.5">上游来源</th>
              <th className="p-1.5">真实状态</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map(it => (
              <tr key={it.metric_id} className="border-t border-gray-100">
                <td className="p-1.5 font-mono text-[11px] text-gray-700">
                  {it.metric_id}
                </td>
                <td className="p-1.5">{it.name}</td>
                <td className="p-1.5 text-gray-500">{it.suggested_unit || '—'}</td>
                <td className="p-1.5 text-gray-500">{it.source_name || it.src || '—'}</td>
                <td className="p-1.5">
                  <span
                    className={
                      it.source_status === 'verified'
                        ? 'rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800'
                        : 'rounded bg-rose-100 px-1.5 py-0.5 text-rose-800'
                    }
                  >
                    {it.status_label}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
