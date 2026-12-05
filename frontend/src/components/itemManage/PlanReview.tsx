import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { itemManageApi, saveFile, uploadFile, errorMessage } from './itemManageApi'
import type { Plan } from './types'
import { useItemManageLabels } from './labels'

export function PlanReview({ storeId, plan, onPlan, onBusy }: { storeId: string; plan: Plan; onPlan: (plan: Plan) => void; onBusy: (busy: boolean) => void }) {
  const { t } = useTranslation()
  const id = useId()
  const labels = useItemManageLabels()
  const [confirmation, setConfirmation] = useState('')
  const [busy, setBusy] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const [error, setError] = useState('')
  const act = async (action: 'execute' | 'refresh' | 'file' | 'results' | 'readback', file?: File) => {
    if (busy) return
    setBusy(true); onBusy(true); setError('')
    try {
      if (action === 'file') saveFile(await itemManageApi.file(storeId, plan.id))
      else {
        const result = action === 'execute' ? await itemManageApi.execute(storeId, plan, confirmation)
          : action === 'readback' ? await itemManageApi.readback(storeId, plan.id)
            : action === 'results' && file ? await itemManageApi.importResults(storeId, plan.id, await uploadFile(file))
            : await itemManageApi.plan(storeId, plan.id)
        onPlan(result)
        if (action === 'refresh') setUncertain(false)
      }
    } catch (e) {
      if (action === 'execute') setUncertain(true)
      setError(action === 'execute' ? t('itemManage.unknownExecution', '执行响应不明，请只读刷新状态并核对店铺，勿重复提交。') : errorMessage(e))
    } finally { setBusy(false); onBusy(false) }
  }
  return <section className="mt-5 space-y-3 rounded-lg border border-indigo-200 bg-indigo-50/30 p-4" aria-busy={busy}>
    <h3 className="font-medium">{t('itemManage.frozenPreview', '已冻结的操作预览与逐件结果')}</h3>
    <p className="text-xs text-gray-600">{t('itemManage.planId', '预览编号')} <span className="font-mono">{plan.id}</span> · {(labels.state[plan.state] ?? labels.unknown)}</p>
    <div className="max-h-80 overflow-auto rounded border bg-white"><table className="w-full text-left text-xs"><caption className="sr-only">{t('itemManage.diffTable', '逐件预览与回读')}</caption><thead className="sticky top-0 bg-gray-50"><tr><th className="p-2">{t('itemManage.item', '商品')}</th><th>{t('itemManage.diff', '变化')}</th><th>{t('itemManage.result', '结果')}</th></tr></thead><tbody>{plan.rows.map(row => <tr key={row.item_id} className="border-t"><td className="p-2"><div>{row.before?.title}</div><div className="font-mono">{row.item_id}</div>{row.before && <div className="mt-1 text-gray-500">{t('itemManage.price', '价格')} {row.before.price ?? '—'} · {t('itemManage.stock', '库存')} {row.before.stock ?? '—'}</div>}</td><td className="p-2">{row.changes ? Object.entries(row.changes).map(([key, change]) => <div key={key}>{key}: {String(change.before ?? '—')} → {String(change.after ?? '—')}</div>) : <span>{row.before && (labels.scope[row.before.scope] ?? labels.unknown)} → {row.target_scope && (labels.scope[row.target_scope] ?? labels.unknown)}</span>}</td><td className="p-2"><div>{(labels.result[row.status] ?? labels.unknown)}</div><div className="text-gray-600">{row.message}</div>{row.after && <div className="mt-1 text-gray-500">{row.after.title} · {row.after.price ?? '—'} · {row.after.stock ?? '—'} · {(labels.scope[row.after.scope] ?? labels.unknown)}</div>}</td></tr>)}</tbody></table></div>
    {plan.warnings.map((warning, index) => <p key={index} className="text-xs text-amber-800">{warning}</p>)}
    {plan.unexpected_result_ids && plan.unexpected_result_ids.length > 0 && <p role="alert" className="text-rose-700">{t('itemManage.extraResultIds', '官方结果含预览外商品，请人工核对：')} {plan.unexpected_result_ids.join(', ')}</p>}
    {plan.kind === 'excel' && <>
      <button type="button" disabled={busy} onClick={() => void act('file')} className="rounded border bg-white px-3 py-1.5 disabled:opacity-50">{t('itemManage.generateImport', '生成并下载导入文件')}</button>
      <ol className="ml-5 list-decimal space-y-1 text-xs text-gray-600">{plan.steps?.map((step, index) => <li key={index}>{step}</li>)}</ol>
    </>}
    {plan.state === 'preview' && <div className="space-y-2 rounded border border-amber-200 bg-amber-50 p-3">
      <p>{t('itemManage.confirmHint', '核对全部商品后输入下列文字。确认仅适用于这份预览；有效期 15 分钟。')}</p>
      <p className="font-mono font-medium">{plan.confirmation}</p>
      <label htmlFor={`${id}-confirm`} className="block">{t('itemManage.typeConfirmation', '输入确认文字')}</label>
      <input id={`${id}-confirm`} autoComplete="off" value={confirmation} onChange={e => setConfirmation(e.target.value)} disabled={busy || uncertain} className="w-full rounded border bg-white p-2" />
      <button type="button" disabled={busy || uncertain || confirmation !== plan.confirmation} onClick={() => void act('execute')} className="rounded bg-rose-700 px-3 py-1.5 text-white disabled:opacity-50">{plan.kind === 'excel' ? t('itemManage.confirmImport', '人工确认，按指引官方导入') : t('itemManage.confirmExecute', '人工确认并执行')}</button>
    </div>}
    {plan.kind === 'excel' && ['awaiting_import', 'needs_review', 'completed'].includes(plan.state) && <label className="grid gap-1" htmlFor={`${id}-result-file`}>{t('itemManage.uploadResults', '上传官方导入结果 Excel')}<input id={`${id}-result-file`} type="file" accept=".xlsx" disabled={busy} onChange={e => { const file = e.target.files?.[0]; if (file) void act('results', file) }} /></label>}
    {plan.kind === 'action' && !['preview', 'blocked'].includes(plan.state) && <button type="button" disabled={busy} onClick={() => void act('readback')} className="mr-2 rounded border bg-white px-3 py-1.5 disabled:opacity-50">{t('itemManage.readbackAgain', '只读回读商品结果')}</button>}
    <button type="button" disabled={busy} onClick={() => void act('refresh')} className="rounded border bg-white px-3 py-1.5 disabled:opacity-50">{t('itemManage.refreshStatus', '只读刷新状态')}</button>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
