import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage, itemManageApi, saveFile, uploadFile } from './itemManageApi'
import type { ExcelBody, Plan, Workbook } from './types'

type Column = 'price' | 'stock' | 'title'

export function ExcelPanel({ storeId, available, onPlan, disabled }: { storeId: string; available: boolean; onPlan: (plan: Plan) => void; disabled: boolean }) {
  const { t } = useTranslation()
  const id = useId()
  const [book, setBook] = useState<Workbook | null>(null)
  const [columns, setColumns] = useState<Record<Column, string>>({ price: '', stock: '', title: '' })
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({})
  const [selected, setSelected] = useState<string[]>([])
  const [rules, setRules] = useState({ factor: '', stock: '', prefix: '', suffix: '', find: '', replace: '' })
  const [page, setPage] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const working = disabled || busy || !available
  const labels: Record<Column, string> = { price: t('itemManage.price', '价格'), stock: t('itemManage.stock', '库存'), title: t('itemManage.titleColumn', '标题') }
  const load = async (file?: File) => {
    setBusy(true); setError('')
    try {
      const value = file ? await itemManageApi.inspect(storeId, await uploadFile(file)) : await itemManageApi.export(storeId)
      setBook(value); setColumns(value.columns); setEdits({}); setSelected([]); setPage(0)
      if (value.download) saveFile(value.download)
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  const preview = async () => {
    if (!book) return
    const body: ExcelBody = {
      workbook_id: book.workbook_id, item_ids: selected,
      columns: Object.fromEntries(Object.entries(columns).filter(([, name]) => name)),
      rules: { ...(rules.factor ? { price_factor: rules.factor } : {}), ...(rules.stock !== '' ? { stock_value: Number(rules.stock) } : {}), title_prefix: rules.prefix, title_suffix: rules.suffix, title_find: rules.find, title_replace: rules.replace },
      edits: Object.entries(edits).filter(([, fields]) => Object.keys(fields).length).map(([item_id, fields]) => ({ item_id, fields })),
    }
    setBusy(true); setError('')
    try { onPlan(await itemManageApi.previewExcel(storeId, body)) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  const changed = (itemId: string, header: string, value: string) => {
    setEdits(old => ({ ...old, [itemId]: { ...old[itemId], [header]: value } }))
  }
  const rows = book?.rows.slice(page * 50, page * 50 + 50) ?? []
  return <section className="space-y-3" aria-busy={busy}>
    <p className="text-xs text-gray-600">{t('itemManage.excelGuide', '官方 Excel 通道：从千牛导出 → 上传并按原表头修改 → 预览差异 → 生成导入文件 → 人工确认 → 在千牛批量导入 → 上传结果并回读。手工单元格编辑优先于批量规则。')}</p>
    {!available && <p role="status" className="text-amber-800">{t('itemManage.excelUnavailable', '未安装 openpyxl，此功能不可用')}</p>}
    <div className="flex flex-wrap items-end gap-3">
      <label htmlFor={`${id}-upload`} className="grid gap-1">{t('itemManage.uploadExcel', '上传官方 Excel')}<input id={`${id}-upload`} type="file" accept=".xlsx" disabled={working} onChange={e => { const file = e.target.files?.[0]; if (file) void load(file) }} /></label>
      <button type="button" disabled={working} onClick={() => void load()} className="rounded border px-3 py-1.5 disabled:opacity-50">{t('itemManage.exportExcel', '从千牛导出 Excel')}</button>
    </div>
    {book && <>
      <div className="grid gap-3 sm:grid-cols-3">{(['price', 'stock', 'title'] as const).map(key => <label htmlFor={`${id}-${key}`} key={key} className="grid gap-1">{labels[key]}<select id={`${id}-${key}`} value={columns[key]} disabled={working} className="rounded border p-1.5" onChange={e => { setColumns(old => ({ ...old, [key]: e.target.value })); setEdits({}) }}><option value="">{t('itemManage.noColumn', '不修改此列')}</option>{book.headers.filter(h => h !== book.identity_column).map(h => <option key={h}>{h}</option>)}</select></label>)}</div>
      <fieldset disabled={working} className="rounded border p-3"><legend className="px-1">{t('itemManage.rules', '对勾选商品应用规则')}</legend><div className="grid gap-3 sm:grid-cols-3">
        <label htmlFor={`${id}-factor`} className="grid gap-1">{t('itemManage.priceFactor', '价格乘系数')}<input id={`${id}-factor`} type="number" step="0.01" min="0.01" value={rules.factor} onChange={e => setRules(old => ({ ...old, factor: e.target.value }))} className="rounded border p-1.5" /></label>
        <label htmlFor={`${id}-stock-rule`} className="grid gap-1">{t('itemManage.stockRule', '库存统一设值')}<input id={`${id}-stock-rule`} type="number" min="0" step="1" value={rules.stock} onChange={e => setRules(old => ({ ...old, stock: e.target.value }))} className="rounded border p-1.5" /></label>
        <label htmlFor={`${id}-prefix`} className="grid gap-1">{t('itemManage.titlePrefix', '标题前缀')}<input id={`${id}-prefix`} value={rules.prefix} onChange={e => setRules(old => ({ ...old, prefix: e.target.value }))} className="rounded border p-1.5" /></label>
        <label htmlFor={`${id}-suffix`} className="grid gap-1">{t('itemManage.titleSuffix', '标题后缀')}<input id={`${id}-suffix`} value={rules.suffix} onChange={e => setRules(old => ({ ...old, suffix: e.target.value }))} className="rounded border p-1.5" /></label>
        <label htmlFor={`${id}-find`} className="grid gap-1">{t('itemManage.titleFind', '标题查找')}<input id={`${id}-find`} value={rules.find} onChange={e => setRules(old => ({ ...old, find: e.target.value }))} className="rounded border p-1.5" /></label>
        <label htmlFor={`${id}-replace`} className="grid gap-1">{t('itemManage.titleReplace', '替换为')}<input id={`${id}-replace`} value={rules.replace} onChange={e => setRules(old => ({ ...old, replace: e.target.value }))} className="rounded border p-1.5" /></label>
      </div></fieldset>
      <div className="flex flex-wrap gap-2"><button type="button" disabled={working} onClick={() => setSelected(book.rows.map(r => r.item_id))} className="rounded border px-2 py-1 disabled:opacity-50">{t('itemManage.selectAll', '选中导出全部商品')}</button><button type="button" disabled={working} onClick={() => setSelected([])} className="rounded border px-2 py-1">{t('itemManage.clearSelection', '清空选择')}</button><span className="self-center text-xs">{t('itemManage.selectedCount', '已选 {{count}} 件', { count: selected.length })}</span></div>
      <div className="overflow-x-auto rounded border"><table className="w-full text-left text-xs"><caption className="sr-only">{t('itemManage.excelTable', '官方 Excel 可编辑商品表')}</caption><thead className="bg-gray-50"><tr><th className="p-2">{t('itemManage.select', '选择')}</th><th>{book.identity_column}</th>{(['title', 'price', 'stock'] as const).filter(k => columns[k]).map(k => <th key={k}>{columns[k]}</th>)}</tr></thead><tbody>{rows.map(row => <tr key={row.item_id} className="border-t"><td className="p-2"><input type="checkbox" disabled={working} checked={selected.includes(row.item_id)} aria-label={t('itemManage.selectId', '选择 {{id}}', { id: row.item_id })} onChange={e => setSelected(old => e.target.checked ? [...old, row.item_id] : old.filter(i => i !== row.item_id))} /></td><td className="font-mono">{row.item_id}</td>{(['title', 'price', 'stock'] as const).filter(k => columns[k]).map(k => <td key={k} className="p-1"><input disabled={working} aria-label={t('itemManage.cell', '{{id}} {{column}}', { id: row.item_id, column: columns[k] })} value={edits[row.item_id]?.[columns[k]] ?? String(row.cells[columns[k]] ?? '')} onChange={e => changed(row.item_id, columns[k], e.target.value)} className={`rounded border p-1.5 ${k === 'title' ? 'w-56' : 'w-24'}`} /></td>)}</tr>)}</tbody></table></div>
      <div className="flex flex-wrap items-center gap-3"><button type="button" disabled={working || page === 0} onClick={() => setPage(old => old - 1)} className="rounded border px-2 py-1 disabled:opacity-50">{t('itemManage.previousPage', '上一页')}</button><span>{page + 1} / {Math.max(1, Math.ceil(book.rows.length / 50))}</span><button type="button" disabled={working || (page + 1) * 50 >= book.rows.length} onClick={() => setPage(old => old + 1)} className="rounded border px-2 py-1 disabled:opacity-50">{t('itemManage.nextPage', '下一页')}</button><button type="button" disabled={working} onClick={() => void preview()} className="rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50">{t('itemManage.previewExcel', '预览 Excel 差异')}</button></div>
      {book.warnings.map((warning, index) => <p key={index} className="text-xs text-amber-800">{warning}</p>)}
    </>}
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
