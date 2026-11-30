import { useState, useMemo } from 'react'
import type { Store, Task, Schedule } from '../../types'

export function formatTasksDate(dateStr: string): string {
  const d = new Date(dateStr)
  if (isNaN(d.getTime())) return '--'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}.${pad(d.getMonth() + 1)}.${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

export function checkTaobaoOrTmall(store: Store | null): boolean {
  if (!store) return false
  const pcKeys = store.platform_countries ? Object.keys(store.platform_countries) : []
  const platforms = pcKeys.length > 0 ? pcKeys : store.platforms || []
  return platforms.some(p => {
    const norm = String(p).trim().toLowerCase()
    return norm === 'taobao' || norm === 'tmall'
  })
}

export function useTasksViewNavigation({
  selectedStore,
  taskSubTab,
  setTaskSubTab,
  setSelectedTask,
  setSelectedSchedule,
}: {
  selectedStore: Store | null
  taskSubTab: 'onetime' | 'scheduled'
  setTaskSubTab: (tab: 'onetime' | 'scheduled') => void
  setSelectedTask: (task: Task | null) => void
  setSelectedSchedule: (sched: Schedule | null) => void
}) {
  const isTaobaoOrTmall = useMemo(() => checkTaobaoOrTmall(selectedStore), [selectedStore])
  const [isMainImageTabSelected, setIsMainImageTabSelected] = useState(false)
  const [isCollectTabSelected, setIsCollectTabSelected] = useState(false)
  const isMainImageTab = isMainImageTabSelected && isTaobaoOrTmall && taskSubTab !== 'scheduled'
  const isCollectTab = isCollectTabSelected && isTaobaoOrTmall && taskSubTab !== 'scheduled'

  const onSelectOnetime = () => {
    setIsMainImageTabSelected(false)
    setIsCollectTabSelected(false)
    setTaskSubTab('onetime')
    setSelectedSchedule(null)
  }

  const onSelectScheduled = () => {
    setIsMainImageTabSelected(false)
    setIsCollectTabSelected(false)
    setTaskSubTab('scheduled')
  }

  const onSelectMainImage = () => {
    setIsMainImageTabSelected(true)
    setIsCollectTabSelected(false)
    setTaskSubTab('onetime')
    setSelectedTask(null)
    setSelectedSchedule(null)
  }

  const onSelectCollect = () => {
    setIsMainImageTabSelected(false)
    setIsCollectTabSelected(true)
    setTaskSubTab('onetime')
    setSelectedTask(null)
    setSelectedSchedule(null)
  }

  return {
    isTaobaoOrTmall,
    isMainImageTab,
    isCollectTab,
    setIsMainImageTabSelected,
    setIsCollectTabSelected,
    onSelectOnetime,
    onSelectScheduled,
    onSelectMainImage,
    onSelectCollect,
  }
}
