import { useEffect, useId, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { formatFreeStudioError, freeStudioApi } from './freeStudioApi'
import type { PromptLibraryItem } from './types'

const buttonClass = 'rounded-md border border-gray-300 bg-white px-2.5 py-1 text-xs text-gray-700 hover:bg-gray-50 disabled:opacity-50'
const fieldClass = 'rounded-md border border-gray-300 bg-white px-2.5 py-1 text-xs text-gray-800'
const sources = ['builtin', 'user'] as const

type Action = 'create' | 'edit' | 'delete'

export function PromptLibraryPicker({ prompt, selected, disabled, onSelect }: {
  prompt: string
  selected: PromptLibraryItem | null
  disabled: boolean
  onSelect: (item: PromptLibraryItem | null, fillPrompt: boolean) => void
}) {
  const { t } = useTranslation()
  const pickerId = useId()
  const titleId = useId()
  const [items, setItems] = useState<PromptLibraryItem[]>([])
  const [loading, setLoading] = useState(true)
  const [loadFailed, setLoadFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [editor, setEditor] = useState<{ action: Action; selectedId?: string } | null>(null)
  const [title, setTitle] = useState('')
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState<{ error: boolean; message: string } | null>(null)
  const userPrompt = selected?.source === 'user' ? selected : null
  const action = editor?.selectedId === selected?.id ? editor?.action ?? null : null
  const busy = disabled || saving

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    freeStudioApi.listPrompts(signal).then(rows => {
      if (!signal.aborted) setItems(rows)
    }).catch(() => {
      if (!signal.aborted) setLoadFailed(true)
    }).finally(() => {
      if (!signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [attempt])

  function start(next: Action) {
    setEditor({ action: next, selectedId: selected?.id })
    setTitle(next === 'edit' ? userPrompt?.title ?? '' : '')
    setNotice(null)
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const cleanTitle = title.trim()
    const cleanPrompt = prompt.trim()
    if (!cleanTitle || !cleanPrompt || busy) return
    const existing = action === 'edit' ? userPrompt : null
    setSaving(true)
    setNotice(null)
    try {
      const item = await freeStudioApi.savePrompt({
        title: cleanTitle, prompt: cleanPrompt, category: existing?.category ?? '',
      }, existing?.id)
      setItems(rows => [item, ...rows.filter(row => row.id !== item.id)])
      onSelect(item, false)
      setEditor(null)
      setNotice({ error: false, message: t('freeStudio.promptLibrary.saved') })
    } catch (error) {
      setNotice({ error: true, message: formatFreeStudioError(error) })
    } finally {
      setSaving(false)
    }
  }

  async function remove() {
    if (!userPrompt || busy) return
    setSaving(true)
    setNotice(null)
    try {
      await freeStudioApi.deletePrompt(userPrompt.id)
      setItems(rows => rows.filter(row => row.id !== userPrompt.id))
      onSelect(null, false)
      setEditor(null)
      setNotice({ error: false, message: t('freeStudio.promptLibrary.deleted') })
    } catch (error) {
      setNotice({ error: true, message: formatFreeStudioError(error) })
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-2 text-xs text-gray-700">
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={pickerId}>{t('freeStudio.promptLibrary.label')}</label>
        <select
          id={pickerId}
          name="prompt_template_id"
          value={selected?.id ?? ''}
          disabled={loading || loadFailed || busy || action !== null}
          onChange={event => {
            onSelect(items.find(item => item.id === event.target.value) ?? null, true)
            setEditor(null)
            setNotice(null)
          }}
          className={`max-w-full ${fieldClass}`}
        >
          <option value="">{t(loading ? 'common.loading' : 'freeStudio.promptLibrary.manual')}</option>
          {sources.map(source => {
            const group = items.filter(item => item.source === source)
            return group.length > 0 ? (
              <optgroup key={source} label={t(`freeStudio.promptLibrary.${source}`)}>
                {group.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
              </optgroup>
            ) : null
          })}
        </select>
        <button type="button" disabled={loading || loadFailed || busy || action !== null || !prompt.trim()} className={buttonClass} onClick={() => start('create')}>
          {t('freeStudio.promptLibrary.saveNew')}
        </button>
        {userPrompt && (
          <>
            <button type="button" disabled={busy || action !== null || !prompt.trim()} className={buttonClass} onClick={() => start('edit')}>
              {t('freeStudio.promptLibrary.edit')}
            </button>
            <button type="button" disabled={busy || action !== null} className={buttonClass} onClick={() => start('delete')}>
              {t('freeStudio.promptLibrary.delete')}
            </button>
          </>
        )}
      </div>
      {action === 'create' || action === 'edit' ? (
        <form onSubmit={save} className="flex flex-wrap items-center gap-2">
          <label htmlFor={titleId}>{t('freeStudio.promptLibrary.title')}</label>
          <input id={titleId} name="title" required maxLength={100} className={fieldClass} value={title} onChange={event => setTitle(event.target.value)} autoFocus />
          <button type="submit" disabled={busy || !title.trim() || !prompt.trim()} className={buttonClass}>{t('freeStudio.promptLibrary.save')}</button>
          <button type="button" disabled={busy} className={buttonClass} onClick={() => setEditor(null)}>{t('common.cancel')}</button>
        </form>
      ) : action === 'delete' && userPrompt ? (
        <div className="flex flex-wrap items-center gap-2">
          <p>{t('freeStudio.promptLibrary.deleteQuestion', { title: userPrompt.title })}</p>
          <button type="button" disabled={busy} className={`${buttonClass} text-rose-700`} onClick={() => void remove()}>{t('freeStudio.promptLibrary.confirmDelete')}</button>
          <button type="button" disabled={busy} className={buttonClass} onClick={() => setEditor(null)}>{t('common.cancel')}</button>
        </div>
      ) : null}
      {loadFailed && (
        <div className="flex items-center gap-2">
          <span role="alert" className="text-rose-700">{t('freeStudio.promptLibrary.loadFailed')}</span>
          <button type="button" className={buttonClass} onClick={() => {
            setLoading(true)
            setLoadFailed(false)
            setAttempt(value => value + 1)
          }}>{t('freeStudio.promptLibrary.retry')}</button>
        </div>
      )}
      {notice && <p role={notice.error ? 'alert' : 'status'} className={notice.error ? 'text-rose-700' : 'text-emerald-700'}>{notice.message}</p>}
    </div>
  )
}
