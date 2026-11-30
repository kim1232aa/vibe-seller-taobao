import { useEffect, useState } from 'react'
import { api } from '../api'
import type { TaskModelPresets } from '../components/TaskModelPicker'

export function useTaskModelPresets(enabled: boolean) {
  const [presets, setPresets] = useState<TaskModelPresets>({})
  useEffect(() => {
    if (!enabled) return
    let active = true
    api.get('/api/profiles/presets')
      .then(data => { if (active) setPresets(data.presets || {}) })
      .catch(() => {})
    return () => { active = false }
  }, [enabled])
  return presets
}
