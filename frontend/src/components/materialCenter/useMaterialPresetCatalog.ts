import { useCallback, useEffect, useRef, useState } from 'react'
import { materialCenterApi, type MaterialPreset, type MaterialPresetCatalog } from '../../materialCenterApi'
import { formatMcError } from './materialWorkbenchHelpers'

export function useMaterialPresetCatalog(storeId: string) {
  const [catalog, setCatalog] = useState<MaterialPresetCatalog>({ presets: [], style_presets: {} })
  const [loadError, setLoadError] = useState('')
  const revision = useRef<symbol | null>(null)
  const reload = useCallback(() => {
    const request = Symbol()
    revision.current = request
    return materialCenterApi.getPresets(storeId).then(result => {
      if (request !== revision.current) return false
      setCatalog(result)
      setLoadError('')
      return true
    }).catch((err: unknown) => {
      if (request === revision.current) setLoadError(formatMcError(err))
      return false
    })
  }, [storeId])
  useEffect(() => {
    void reload()
    return () => { revision.current = null }
  }, [reload])
  const afterMutation = (updated: MaterialPreset[], replace: boolean) => {
    setCatalog(prev => ({ ...prev, presets: replace ? updated : prev.presets.map(p => updated.find(row => row.slot_id === p.slot_id) ?? p) }))
    return reload()
  }
  return { catalog, loadError, reload, afterMutation }
}
