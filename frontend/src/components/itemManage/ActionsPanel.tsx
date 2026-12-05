import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage, itemManageApi } from './itemManageApi'
import type { ActionBody, ItemSnapshot, Operation, Plan, Scope } from './types'

export function ActionsPanel({ storeId, onPlan, disabled }: { storeId: string; onPlan: (plan: Plan) => void; disabled: boolean }) {
  const { t } = useTranslation()
  const id = useId()
  const [scope, setScope] = useState<Scope>('on_sale')
  const [items, setItems] = useState<ItemSnapshot[]>([])
  const [selected, setSelected] = useState<string[]>([])
  const [manualIds, setManualIds] = useState('')
  const [itemKey, setItemKey] = useState<'itemIds' | 'auctionids'>('itemIds')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const working = disabled || busy
  const load = async () => {
    setBusy(true); setError('')
    try { setItems((await itemManageApi.items(storeId, scope)).items); setSelected([]) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  const preview = async (operation: Operation) => {
    const ids = [...new Set([...selected, ...manualIds.split(/[\s,，;；]+/).filter(Boolean)])]
    if (!ids.length) { setError(t('itemManage.selectItems', '请先勾选商品或填写商品 ID')); return }
    const body: ActionBody = { operation, item_ids: ids, source_scope: scope, options: { item_id_key: itemKey } }
    setBusy(true); setError('')
    try { onPlan(await itemManageApi.preview(storeId, body)) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }
  return <section className="space-y-3" aria-busy={working}>
    <div className="flex flex-wrap items-end gap-3">
      <label className="grid gap-1" htmlFor={`${id}-scope`}>{t('itemManage.scope', '商品列表')}
        <select id={`${id}-scope`} value={scope} disabled={working} onChange={e => { setScope(e.target.value as Scope); setItems([]); setSelected([]) }} className="rounded border px-2 py-1.5">
          <option value="on_sale">{t('itemManage.onSale', '出售中')}</option>
          <option value="inventory">{t('itemManage.inventory', '仓库中')}</option>
          <option value="recycle">{t('itemManage.recycle', '回收站')}</option>
        </select>
      </label>
      <button type="button" disabled={working} onClick={() => void load()} className="rounded border px-3 py-1.5 disabled:opacity-50">{t('itemManage.loadItems', '读取商品')}</button>
    </div>
    <p className="text-xs text-gray-600">{t('itemManage.loadedOnly', '每次新开店铺标签页，读取所选列表首页；可直接填商品 ID 精确查询。每批最多 50 件。')}</p>
    <div className="overflow-x-auto rounded border">
      <table className="w-full text-left text-xs"><caption className="sr-only">{t('itemManage.itemTable', '商品清单')}</caption>
        <thead className="bg-gray-50"><tr><th className="p-2">{t('itemManage.select', '选择')}</th><th>{t('itemManage.item', '商品')}</th><th>{t('itemManage.price', '价格')}</th><th>{t('itemManage.stock', '库存')}</th></tr></thead>
        <tbody>{items.map(item => <tr key={item.item_id} className="border-t"><td className="p-2"><input type="checkbox" disabled={working} aria-label={t('itemManage.selectId', '选择 {{id}}', { id: item.item_id })} checked={selected.includes(item.item_id)} onChange={e => setSelected(old => e.target.checked ? [...old, item.item_id] : old.filter(i => i !== item.item_id))} /></td><td><div>{item.title}</div><div className="text-gray-500">{item.item_id}</div></td><td>{item.price ?? '—'}</td><td>{item.stock ?? '—'}</td></tr>)}</tbody>
      </table>
    </div>
    <label htmlFor={`${id}-ids`} className="block">{t('itemManage.manualIds', '商品 ID（可选）')}</label>
    <textarea id={`${id}-ids`} rows={2} className="w-full rounded border p-2 font-mono text-xs" value={manualIds} onChange={e => setManualIds(e.target.value)} disabled={working} />
    <div className="flex flex-wrap gap-2">
      {scope === 'on_sale' && <button type="button" disabled={working} className="rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50" onClick={() => void preview('down')}>{t('itemManage.previewDown', '预览下架')}</button>}
      {scope === 'inventory' && <button type="button" disabled={working} className="rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50" onClick={() => void preview('up')}>{t('itemManage.previewUp', '预览上架')}</button>}
      {scope !== 'recycle' && <button type="button" disabled={working} className="rounded border border-rose-200 px-3 py-1.5 text-rose-700 disabled:opacity-50" onClick={() => void preview('delete')}>{t('itemManage.previewDelete', '预览删除')}</button>}
      {scope === 'recycle' && <button type="button" disabled={working} className="rounded border px-3 py-1.5 disabled:opacity-50" onClick={() => void preview('restore')}>{t('itemManage.previewRestore', '预览恢复到仓库')}</button>}
    </div>
    <details className="text-xs text-gray-600"><summary>{t('itemManage.unverified', '未验证的接口兼容参数')}</summary>
      <label htmlFor={`${id}-key`}>{t('itemManage.idKey', 'itemId 数组键名（未验证，页面路线不发送）')}</label>
      <select id={`${id}-key`} value={itemKey} disabled={working} onChange={e => setItemKey(e.target.value as typeof itemKey)} className="ml-2 rounded border p-1"><option>itemIds</option><option>auctionids</option></select>
    </details>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
