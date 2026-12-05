import { useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { materialCenterApi, type MaterialPreset, type MaterialPresetEdit } from '../../materialCenterApi'
import { MaterialPresetBatchModal } from './MaterialPresetBatchModal'
import { formatMcError } from './materialWorkbenchHelpers'

interface Props {
  loadError: string
  storeId: string
  presets: MaterialPreset[]
  selectedId: string
  afterMutation: (presets: MaterialPreset[], replace: boolean) => Promise<boolean>
  onRemoved: () => void
  onBusy: (busy: boolean) => void
}

export function MaterialPresetEditor({ storeId, presets, selectedId, afterMutation, onRemoved, onBusy, loadError }: Props) {
  const { t } = useTranslation()
  const id = useId()
  const input = useRef<HTMLTextAreaElement>(null)
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [batchOpen, setBatchOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ error: boolean; refreshFailed?: boolean; text: string } | null>(null)
  const selected = presets.find(p => p.slot_id === selectedId)
  const changed = presets.filter(p => drafts[p.slot_id] !== undefined && drafts[p.slot_id] !== p.template)
  const edit = (preset: MaterialPreset): MaterialPresetEdit => ({ slot_id: preset.slot_id, kind: preset.kind, template: (drafts[preset.slot_id] ?? preset.template).trim() })
  const act = async (action: 'save' | 'saveAll' | 'reset' | 'resetAll') => {
    if (!selected || busy) return
    const targets = action === 'saveAll' ? changed : [selected]
    if (action === 'save' || action === 'saveAll') {
      const blank = targets.find(p => !edit(p).template)
      if (blank) {
        setNotice({ error: true, text: t('materialCenter.editor.empty', '「{{title}}」的模板不能为空。', { title: blank.title }) })
        if (blank === selected) input.current?.focus()
        return
      }
    } else {
      const confirm = action === 'resetAll'
        ? t('materialCenter.editor.confirmAll', '确定将所有店铺共用的全部预设恢复出厂？所有自定义覆盖和本页未保存的修改都会丢失，不能撤销。')
        : t('materialCenter.editor.confirmOne', '确定恢复「{{title}}」的出厂模板？这会移除所有店铺共用的这条修改，不能撤销。', { title: selected.title })
      if (!window.confirm(confirm)) return
    }
    setBusy(true)
    onBusy(true)
    setNotice(null)
    try {
      const rows = action === 'save' ? [(await materialCenterApi.savePreset(storeId, edit(selected))).preset]
        : action === 'saveAll' ? (await materialCenterApi.savePresets(storeId, targets.map(edit))).presets
        : (await materialCenterApi.resetPresets(storeId, action === 'resetAll' ? 'all' : selectedId)).presets
      setDrafts(prev => {
        if (action === 'resetAll') return {}
        const next = { ...prev }
        for (const p of targets) delete next[p.slot_id]
        return next
      })
      const refreshed = await afterMutation(rows, action !== 'save')
      setNotice({ error: !refreshed, refreshFailed: !refreshed, text: !refreshed
        ? t('materialCenter.editor.refreshFailed', '服务器已接受修改，但重新读取列表失败。请刷新预设，无需再次保存。')
        : action === 'save' || action === 'saveAll' ? t('materialCenter.editor.saved', '模板已保存。') : t('materialCenter.editor.restored', '已恢复出厂模板。') })
      if (action !== 'save' && !rows.some(p => p.slot_id === selectedId)) onRemoved()
    } catch (err) {
      setNotice({ error: true, text: formatMcError(err) })
    } finally {
      setBusy(false)
      onBusy(false)
    }
  }
  const button = 'px-2.5 py-1 rounded border bg-white hover:bg-gray-50 disabled:opacity-50'
  return (
    <>
      <details className="mt-2 rounded border border-indigo-100 bg-white p-2.5 text-xs">
        <summary className="cursor-pointer font-medium text-indigo-800">{t('materialCenter.editor.open', '编辑预设模板')}</summary>
        <div className="my-2 flex flex-wrap items-center justify-between gap-2">
          <p className="text-gray-600">{t('materialCenter.editor.scope', '模板由所有店铺共用。花括号里的变量会在生成时替换；切换预设不会丢失本页草稿。')}</p>
          <button
            type="button"
            data-testid="mc-preset-batch-open-btn"
            disabled={busy}
            onClick={() => setBatchOpen(true)}
            className="shrink-0 rounded border border-indigo-300 bg-indigo-50 px-2.5 py-1 font-medium text-indigo-800 hover:bg-indigo-100 disabled:opacity-50"
          >
            {t('materialPreset.openBatchModal', '批量管理')}
          </button>
        </div>
        {selected ? <>
          <label htmlFor={id} className="block font-medium text-gray-700">{t('materialCenter.editor.template', '模板全文')}</label>
          <textarea ref={input} id={id} rows={6} disabled={busy} value={drafts[selectedId] ?? selected.template}
            onChange={e => { const value = e.target.value; setDrafts(prev => ({ ...prev, [selectedId]: value })); setNotice(null) }}
            className="my-1.5 w-full resize-y rounded border border-gray-300 px-2 py-1.5" />
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={busy || !changed.includes(selected)} onClick={() => void act('save')} className="rounded bg-indigo-600 px-2.5 py-1 text-white disabled:opacity-50">{t('materialCenter.editor.save', '保存模板')}</button>
            {changed.length > 1 && <button type="button" disabled={busy} onClick={() => void act('saveAll')} className={button}>{t('materialCenter.editor.saveAll', '保存全部修改（{{count}} 条）', { count: changed.length })}</button>}
            <button type="button" disabled={busy} onClick={() => void act('reset')} className={button}>{t('materialCenter.editor.reset', '恢复当前预设')}</button>
            <button type="button" disabled={busy} onClick={() => void act('resetAll')} className={`${button} text-rose-700`}>{t('materialCenter.editor.resetAll', '全部恢复出厂')}</button>
          </div>
        </> : <p className="text-gray-600">{t('materialCenter.editor.pick', '请先在上方选择要编辑的构图预设。')}</p>}
        {notice && (!notice.refreshFailed || loadError) && <p role={notice.error ? 'alert' : 'status'} className={`mt-2 ${notice.error ? 'text-rose-700' : 'text-emerald-700'}`}>{notice.text}</p>}
      </details>
      {batchOpen && (
        <MaterialPresetBatchModal
          storeId={storeId}
          presets={presets}
          selectedId={selectedId}
          loadError={loadError}
          initialDrafts={drafts}
          afterMutation={afterMutation}
          onRemoved={onRemoved}
          onBusy={onBusy}
          onClearParentDrafts={slotIds => {
            setDrafts(prev => {
              if (slotIds === 'all') return {}
              const next = { ...prev }
              for (const sid of slotIds) delete next[sid]
              return next
            })
          }}
          onClose={() => setBatchOpen(false)}
        />
      )}
    </>
  )
}
