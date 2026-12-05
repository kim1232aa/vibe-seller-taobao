import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type { VideoProject, VideoVersion } from '../../videoStudioTypes'

export function RemoteVideoVersions({ project, onSelected }: { project: VideoProject; onSelected?: (project: VideoProject) => void }) {
  const { t } = useTranslation()
  const [versions, setVersions] = useState<VideoVersion[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let active = true
    videoStudioApi.listVideoVersions(project.id).then(items => {
      if (active) setVersions(items.filter(row => row.status === 'done' && row.file_url))
    }).catch(err => { if (active) setError(formatVideoStudioError(err)) })
    return () => { active = false }
  }, [project.id, project.updated_at])
  if (!versions.length && !error) return null
  return <details className="rounded border border-gray-200 p-2 text-xs">
    <summary className="cursor-pointer">{t('videoStudio.stage7.versions')}</summary>
    {error && <p role="alert">{error}</p>}
    <ol>{versions.map(row => <li key={row.task_id} className="flex flex-wrap items-center gap-3 py-1">
      <span>{row.model} · {new Date(row.created_at).toLocaleString()}</span>
      <a href={row.file_url} download>{t('videoStudio.stage7.downloadVersion')}</a>
      <button type="button" disabled={busy || row.selected} onClick={async () => {
        setBusy(true); setError('')
        try { onSelected?.(await videoStudioApi.selectVideoVersion(project.id, row.task_id)) }
        catch (err) { setError(formatVideoStudioError(err)) } finally { setBusy(false) }
      }}>{t(row.selected ? 'videoStudio.stage7.selectedVersion' : 'videoStudio.stage7.useVersion')}</button>
    </li>)}</ol>
  </details>
}
