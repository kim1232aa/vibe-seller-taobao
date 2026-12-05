import { useEffect, useState } from 'react'
import type { Store } from '../../types'
import { benchmarkApi, downloadBenchmarkFile } from './benchmarkApi'
import { BenchmarkCatalogDrawer } from './BenchmarkCatalogDrawer'
import { BenchmarkImportForm } from './BenchmarkImportForm'
import type { BenchmarkCatalogResponse, BenchmarkPlatform, BenchmarkRecordsResponse } from './benchmarkTypes'

const platformLabels = { taobao: '淘宝', tmall: '天猫', pdd: '拼多多' } as const
const supportedPlatforms = ['taobao', 'tmall', 'pdd'] as const
const field = 'rounded border border-gray-300 bg-white px-2 py-1.5 disabled:opacity-50'

function storeBenchmarkPlatforms(store?: Store): BenchmarkPlatform[] {
  const mapped = Object.keys(store?.platform_countries ?? {})
  const platforms = (mapped.length ? mapped : store?.platforms ?? []).map(p => p.trim().toLowerCase())
  return supportedPlatforms.filter(p => platforms.includes(p))
}

export function BenchmarkComparePanel({ stores, storeId }: { stores: Store[]; storeId: string | null }) {
  const [picked, setPicked] = useState('')
  const [choice, setChoice] = useState<BenchmarkPlatform>()
  const available = stores.filter(store => storeBenchmarkPlatforms(store).length > 0)
  const store = stores.find(s => s.id === (storeId ?? picked))
  const platforms = storeBenchmarkPlatforms(store)
  const platform = choice && platforms.includes(choice) ? choice : platforms[0]
  return (
    <section className="space-y-3" aria-label="国内经营对标">
      <h2 className="text-base font-semibold">国内经营对标</h2>
      {!storeId && <label className="flex items-center gap-2">本店
        <select className={field} value={picked} onChange={e => { setPicked(e.target.value); setChoice(undefined) }}>
          <option value="">请选择国内店铺</option>
          {available.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      </label>}
      {store && platform ? <>
        <label className="flex items-center gap-2">所属平台
          <select className={field} value={platform} onChange={e => setChoice(e.target.value as BenchmarkPlatform)}>
            {platforms.map(p => <option key={p} value={p}>{platformLabels[p]}</option>)}
          </select>
        </label>
        <BenchmarkStorePanel key={`${store.id}/${platform}`} storeId={store.id} platform={platform} />
      </> : <p className="text-gray-600">{storeId ? '所选店铺未授权国内经营平台。' : '选择淘宝、天猫或拼多多店铺后，即可导入同口径对标数据。'}</p>}
    </section>
  )
}

function BenchmarkStorePanel({ storeId, platform }: { storeId: string; platform: BenchmarkPlatform }) {
  const [catalog, setCatalog] = useState<BenchmarkCatalogResponse>()
  const [data, setData] = useState<BenchmarkRecordsResponse>()
  const [error, setError] = useState('')
  const [catalogOpen, setCatalogOpen] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [revision, setRevision] = useState(0)
  const [query, setQuery] = useState({ biz_date: '', peer_source: '', status: '', q: '' })
  const [filters, setFilters] = useState(query)

  useEffect(() => {
    let active = true
    void benchmarkApi.getCatalog({ store_id: storeId, platform, limit: 200 }).then(result => {
      if (active) setCatalog(result)
    }).catch((err: Error) => { if (active) setError(err.message) })
    return () => { active = false }
  }, [storeId, platform])

  useEffect(() => {
    let active = true
    void benchmarkApi.getRecords({ store_id: storeId, platform, ...filters }).then(result => {
      if (active) setData(result)
    }).catch((err: Error) => { if (active) setError(err.message) })
    return () => { active = false }
  }, [storeId, platform, filters, revision])

  async function handleExport(encoding: 'utf-8-sig' | 'gb18030') {
    setExporting(true)
    setError('')
    try {
      const url = benchmarkApi.exportUrl({ store_id: storeId, platform, ...filters, encoding })
      await downloadBenchmarkFile(url, `benchmark-${platform}-${encoding}.csv`)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setExporting(false)
    }
  }

  return <>
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {catalog && <div className="space-y-1 rounded border border-slate-200 bg-slate-50 p-3">
      {catalog.notes.map(note => <p key={note}>{note}</p>)}
      {catalog.has_catalog && <button type="button" className={field} aria-expanded={catalogOpen} onClick={() => setCatalogOpen(!catalogOpen)}>
        {catalogOpen ? '收起指标目录' : `查看 ${catalog.catalog_count} 项指标目录`}
      </button>}
      {catalogOpen && <BenchmarkCatalogDrawer platformLabel={catalog.label} items={catalog.items} overviewCount={catalog.overview_count} trafficCount={catalog.traffic_count} />}
    </div>}
    <BenchmarkImportForm storeId={storeId} platform={platform} onImported={() => { setError(''); setRevision(n => n + 1) }} />
    <form className="flex flex-wrap items-end gap-2" onSubmit={e => { e.preventDefault(); setError(''); setFilters({ ...query }) }}>
      <label className="grid gap-1">对标日期<input className={field} type="date" value={query.biz_date} onChange={e => setQuery({ ...query, biz_date: e.target.value })} /></label>
      <label className="grid gap-1">同行类型
        <select className={field} value={query.peer_source} onChange={e => setQuery({ ...query, peer_source: e.target.value })}>
          <option value="">全部来源</option>
          <option value="peer_avg">同行均值</option>
          <option value="peer_excellent">同行优秀值</option>
          <option value="peer_median">同行中位值</option>
          <option value="industry_avg">行业均值</option>
          <option value="custom_comparable">自定义同口径基准</option>
        </select>
      </label>
      <label className="grid gap-1">状态筛选
        <select className={field} value={query.status} onChange={e => setQuery({ ...query, status: e.target.value })}>
          <option value="">全部状态</option>
          <option value="comparable">可对标</option>
          <option value="zero_denominator">零分母（同行=0）</option>
          <option value="missing_own">本店缺值</option>
          <option value="missing_peer">同行缺值</option>
          <option value="missing_both">双方缺值</option>
        </select>
      </label>
      <label className="grid gap-1">指标搜索<input className={field} value={query.q} onChange={e => setQuery({ ...query, q: e.target.value })} /></label>
      <button className={field} type="submit">查询对标结果</button>
      <button className={field} type="button" disabled={exporting || !data?.records.length} onClick={() => void handleExport('utf-8-sig')}>导出结果 CSV</button>
      <button className={field} type="button" disabled={exporting || !data?.records.length} onClick={() => void handleExport('gb18030')}>导出 GB18030</button>
    </form>
    {data && <BenchmarkResultTable data={data} />}
  </>
}

const displayDiff = (value: number | null, decimals = 2) => value === null ? '—'
  : `${value > 0 ? '+' : ''}${value.toLocaleString('en-US', { useGrouping: false, minimumFractionDigits: decimals, maximumFractionDigits: 6 })}`

function BenchmarkResultTable({ data }: { data: BenchmarkRecordsResponse }) {
  if (!data.records.length) return <p className="text-gray-600">当前筛选范围暂无对标记录。</p>
  const missingTotal = data.summary.missing_own_count + data.summary.missing_peer_count + data.summary.missing_both_count
  return <div className="space-y-2">
    <p>显示 {data.returned} / {data.total} 条（可对标 {data.summary.comparable_count} · 高于同行 {data.summary.above_peer_count} · 低于同行 {data.summary.below_peer_count} · 零分母 {data.summary.zero_denominator_count} · 缺值 {missingTotal}）。绝对差异为本店值减同行基准值，百分比差异为差值除以同行基准值的绝对值。</p>
    {data.truncated && <p>当前仅显示最近记录，可按日期或指标缩小范围。</p>}
    {data.summary.unit_warnings.map(text => <p key={text} className="text-amber-800">{text}</p>)}
    <div className="max-h-[32rem] overflow-auto rounded border border-gray-200 bg-white" role="region" aria-label="同口径经营对标结果" tabIndex={0}>
      <table className="w-full min-w-[50rem] border-separate border-spacing-0 text-left tabular-nums">
        <thead className="sticky top-0 z-10 bg-gray-100"><tr>
          {['指标', '日期', '本店值', '同行基准值', '单位', '绝对差异', '百分比差异', '状态', '导入依据'].map(label => <th className="p-2" scope="col" key={label}>{label}</th>)}
        </tr></thead>
        <tbody>{data.records.map(row => {
          const batch = data.batches.find(item => item.batch_id === row.batch_id)
          const ownText = row.own_value !== null ? (row.own_raw || String(row.own_value)) : (row.own_raw || '—')
          const peerText = row.peer_value !== null ? (row.peer_raw || String(row.peer_value)) : (row.peer_raw || '—')
          return <tr key={row.record_id}>
            <th scope="row" className="sticky left-0 max-w-56 border-t bg-white p-2 font-medium">{row.metric_name}</th>
            <td className="border-t p-2 whitespace-nowrap">{row.biz_date}</td>
            <td className="border-t p-2">{ownText}<small className="block text-gray-600">{row.own_source_label}</small></td>
            <td className="border-t p-2">{peerText}<small className="block text-gray-600">{row.peer_source_label}</small></td>
            <td className="border-t p-2">{row.unit || '—'}</td>
            <td className="border-t p-2">{displayDiff(row.abs_diff)}{row.unit === '%' && row.abs_diff !== null && ' 个百分点'}</td>
            <td className="border-t p-2">{row.pct_diff === null ? '—' : `${displayDiff(row.pct_diff)}%`}</td>
            <td className="border-t p-2">{row.status_label}</td>
            <td className="border-t p-2">{batch?.source_name || row.batch_id}{row.caliber_note && <small className="block text-gray-600">{row.caliber_note}</small>}</td>
          </tr>
        })}</tbody>
      </table>
    </div>
  </div>
}
