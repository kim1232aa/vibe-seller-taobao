import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { detailCompositionEn, detailCompositionZh } from './compositionCopy'
import { detailStudioApi } from './detailStudioApi'
import type { DetailCompositionRole, DetailProject } from './types'

const ROLES = ['prefix', 'long', 'suffix'] as const

interface Props {
  project: DetailProject
  busy: boolean
  onAsset: (role: DetailCompositionRole, file: File | null) => void
}

export function DetailCompositionPanel({ project, busy, onAsset }: Props) {
  const { i18n } = useTranslation()
  const copy = (i18n.resolvedLanguage || i18n.language || 'zh').startsWith('zh') ? detailCompositionZh : detailCompositionEn
  const [height, setHeight] = useState('1500')
  const px = Number(height)
  const valid = Number.isInteger(px) && px >= 100 && px <= 5000
  const canExport = project.composition?.long || project.slots.some(slot => slot.image_url)
  const canExportApproved = project.slots.some(slot => slot.image_url && slot.human_review?.decision === 'approve')
  return (
    <section className="rounded-xl border border-gray-200 bg-white p-3 text-xs space-y-2">
      <h3 className="font-semibold">{copy.title}</h3>
      <p className="text-gray-600">{copy.hint}</p>
      <div className="grid gap-2 sm:grid-cols-3">
        {ROLES.map(role => {
          const asset = project.composition?.[role]
          return (
            <div key={role} className="min-w-0 rounded border p-2 space-y-1">
              <label className="block font-medium">
                {copy[role]}
                <input type="file" accept="image/png,image/jpeg,image/webp" disabled={busy} className="block max-w-full"
                  onChange={event => {
                    const file = event.currentTarget.files?.[0]
                    event.currentTarget.value = ''
                    if (file) onAsset(role, file)
                  }} />
              </label>
              {asset && <div className="flex items-center gap-2">
                <img src={asset.url} alt={asset.filename} className="h-12 w-12 object-contain" />
                <small>{asset.width} × {asset.height}</small>
                <button type="button" disabled={busy} onClick={() => onAsset(role, null)} className="underline">{copy.detach}</button>
              </div>}
            </div>
          )
        })}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2">
          {copy.height}
          <input type="number" min={100} max={5000} step={1} value={height} onChange={event => setHeight(event.target.value)} className="w-24 rounded border px-2 py-1" />
        </label>
        {valid && canExport && <a download href={detailStudioApi.exportSlicedUrl(project.id, px)} className="rounded bg-indigo-600 px-2 py-1 text-white">{copy.download}</a>}
        {valid && canExportApproved && <a download href={detailStudioApi.exportSlicedUrl(project.id, px, true)} className="rounded border px-2 py-1">{copy.downloadApproved}</a>}
      </div>
    </section>
  )
}
