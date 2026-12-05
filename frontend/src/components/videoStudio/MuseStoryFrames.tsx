import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type { MuseRatio, MuseReferenceOption } from '../../videoStudioTypes'

export function MuseStoryFrames({ projectId, ratio, busy }: { projectId: string; ratio: MuseRatio; busy: boolean }) {
  const { t } = useTranslation()
  const [frames, setFrames] = useState<MuseReferenceOption[]>([])
  const [slot, setSlot] = useState<number | null>(null)
  const [error, setError] = useState('')
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    let active = true
    videoStudioApi.museReferences(projectId).then(rows => {
      if (active) setFrames(rows.filter(row => row.kind === 'storyboardFiles'))
    }).catch(err => { if (active) setError(formatVideoStudioError(err)) })
    return () => { active = false; mounted.current = false }
  }, [projectId])
  async function generate(single?: number) {
    setError('')
    try {
      for (const index of single ? [single] : [1, 2, 3, 4, 5, 6, 7, 8, 9]) {
        if (!mounted.current) return
        if (!single && frames.some(row => row.slot === index)) continue
        setSlot(index)
        const rows = await videoStudioApi.generateMuseFrame(projectId, ratio, index, single !== undefined)
        if (mounted.current) setFrames(rows.filter(row => row.kind === 'storyboardFiles'))
      }
    } catch (err) {
      if (mounted.current) setError(formatVideoStudioError(err))
    } finally {
      if (mounted.current) setSlot(null)
    }
  }
  return <fieldset className="mt-2 w-full space-y-2 rounded border p-2" disabled={busy || slot !== null}>
    <legend>{t('videoStudio.muse.storyFrames')} · {frames.length}/9</legend>
    <div className="flex flex-wrap gap-2">{frames.map(frame => <button type="button" key={frame.value} onClick={() => void generate(frame.slot)}>
      <img src={frame.url} alt="" className="h-12 w-12 object-contain" />{t('videoStudio.muse.redoFrame', { index: frame.slot })}
    </button>)}</div>
    {frames.length < 9 && <button type="button" onClick={() => void generate()}>{t('videoStudio.muse.fillFrames')}</button>}
    {slot !== null && <span role="status">{t('videoStudio.muse.renderingFrame', { index: slot })}</span>}
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </fieldset>
}
