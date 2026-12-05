import { useState } from 'react'
import { benchmarkApi } from './benchmarkApi'
import type { BenchmarkImportResult, BenchmarkInspectResult, BenchmarkPeerSource, BenchmarkPlatform, ColumnMappingSuggestion, WidePairMapping } from './benchmarkTypes'

const field = 'rounded border border-gray-300 bg-white px-2 py-1.5 disabled:opacity-50'
const sources: Record<BenchmarkPeerSource, string> = {
  peer_avg: '同行均值', peer_excellent: '同行优秀值', peer_median: '同行中位值',
  industry_avg: '行业均值', custom_comparable: '自定义同口径基准',
}
const emptyPair: WidePairMapping = { metric_name: '', own_column: '', peer_column: '', peer_source: 'custom_comparable', unit: '' }

function toBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('读取 CSV 文件失败。'))
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1] ?? '')
    reader.readAsDataURL(file)
  })
}

export function BenchmarkImportForm({ storeId, platform, onImported }: { storeId: string; platform: BenchmarkPlatform; onImported: () => void }) {
  const [file, setFile] = useState<File>()
  const [text, setText] = useState('')
  const [input, setInput] = useState<{ csv_text?: string; csv_base64?: string }>()
  const [inspection, setInspection] = useState<BenchmarkInspectResult>()
  const [mapping, setMapping] = useState<ColumnMappingSuggestion>()
  const [fallback, setFallback] = useState<BenchmarkPeerSource>('custom_comparable')
  const [unit, setUnit] = useState('')
  const [sourceName, setSourceName] = useState('')
  const [note, setNote] = useState('')
  const [overwrite, setOverwrite] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<BenchmarkImportResult>()

  async function inspect(layout?: 'long' | 'wide') {
    setBusy(true)
    setError('')
    setResult(undefined)
    setInspection(undefined)
    try {
      if (!layout && file && file.size > 4 * 1024 * 1024) throw new Error('CSV 文件超过 4 MiB。')
      const payload = layout ? { csv_text: await benchmarkApi.fetchSampleCsvText(platform, layout) }
        : file ? { csv_base64: await toBase64(file) } : { csv_text: text }
      const response = await benchmarkApi.inspectCsv({ platform, ...payload })
      setInput(payload)
      setInspection(response)
      setMapping(response.suggested_mapping)
      setSourceName(layout ? `虚构样例-${layout}.csv` : file?.name ?? '')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const pairs = mapping?.pairs ?? []
  const sameColumn = mapping?.layout === 'wide'
    ? pairs.some(pair => pair.own_column && pair.own_column === pair.peer_column)
    : Boolean(mapping?.own_value_column && mapping.own_value_column === mapping.peer_value_column)
  const ready = Boolean(mapping?.date_column && (mapping.layout === 'wide'
    ? pairs.length && pairs.every(pair => pair.metric_name.trim() && pair.own_column && pair.peer_column)
    : (mapping.metric_column || mapping.metric_id_column) && mapping.own_value_column && mapping.peer_value_column))

  async function save() {
    if (!input || !mapping || !ready || sameColumn || busy) return
    setBusy(true)
    setError('')
    setResult(undefined)
    try {
      const receipt = await benchmarkApi.importData({
        store_id: storeId, platform, layout: mapping.layout, ...input,
        column_mapping: { ...mapping }, default_peer_source: fallback, default_unit: unit,
        on_duplicate: overwrite ? 'overwrite' : 'skip', source_name: sourceName, caliber_note: note,
      })
      setResult(receipt)
      onImported()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const update = (patch: Partial<ColumnMappingSuggestion>) => setMapping(current => current && ({ ...current, ...patch }))
  const column = (label: string, value: string | undefined, onChange: (value: string) => void) => (
    <label className="grid gap-1">{label}
      <select className={field} value={value ?? ''} onChange={e => onChange(e.target.value)}>
        <option value="">请选择</option>
        {inspection?.headers.map(header => <option key={header}>{header}</option>)}
      </select>
    </label>
  )
  const source = (label: string, value: BenchmarkPeerSource, onChange: (value: BenchmarkPeerSource) => void) => (
    <label className="grid gap-1">{label}
      <select className={field} value={value} onChange={e => onChange(e.target.value as BenchmarkPeerSource)}>
        {Object.entries(sources).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
    </label>
  )

  return <div className="space-y-2 rounded border border-gray-200 bg-white p-3">
    <h3 className="font-semibold">导入已授权的对标数据</h3>
    <p>先为当前店铺整理同一天、同一指标、同单位的数据。长表每行一项指标，宽表按指标选择一对本店列与同行列。首行应为表头。CSV 支持 UTF-8 和 GB18030。</p>
    <p>同行基准请使用已授权导出或商家提供的数值。注明参考报表、同行范围或计算口径，样例数字仅用于演示。</p>
    <fieldset disabled={busy} className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <label className="grid gap-1">选择 CSV<input className={field} type="file" accept=".csv,.tsv,text/csv" onChange={e => { setFile(e.target.files?.[0]); setInspection(undefined) }} /></label>
        <button type="button" className={field} onClick={() => void inspect('long')}>载入样例 CSV（长表）</button>
        <button type="button" className={field} onClick={() => void inspect('wide')}>载入样例 CSV（宽表）</button>
        <a className={field} href={benchmarkApi.sampleCsvUrl(platform, 'long')}>下载长表样例</a>
        <a className={field} href={benchmarkApi.sampleCsvUrl(platform, 'wide')}>下载宽表样例</a>
      </div>
      {!file && <label className="grid gap-1">粘贴 CSV（可选）<textarea className={field} rows={3} value={text} onChange={e => { setText(e.target.value); setInspection(undefined) }} /></label>}
      <button type="button" className={field} disabled={!file && !text.trim()} onClick={() => void inspect()}>读取 CSV 表头</button>
      {inspection && mapping && <div className="space-y-2 border-t pt-2">
        <p>读到 {inspection.row_count} 行。核对下面的列映射与原表一致。</p>
        <div className="grid gap-2 sm:grid-cols-3">
          <label className="grid gap-1">表格布局<select className={field} value={mapping.layout} onChange={e => update({ layout: e.target.value as 'long' | 'wide' })}><option value="long">长表</option><option value="wide">宽表</option></select></label>
          {column('日期列', mapping.date_column, date_column => update({ date_column }))}
          {column('平台列（可选）', mapping.platform_column, platform_column => update({ platform_column }))}
          {mapping.layout === 'long' && <>
            {column('指标名称列', mapping.metric_column, metric_column => update({ metric_column }))}
            {platform !== 'pdd' && column('目录指标 ID 列（可选）', mapping.metric_id_column, metric_id_column => update({ metric_id_column }))}
            {column('本店值列', mapping.own_value_column, own_value_column => update({ own_value_column }))}
            {column('同行基准值列', mapping.peer_value_column, peer_value_column => update({ peer_value_column }))}
            {column('同行类型列（可选）', mapping.peer_source_column, peer_source_column => update({ peer_source_column }))}
            {column('单位列（可选）', mapping.unit_column, unit_column => update({ unit_column }))}
            {source('未填同行类型时使用', fallback, setFallback)}
          </>}
          {column('口径说明列（可选）', mapping.note_column, note_column => update({ note_column }))}
          <label className="grid gap-1">未填单位时使用<input className={field} placeholder="如 元、人、%" value={unit} onChange={e => setUnit(e.target.value)} /></label>
          <label className="grid gap-1">数据来源名称<input className={field} value={sourceName} onChange={e => setSourceName(e.target.value)} /></label>
          <label className="grid gap-1">口径说明<input className={field} placeholder="如 类目、日期、平台报表名称" value={note} onChange={e => setNote(e.target.value)} /></label>
        </div>
        {mapping.layout === 'wide' && <>
          {pairs.map((pair, index) => {
            const change = (patch: Partial<WidePairMapping>) => update({ pairs: pairs.map((item, pos) => pos === index ? { ...item, ...patch } : item) })
            return <fieldset key={index} className="grid gap-2 rounded border p-2 sm:grid-cols-3">
              <legend>指标列组 {index + 1}</legend>
              <label className="grid gap-1">指标名称<input className={field} value={pair.metric_name} onChange={e => change({ metric_name: e.target.value })} /></label>
              {column('本店值列', pair.own_column, own_column => change({ own_column }))}
              {column('同行基准值列', pair.peer_column, peer_column => change({ peer_column }))}
              {source('同行基准类型', pair.peer_source, peer_source => change({ peer_source }))}
              <label className="grid gap-1">本组单位<input className={field} value={pair.unit} onChange={e => change({ unit: e.target.value })} /></label>
              <button type="button" className={field} onClick={() => update({ pairs: pairs.filter((_, pos) => index !== pos) })}>移除此组</button>
            </fieldset>
          })}
          <button type="button" className={field} onClick={() => update({ pairs: [...pairs, emptyPair] })}>添加一组指标列</button>
        </>}
        {sameColumn && <p role="alert" className="text-red-700">本店值与同行基准值需要不同的列。禁止将本店指标冒作同行基准。</p>}
        <label className="flex items-center gap-2"><input type="checkbox" checked={overwrite} onChange={e => setOverwrite(e.target.checked)} />覆盖同日期、同指标、同类型的现有记录</label>
        <button type="button" className="rounded bg-slate-800 px-3 py-2 text-white disabled:opacity-50" disabled={!ready || sameColumn} onClick={() => void save()}>确认映射并导入分析</button>
      </div>}
    </fieldset>
    {busy && <p role="status">正在处理 CSV…</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {result && <div role="status" className="space-y-1 rounded bg-slate-50 p-2">
      <p>新增 {result.imported} 条 · 更新 {result.updated} 条 · 完全重复 {result.unchanged_duplicates} 条 · 冲突 {result.conflicts.length} 条 · 拒绝 {result.rejected.length} 条</p>
      {result.warnings.map(warn => <p key={warn}>{warn}</p>)}
      {result.rejected.slice(0, 10).map((row, i) => <p key={i}>数据行 {row.index} {row.metric}，{row.reason}</p>)}
      {result.conflicts.slice(0, 10).map((row, i) => <p key={i}>{row.biz_date} {row.metric_name}，{row.reason}</p>)}
    </div>}
  </div>
}
