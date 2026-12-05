import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type { MuseReferenceOption, MuseReferenceSelection, MuseSegmentState, MuseWorkflowState } from '../../videoStudioTypes'

export function MuseReferencePicker({ projectId, index, segment, onSaved, onClose }: {
  projectId: string
  index: 1 | 2 | 3
  segment?: MuseSegmentState
  onSaved: (state: MuseWorkflowState) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [choices, setChoices] = useState<MuseReferenceOption[]>([])
  const [selection, setSelection] = useState<MuseReferenceSelection>({
    storyboardFiles: segment?.storyboardFiles ?? [], characterImageIds: segment?.characterImageIds ?? [],
    productImageIds: segment?.productImageIds ?? [], customImageFiles: segment?.customImageFiles ?? [],
  })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    let active = true
    videoStudioApi.museReferences(projectId).then(rows => { if (active) { setChoices(rows); setLoaded(true) } })
      .catch(err => { if (active) setError(formatVideoStudioError(err)) })
    return () => { active = false }
  }, [projectId])
  const groups = [
    ['storyboardFiles', t('videoStudio.muse.storyFrames')], ['characterImageIds', t('videoStudio.muse.characterImages')],
    ['productImageIds', t('videoStudio.muse.productImages')], ['customImageFiles', t('videoStudio.muse.customImages')],
  ] as const
  const count = Object.values(selection).reduce((n, list: string[]) => n + list.length, Number(Boolean(segment?.styleTailFile)))
  async function act(operation: () => Promise<void>) {
    setBusy(true); setError('')
    try { await operation() } catch (err) { setError(formatVideoStudioError(err)) } finally { setBusy(false) }
  }
  return <div className="space-y-2 rounded border border-violet-200 p-2">
    {groups.map(([kind, title]) => <fieldset key={kind} disabled={busy}>
      <legend className="font-medium">{title}</legend>
      <div className="flex flex-wrap gap-2">
        {choices.filter(row => row.kind === kind).map(row => <label key={row.value} className="inline-flex max-w-32 items-center gap-1 break-all">
          <input type="checkbox" checked={selection[kind].includes(row.value)} onChange={event => {
            const checked = event.target.checked
            setSelection(prior => ({ ...prior, [kind]: checked ? [...prior[kind], row.value] : prior[kind].filter(v => v !== row.value) }))
          }} />
          {row.url && <img src={row.url} alt="" className="h-8 w-8 object-contain" />}{row.label}
        </label>)}
      </div>
    </fieldset>)}
    <span className="ml-2">{t('videoStudio.muse.referenceCount', { count })}</span>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
    <div className="flex gap-3"><button type="button" disabled={busy || !loaded || count < 1 || count > 20} onClick={() => void act(async () => {
      onSaved(await videoStudioApi.updateMuseSegmentImages(projectId, index, selection)); onClose()
    })}>{t('videoStudio.muse.saveRefs')}</button><button type="button" disabled={busy} onClick={onClose}>{t('common.cancel')}</button></div>
  </div>
}
