import { useState } from 'react'
import type { TaskAISelection } from '../components/TaskModelPicker'
import type { Task } from '../types'

export function useTaskAISelection(task: Task | null, defaultProfileId: string) {
  const [drafts, setDrafts] = useState<Record<string, TaskAISelection>>({})
  const profileId = task?.ai_profile_id || defaultProfileId
  const model = task?.ai_model ?? null
  const draft = task ? drafts[task.id] : undefined
  const selection = draft ?? { profileId, model }
  const modelOverride = draft?.model?.trim() || null
  const change = draft && modelOverride !== (draft.profileId === profileId ? model : null)
    ? modelOverride
    : undefined

  function update(next: TaskAISelection) {
    if (task) setDrafts(prev => ({ ...prev, [task.id]: next }))
  }

  function submitted() {
    if (!task || !draft) return
    setDrafts(prev => {
      if (prev[task.id] !== draft) return prev
      const next = { ...prev }
      delete next[task.id]
      return next
    })
  }

  return { selection, update, submitted, modelOverride: change }
}
