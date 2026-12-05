import { useRef } from 'react'
import type { sceneAssetsZh } from './sceneAssetsCopy'

interface Props {
  copy: typeof sceneAssetsZh
  busy: boolean
  canExport: boolean
  directory: string
  keepStructure: boolean
  onDirectory: (value: string) => void
  onKeepStructure: (value: boolean) => void
  onImport: (files: File[]) => void
  onExport: () => void
}

export function BuyerSceneFolder({ copy, busy, canExport, directory, keepStructure, onDirectory, onKeepStructure, onImport, onExport }: Props) {
  const folder = useRef<HTMLInputElement>(null)
  return (
    <section className="space-y-2 rounded-lg border border-gray-200 bg-white p-3 text-xs">
      <button type="button" disabled={busy} onClick={() => folder.current?.click()} className="rounded border px-2 py-1 disabled:opacity-50">
        {copy.folder}
      </button>
      <input
        ref={node => { folder.current = node; node?.setAttribute('webkitdirectory', '') }}
        type="file" multiple className="hidden" aria-label={copy.folder}
        onChange={event => {
          const files = Array.from(event.currentTarget.files ?? [])
          event.currentTarget.value = ''
          if (files.length) onImport(files.filter(file => /\.(jpe?g|png|webp|bmp)$/i.test(file.name)))
        }}
      />
      <label className="block space-y-1">
        <span>{copy.output}</span>
        <input className="w-full rounded border border-gray-300 px-2 py-1" value={directory} maxLength={80} placeholder="merchant-scenes" onChange={event => onDirectory(event.target.value)} />
      </label>
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={keepStructure} onChange={event => onKeepStructure(event.target.checked)} />
        {copy.keep}
      </label>
      <p className="text-gray-500">{copy.outputHint}</p>
      <button type="button" disabled={busy || !canExport} className="rounded border px-2 py-1 disabled:opacity-50" onClick={onExport}>
        {copy.export}
      </button>
    </section>
  )
}
