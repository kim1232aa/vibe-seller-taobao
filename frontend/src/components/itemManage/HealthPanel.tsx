import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage, itemManageApi, readFile } from './itemManageApi'
import type { HealthCandidate, Plan } from './types'

export function HealthPanel({ storeId, onPlan, disabled }: { storeId: string; onPlan: (plan: Plan) => void; disabled: boolean }) {
  const { t } = useTranslation()
  const id = useId()
  const [report, setReport] = useState<File | null>(null)
  const [previous, setPrevious] = useState<File | null>(null)
  const [date, setDate] = useState('')
  const [previousDate, setPreviousDate] = useState('')
  const [items, setItems] = useState<HealthCandidate[]>([])
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const working = busy || disabled
  const load = async () => {
    if (!report) { setError(t('itemManage.pickReport', '请先选择 scored.json')); return }
    setBusy(true); setError('')
    try {
      if (report.size > 5 * 1024 * 1024 || (previous?.size ?? 0) > 5 * 1024 * 1024) throw new Error(t('itemManage.reportLimit', '体检 JSON 文件不能超过 5 MiB'))
      const result = await itemManageApi.health(storeId, { report: JSON.parse(await readFile(report)), previous_report: previous ? JSON.parse(await readFile(previous)) : null, report_date: date || null, previous_date: previousDate || null })
      setItems(result.items); setSelected([])
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  const preview = async () => {
    setBusy(true); setError('')
    try { onPlan(await itemManageApi.preview(storeId, { operation: 'down', source_scope: 'on_sale', item_ids: selected, options: { item_id_key: 'itemIds' } })) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  return <section className="space-y-3" aria-busy={working}>
    <p className="text-xs text-gray-600">{t('itemManage.healthGuide', '上传体检技能生成的 scored.json。保留“观察”建议，状态异常或已下架商品不可勾选；历史不足只列候选，须人工核对后再生成下架预览。')}</p>
    <div className="grid gap-3 sm:grid-cols-2">
      <label htmlFor={`${id}-current`} className="grid gap-1">{t('itemManage.currentReport', '本次 scored.json')}<input id={`${id}-current`} type="file" accept=".json" disabled={working} onChange={e => { setReport(e.target.files?.[0] ?? null); setItems([]); setSelected([]) }} /></label>
      <label htmlFor={`${id}-previous`} className="grid gap-1">{t('itemManage.previousReport', '上次 scored.json（可选）')}<input id={`${id}-previous`} type="file" accept=".json" disabled={working} onChange={e => { setPrevious(e.target.files?.[0] ?? null); setItems([]); setSelected([]) }} /></label>
      <label htmlFor={`${id}-date`} className="grid gap-1">{t('itemManage.currentDate', '本次报告日期')}<input id={`${id}-date`} type="date" disabled={working} value={date} onChange={e => { setDate(e.target.value); setItems([]); setSelected([]) }} className="rounded border p-1.5" /></label>
      <label htmlFor={`${id}-old-date`} className="grid gap-1">{t('itemManage.previousDate', '上次报告日期')}<input id={`${id}-old-date`} type="date" disabled={working} value={previousDate} onChange={e => { setPreviousDate(e.target.value); setItems([]); setSelected([]) }} className="rounded border p-1.5" /></label>
    </div>
    <button type="button" disabled={working} onClick={() => void load()} className="rounded border px-3 py-1.5 disabled:opacity-50">{t('itemManage.loadHealth', '读取体检结果')}</button>
    <ul className="divide-y rounded border">{items.map(item => <li key={item.item_id} className="p-3"><label className="flex gap-2"><input type="checkbox" disabled={working || !item.selectable} checked={selected.includes(item.item_id)} aria-label={t('itemManage.selectId', '选择 {{id}}', { id: item.item_id })} onChange={e => setSelected(old => e.target.checked ? [...old, item.item_id] : old.filter(i => i !== item.item_id))} /><span>{item.title} <span className="font-mono text-gray-500">{item.item_id}</span></span></label>
      <ul className="ml-6 mt-1 list-disc text-xs text-gray-600">{item.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>
    </li>)}</ul>
    <button type="button" disabled={working || !selected.length} onClick={() => void preview()} className="rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50">{t('itemManage.previewHealth', '预览所选下架')}</button>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
