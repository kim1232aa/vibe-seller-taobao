import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  materialCenterApi,
  type MaterialPreset,
  type MaterialPresetEdit,
} from '../../materialCenterApi'
import { formatMcError } from './materialWorkbenchHelpers'
import {
  TEMPLATE_VARIABLE_HINTS,
  computeFindReplaceTargets,
  countPresetsByKind,
  filterPresets,
  resolveDraftTemplate,
  summarizePresetTemplate,
  type PresetKindFilter,
} from './materialPresetBatchHelpers'

export interface MaterialPresetBatchModalProps {
  storeId: string
  presets: MaterialPreset[]
  selectedId: string
  loadError: string
  initialDrafts?: Record<string, string>
  afterMutation: (presets: MaterialPreset[], replace: boolean) => Promise<boolean>
  onRemoved: () => void
  onBusy: (busy: boolean) => void
  onClearParentDrafts?: (slotIds: string[] | 'all') => void
  onClose: () => void
}

interface NoticeState {
  error: boolean
  refreshFailed?: boolean
  text: string
}

export function MaterialPresetBatchModal({
  storeId,
  presets,
  selectedId,
  loadError,
  initialDrafts,
  afterMutation,
  onRemoved,
  onBusy,
  onClearParentDrafts,
  onClose,
}: MaterialPresetBatchModalProps) {
  const { t } = useTranslation()
  const titleId = useId()
  const dialogRef = useRef<HTMLDialogElement | null>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  const [drafts, setDrafts] = useState<Record<string, string>>(() => ({ ...(initialDrafts ?? {}) }))
  const [filterKind, setFilterKind] = useState<PresetKindFilter>('all')
  const [keyword, setKeyword] = useState('')
  const [findText, setFindText] = useState('')
  const [replaceText, setReplaceText] = useState('')
  const [confirmingReplace, setConfirmingReplace] = useState(false)
  const [confirmResetAll, setConfirmResetAll] = useState(false)
  const [busy, setBusy] = useState(false)
  const [busyTag, setBusyTag] = useState<string | null>(null)
  const [notice, setNotice] = useState<NoticeState | null>(null)
  const busyRef = useRef(busy)
  busyRef.current = busy

  useEffect(() => {
    const dlg = dialogRef.current
    if (!dlg) return
    if (typeof dlg.showModal === 'function') {
      if (!dlg.open) dlg.showModal()
    } else {
      dlg.setAttribute('open', '')
    }
    const handleCancel = (e: Event) => {
      if (busyRef.current) e.preventDefault()
    }
    const handleClose = () => {
      dlg.returnValue = ''
      onCloseRef.current()
    }
    dlg.addEventListener('cancel', handleCancel)
    dlg.addEventListener('close', handleClose)
    return () => {
      dlg.removeEventListener('cancel', handleCancel)
      dlg.removeEventListener('close', handleClose)
    }
  }, [])

  const closeSafely = () => {
    if (busy) return
    const dlg = dialogRef.current
    if (dlg && typeof dlg.close === 'function' && dlg.open) {
      dlg.close()
    } else {
      onCloseRef.current()
    }
  }

  const kindCounts = useMemo(() => countPresetsByKind(presets), [presets])
  const filteredSlots = useMemo(
    () => filterPresets(presets, drafts, filterKind, keyword),
    [presets, drafts, filterKind, keyword],
  )
  const changedSlots = useMemo(
    () => presets.filter(p => drafts[p.slot_id] !== undefined && drafts[p.slot_id] !== p.template),
    [presets, drafts],
  )
  const replaceTargets = useMemo(
    () => computeFindReplaceTargets(filteredSlots, drafts, findText, replaceText),
    [filteredSlots, drafts, findText, replaceText],
  )
  const matchedSlotIds = useMemo(
    () => new Set(replaceTargets.map(target => target.preset.slot_id)),
    [replaceTargets],
  )
  const totalOccurrences = useMemo(
    () => replaceTargets.reduce((sum, item) => sum + item.occurrences, 0),
    [replaceTargets],
  )

  const clearDraftSlots = (slotIds: string[] | 'all') => {
    setDrafts(prev => {
      if (slotIds === 'all') return {}
      const next = { ...prev }
      for (const sid of slotIds) delete next[sid]
      return next
    })
    onClearParentDrafts?.(slotIds)
  }

  const runMutation = async (
    tag: string,
    fn: () => Promise<{ rows: MaterialPreset[]; replace: boolean; clearIds: string[] | 'all'; successText: string }>,
  ) => {
    setBusy(true)
    setBusyTag(tag)
    onBusy(true)
    setNotice(null)
    try {
      const { rows, replace, clearIds, successText } = await fn()
      clearDraftSlots(clearIds)
      const refreshed = await afterMutation(rows, replace)
      setNotice({
        error: !refreshed,
        refreshFailed: !refreshed,
        text: refreshed
          ? successText
          : t('materialPreset.refreshFailed', '服务器已接受修改，但重新读取列表失败。请刷新预设，无需再次保存。'),
      })
      if (replace && selectedId && !rows.some(p => p.slot_id === selectedId)) {
        onRemoved()
      }
      return true
    } catch (err) {
      setNotice({ error: true, text: formatMcError(err) })
      return false
    } finally {
      setBusy(false)
      setBusyTag(null)
      onBusy(false)
    }
  }

  const toEdit = (preset: MaterialPreset, rawTemplate?: string): MaterialPresetEdit => ({
    slot_id: preset.slot_id,
    kind: preset.kind,
    template: (rawTemplate ?? resolveDraftTemplate(preset, drafts)).trim(),
  })

  const handleSaveOne = async (preset: MaterialPreset) => {
    if (busy) return
    const edit = toEdit(preset)
    if (!edit.template) {
      setNotice({
        error: true,
        text: t('materialPreset.emptyTemplate', '「{{title}}」的模板不能为空。', { title: preset.title }),
      })
      return
    }
    setConfirmingReplace(false)
    setConfirmResetAll(false)
    await runMutation(preset.slot_id, async () => {
      const { preset: saved } = await materialCenterApi.savePreset(storeId, edit)
      return {
        rows: [saved],
        replace: false,
        clearIds: [preset.slot_id],
        successText: t('materialPreset.saveOneSuccess', '已将「{{title}}」保存为默认模板。', { title: preset.title }),
      }
    })
  }

  const handleSaveBatch = async (targets: MaterialPreset[], labelKey: 'dirty' | 'filtered') => {
    if (busy || targets.length === 0) return
    const edits = targets.map(preset => ({ preset, edit: toEdit(preset) }))
    const blank = edits.find(item => !item.edit.template)
    if (blank) {
      setNotice({
        error: true,
        text: t('materialPreset.emptyTemplate', '「{{title}}」的模板不能为空。', { title: blank.preset.title }),
      })
      return
    }
    setConfirmingReplace(false)
    setConfirmResetAll(false)
    await runMutation('__batch__', async () => {
      const { presets: rows } = await materialCenterApi.savePresets(
        storeId,
        edits.map(item => item.edit),
      )
      return {
        rows,
        replace: true,
        clearIds: edits.map(item => item.preset.slot_id),
        successText: labelKey === 'filtered'
          ? t('materialPreset.saveFilteredSuccess', '已将当前 {{count}} 个预设保存为默认模板。', { count: edits.length })
          : t('materialPreset.saveDirtySuccess', '已批量保存 {{count}} 个已修改的预设模板。', { count: edits.length }),
      }
    })
  }

  const handleRequestReplace = () => {
    if (busy) return
    setConfirmResetAll(false)
    if (!findText) {
      setConfirmingReplace(false)
      setNotice({ error: true, text: t('materialPreset.replaceEmptyFind', '请先输入要查找替换的文字。') })
      return
    }
    if (findText === replaceText) {
      setConfirmingReplace(false)
      setNotice({ error: false, text: t('materialPreset.replaceSameText', '查找内容与替换内容相同，无需修改。') })
      return
    }
    if (replaceTargets.length === 0) {
      setConfirmingReplace(false)
      setNotice({
        error: false,
        text: t('materialPreset.replaceNoMatch', '当前筛选列表中没有包含「{{find}}」的提示词。', { find: findText }),
      })
      return
    }
    const blankResult = replaceTargets.find(item => !item.nextTemplate.trim())
    if (blankResult) {
      setConfirmingReplace(false)
      setNotice({
        error: true,
        text: t('materialPreset.replaceWouldBeEmpty', '替换后「{{title}}」的模板将为空，已阻止本次替换。', { title: blankResult.preset.title }),
      })
      return
    }
    setNotice(null)
    setConfirmingReplace(true)
  }

  const handleConfirmReplace = async () => {
    if (busy || replaceTargets.length === 0) return
    const blankResult = replaceTargets.find(item => !item.nextTemplate.trim())
    if (blankResult) {
      setConfirmingReplace(false)
      setNotice({
        error: true,
        text: t('materialPreset.replaceWouldBeEmpty', '替换后「{{title}}」的模板将为空，已阻止本次替换。', { title: blankResult.preset.title }),
      })
      return
    }
    const count = replaceTargets.length
    const find = findText
    const replace = replaceText
    const edits: MaterialPresetEdit[] = replaceTargets.map(item => ({
      slot_id: item.preset.slot_id,
      kind: item.preset.kind,
      template: item.nextTemplate.trim(),
    }))
    const ok = await runMutation('__replace__', async () => {
      const { presets: rows } = await materialCenterApi.savePresets(storeId, edits)
      return {
        rows,
        replace: true,
        clearIds: edits.map(item => item.slot_id),
        successText: t('materialPreset.replaceSuccess', '已在 {{count}} 个卡位中将「{{find}}」替换为「{{replace}}」', {
          count,
          find,
          replace,
        }),
      }
    })
    if (ok) {
      setConfirmingReplace(false)
    }
  }

  const handleResetOne = async (preset: MaterialPreset) => {
    if (busy) return
    setConfirmingReplace(false)
    setConfirmResetAll(false)
    await runMutation(preset.slot_id, async () => {
      const { presets: rows } = await materialCenterApi.resetPresets(storeId, preset.slot_id)
      return {
        rows,
        replace: true,
        clearIds: [preset.slot_id],
        successText: t('materialPreset.resetOneSuccess', '已将「{{title}}」恢复出厂模板。', { title: preset.title }),
      }
    })
  }

  const handleConfirmResetAll = async () => {
    if (busy) return
    const ok = await runMutation('__reset_all__', async () => {
      const { presets: rows } = await materialCenterApi.resetPresets(storeId, 'all')
      return {
        rows,
        replace: true,
        clearIds: 'all',
        successText: t('materialPreset.resetAllSuccess', '已将全部预设恢复为出厂模板。'),
      }
    })
    if (ok) {
      setConfirmResetAll(false)
    }
  }

  const kindLabel = (kind: MaterialPreset['kind']) => {
    if (kind === 'main') return t('materialPreset.kind.main', '主图')
    if (kind === 'detail') return t('materialPreset.kind.detail', '详情')
    return t('materialPreset.kind.sku', 'SKU')
  }

  const kindBadgeClass = (kind: MaterialPreset['kind']) => {
    if (kind === 'main') return 'bg-indigo-50 text-indigo-700 border-indigo-200'
    if (kind === 'detail') return 'bg-violet-50 text-violet-700 border-violet-200'
    return 'bg-amber-50 text-amber-800 border-amber-200'
  }

  const kindTabs: Array<{ id: PresetKindFilter; label: string }> = [
    { id: 'all', label: t('materialPreset.filterAll', '全部 ({{count}})', { count: kindCounts.all }) },
    { id: 'main', label: t('materialPreset.filterMain', '主图 ({{count}})', { count: kindCounts.main }) },
    { id: 'detail', label: t('materialPreset.filterDetail', '详情 ({{count}})', { count: kindCounts.detail }) },
    { id: 'sku', label: t('materialPreset.filterSku', 'SKU ({{count}})', { count: kindCounts.sku }) },
  ]

  return (
    <dialog
      ref={dialogRef}
      data-testid="mp-batch-dialog"
      aria-labelledby={titleId}
      className="m-auto flex max-h-[90vh] w-[95vw] max-w-5xl flex-col overflow-hidden rounded-xl border border-gray-200 bg-white p-0 text-xs shadow-2xl"
    >
      <div className="flex shrink-0 items-center justify-between gap-3 border-b border-gray-200 bg-gray-50 px-5 py-3.5">
        <div className="min-w-0">
          <h1 id={titleId} className="text-sm font-semibold text-gray-900">
            {t('materialPreset.modalTitle', '预设提示词总览与批量管理')}
          </h1>
          <p className="mt-0.5 text-[11px] text-gray-500">
            {t('materialPreset.modalSubtitle', '模板由所有店铺共用；支持按分类与关键词筛选、全局查找替换批量保存、单条保存与恢复出厂。')}
          </p>
        </div>
        <button
          type="button"
          disabled={busy}
          onClick={closeSafely}
          aria-label={t('materialPreset.closeAria', '关闭预设批量管理弹窗')}
          className="rounded p-1 text-base leading-none text-gray-400 hover:bg-gray-200/70 hover:text-gray-700 disabled:opacity-50"
        >
          ✕
        </button>
      </div>

      <div className="shrink-0 space-y-2.5 border-b border-gray-200 bg-gray-50/60 px-5 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div role="group" aria-label={t('materialPreset.kindFilterAria', '按预设类型筛选')} className="flex flex-wrap items-center gap-1 rounded-lg border border-gray-200 bg-white p-1">
            {kindTabs.map(tab => (
              <button
                key={tab.id}
                type="button"
                aria-pressed={filterKind === tab.id}
                onClick={() => {
                  setFilterKind(tab.id)
                  setConfirmingReplace(false)
                }}
                className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                  filterKind === tab.id
                    ? 'bg-indigo-600 text-white'
                    : 'text-gray-600 hover:bg-gray-100 hover:text-gray-900'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <input
            type="text"
            data-testid="mp-keyword-input"
            aria-label={t('materialPreset.searchAria', '关键词筛选')}
            value={keyword}
            onChange={e => {
              setKeyword(e.target.value)
              setConfirmingReplace(false)
            }}
            placeholder={t('materialPreset.searchPlaceholder', '筛选槽位 ID、名称或提示词关键词…')}
            className="w-full rounded-lg border border-gray-300 bg-white px-3 py-1.5 text-xs focus:border-indigo-500 focus:outline-none sm:w-72"
          />
        </div>

        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-amber-200 bg-amber-50/60 p-2.5">
          <span className="font-medium text-amber-950 whitespace-nowrap">
            {t('materialPreset.replaceLabel', '全局查找替换：')}
          </span>
          <input
            type="text"
            data-testid="mp-find-input"
            aria-label={t('materialPreset.findAria', '查找原词')}
            disabled={busy}
            value={findText}
            onChange={e => {
              setFindText(e.target.value)
              setConfirmingReplace(false)
              setNotice(null)
            }}
            placeholder={t('materialPreset.findPlaceholder', '查找原词（如：生活垫）')}
            className="min-w-[150px] flex-1 rounded-md border border-gray-300 bg-white px-2.5 py-1 text-xs focus:border-indigo-500 focus:outline-none"
          />
          <span className="text-gray-400">→</span>
          <input
            type="text"
            data-testid="mp-replace-input"
            aria-label={t('materialPreset.replaceAria', '替换为新词')}
            disabled={busy}
            value={replaceText}
            onChange={e => {
              setReplaceText(e.target.value)
              setConfirmingReplace(false)
              setNotice(null)
            }}
            placeholder={t('materialPreset.replacePlaceholder', '替换为新词（留空表示删除原词）')}
            className="min-w-[150px] flex-1 rounded-md border border-gray-300 bg-white px-2.5 py-1 text-xs focus:border-indigo-500 focus:outline-none"
          />
          <button
            type="button"
            data-testid="mp-replace-trigger-btn"
            disabled={busy}
            onClick={handleRequestReplace}
            className="shrink-0 rounded-md bg-amber-600 px-3 py-1.5 font-medium text-white hover:bg-amber-700 disabled:opacity-50"
          >
            {findText
              ? t('materialPreset.replaceTriggerWithCount', '查找替换（影响 {{count}} 条）', { count: replaceTargets.length })
              : t('materialPreset.replaceTrigger', '查找替换')}
          </button>
        </div>

        {findText && (
          <p data-testid="mp-replace-preview" className="text-[11px] text-gray-600">
            {findText === replaceText
              ? t('materialPreset.replaceSameText', '查找内容与替换内容相同，无需修改。')
              : replaceTargets.length > 0
                ? t('materialPreset.replacePreviewCount', '预计将影响 {{count}} 个卡位（当前筛选共 {{total}} 个，匹配 {{occurrences}} 处）。', {
                  count: replaceTargets.length,
                  total: filteredSlots.length,
                  occurrences: totalOccurrences,
                })
                : t('materialPreset.replacePreviewNone', '当前筛选列表中没有包含「{{find}}」的预设（将影响 0 个）。', { find: findText })}
          </p>
        )}

        {confirmingReplace && replaceTargets.length > 0 && (
          <div
            data-testid="mp-replace-confirm"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300 bg-amber-100/80 px-3 py-2 text-xs text-amber-950"
          >
            <span>
              {t('materialPreset.replaceConfirmText', '确认在 {{count}} 个卡位中将「{{find}}」替换为「{{replace}}」？确认后将一次性批量保存。', {
                count: replaceTargets.length,
                find: findText,
                replace: replaceText,
              })}
            </span>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                disabled={busy}
                onClick={() => setConfirmingReplace(false)}
                className="rounded border border-gray-300 bg-white px-2.5 py-1 text-gray-700 hover:bg-gray-50 disabled:opacity-50"
              >
                {t('materialPreset.cancel', '取消')}
              </button>
              <button
                type="button"
                data-testid="mp-replace-confirm-btn"
                disabled={busy}
                onClick={() => void handleConfirmReplace()}
                className="rounded bg-indigo-600 px-3 py-1 font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                {busyTag === '__replace__'
                  ? t('materialPreset.saving', '保存中…')
                  : t('materialPreset.replaceConfirmBtn', '确认替换并保存 ({{count}} 条)', { count: replaceTargets.length })}
              </button>
            </div>
          </div>
        )}

        {confirmResetAll && (
          <div
            data-testid="mp-reset-all-confirm"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-900"
          >
            <span>
              {t('materialPreset.confirmResetAllText', '确定将所有店铺共用的全部预设恢复出厂？所有自定义覆盖和未保存的修改都会丢失，不能撤销。')}
            </span>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                disabled={busy}
                onClick={() => setConfirmResetAll(false)}
                className="rounded border border-gray-300 bg-white px-2.5 py-1 text-gray-700 hover:bg-gray-50 disabled:opacity-50"
              >
                {t('materialPreset.cancel', '取消')}
              </button>
              <button
                type="button"
                data-testid="mp-reset-all-confirm-btn"
                disabled={busy}
                onClick={() => void handleConfirmResetAll()}
                className="rounded bg-rose-600 px-3 py-1 font-medium text-white hover:bg-rose-700 disabled:opacity-50"
              >
                {busyTag === '__reset_all__'
                  ? t('materialPreset.resetting', '恢复中…')
                  : t('materialPreset.confirmResetAllBtn', '确认全部恢复')}
              </button>
            </div>
          </div>
        )}

        {notice && (!notice.refreshFailed || loadError) && (
          <div
            role={notice.error ? 'alert' : 'status'}
            className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-1.5 text-xs ${
              notice.error
                ? 'border-rose-200 bg-rose-50 text-rose-800'
                : 'border-emerald-200 bg-emerald-50 text-emerald-800'
            }`}
          >
            <span>{notice.text}</span>
            <button
              type="button"
              onClick={() => setNotice(null)}
              aria-label={t('materialPreset.dismissNotice', '关闭提示')}
              className="font-bold opacity-70 hover:opacity-100"
            >
              ✕
            </button>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-gray-500">
          <span>{t('materialPreset.variablesLabel', '模板变量参考：')}</span>
          {TEMPLATE_VARIABLE_HINTS.map(item => (
            <span
              key={item.name}
              title={t(item.i18nKey, item.defaultLabel)}
              className="rounded border border-gray-200 bg-white px-1.5 py-0.5 font-mono text-[10px] text-indigo-700"
            >
              {item.name}
            </span>
          ))}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto p-5 space-y-3 bg-gray-50/40">
        {filteredSlots.length === 0 ? (
          <div className="rounded-lg border border-dashed border-gray-300 bg-white py-12 text-center text-gray-500">
            {t('materialPreset.emptyFiltered', '没有匹配当前筛选条件的预设卡位。')}
          </div>
        ) : (
          filteredSlots.map(preset => {
            const currentTemplate = resolveDraftTemplate(preset, drafts)
            const isDirty = drafts[preset.slot_id] !== undefined && drafts[preset.slot_id] !== preset.template
            const isMatched = matchedSlotIds.has(preset.slot_id)
            const summary = summarizePresetTemplate(currentTemplate)

            return (
              <div
                key={preset.slot_id}
                data-testid={`mp-row-${preset.slot_id}`}
                className={`space-y-2 rounded-xl border bg-white p-3.5 transition-colors ${
                  isMatched
                    ? 'border-amber-400 ring-1 ring-amber-200'
                    : isDirty
                      ? 'border-indigo-300'
                      : 'border-gray-200'
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                    <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${kindBadgeClass(preset.kind)}`}>
                      {kindLabel(preset.kind)} #{preset.index}
                    </span>
                    <code
                      data-testid={`mp-slot-id-${preset.slot_id}`}
                      className="rounded bg-gray-100 px-1.5 py-0.5 font-mono text-[11px] text-gray-700"
                    >
                      {preset.slot_id}
                    </code>
                    <span className="font-semibold text-gray-900">{preset.title}</span>
                    {preset.is_custom && (
                      <span className="rounded border border-emerald-200 bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                        {t('materialPreset.badge.custom', '已存默认')}
                      </span>
                    )}
                    {isDirty && (
                      <span className="rounded border border-indigo-200 bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700">
                        {t('materialPreset.badge.dirty', '未保存修改')}
                      </span>
                    )}
                    {isMatched && (
                      <span className="rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800">
                        {t('materialPreset.badge.matched', '命中查找')}
                      </span>
                    )}
                    {preset.desc && (
                      <span className="truncate text-[11px] text-gray-500">— {preset.desc}</span>
                    )}
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      data-testid={`mp-reset-one-${preset.slot_id}`}
                      disabled={busy}
                      onClick={() => void handleResetOne(preset)}
                      className="rounded border border-gray-300 bg-white px-2.5 py-1 text-xs text-gray-700 hover:bg-gray-50 disabled:opacity-50"
                    >
                      {t('materialPreset.resetOne', '恢复出厂')}
                    </button>
                    <button
                      type="button"
                      data-testid={`mp-save-one-${preset.slot_id}`}
                      disabled={busy}
                      onClick={() => void handleSaveOne(preset)}
                      className="rounded bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      {busyTag === preset.slot_id
                        ? t('materialPreset.saving', '保存中…')
                        : t('materialPreset.saveOne', '保存为默认')}
                    </button>
                  </div>
                </div>

                <p
                  data-testid={`mp-summary-${preset.slot_id}`}
                  className="truncate rounded bg-gray-50 px-2.5 py-1 text-[11px] text-gray-600"
                >
                  {t('materialPreset.summaryPrefix', '提示词摘要：')}
                  {summary || t('materialPreset.summaryEmpty', '（空模板）')}
                </p>

                <textarea
                  data-testid={`mp-textarea-${preset.slot_id}`}
                  aria-label={t('materialPreset.slotTextareaLabel', '{{title}} 提示词模板', { title: preset.title })}
                  rows={3}
                  disabled={busy}
                  value={currentTemplate}
                  onChange={e => {
                    const value = e.target.value
                    setDrafts(prev => ({ ...prev, [preset.slot_id]: value }))
                    setConfirmingReplace(false)
                    setNotice(null)
                  }}
                  placeholder={t('materialPreset.textareaPlaceholder', '输入该卡位的提示词模板…')}
                  className="w-full resize-y rounded-lg border border-gray-300 bg-white px-2.5 py-1.5 text-xs leading-relaxed text-gray-900 focus:border-indigo-500 focus:outline-none"
                />
              </div>
            )
          })
        )}
      </div>

      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-t border-gray-200 bg-gray-50 px-5 py-3">
        <span className="text-[11px] text-gray-600">
          {t('materialPreset.footerCount', '当前显示 {{shown}} / {{total}} 个卡位 · 未保存修改 {{dirty}} 条', {
            shown: filteredSlots.length,
            total: presets.length,
            dirty: changedSlots.length,
          })}
        </span>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            data-testid="mp-reset-all-btn"
            disabled={busy}
            onClick={() => {
              setConfirmingReplace(false)
              setConfirmResetAll(true)
            }}
            className="rounded-lg border border-rose-300 bg-white px-3 py-1.5 font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
          >
            {t('materialPreset.resetAll', '全部恢复出厂')}
          </button>
          {changedSlots.length > 0 && (
            <button
              type="button"
              data-testid="mp-save-dirty-btn"
              disabled={busy}
              onClick={() => void handleSaveBatch(changedSlots, 'dirty')}
              className="rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 font-medium text-indigo-800 hover:bg-indigo-100 disabled:opacity-50"
            >
              {t('materialPreset.saveDirtyBatch', '保存已修改项 ({{count}})', { count: changedSlots.length })}
            </button>
          )}
          <button
            type="button"
            data-testid="mp-save-all-default-btn"
            disabled={busy || filteredSlots.length === 0}
            onClick={() => void handleSaveBatch(filteredSlots, 'filtered')}
            className="rounded-lg bg-emerald-600 px-3.5 py-1.5 font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
          >
            {busyTag === '__batch__'
              ? t('materialPreset.saving', '保存中…')
              : t('materialPreset.saveFilteredAsDefault', '一键全部保存为默认 ({{count}})', { count: filteredSlots.length })}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={closeSafely}
            className="rounded-lg bg-indigo-600 px-3.5 py-1.5 font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
          >
            {t('materialPreset.close', '完成并收起')}
          </button>
        </div>
      </div>
    </dialog>
  )
}
