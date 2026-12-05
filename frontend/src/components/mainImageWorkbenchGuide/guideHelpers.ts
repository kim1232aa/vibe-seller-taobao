import { useState, useMemo } from 'react'
import type { Store, Task, Schedule } from '../../types'
import { CATALOG_PLATFORMS } from '../collectCatalog/types'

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

export function checkCollectCatalogStore(store: Store | null): boolean {
  if (!store) return false
  const marketKeys = Object.keys(store.platform_countries ?? {})
  const platforms = marketKeys.length ? marketKeys : store.platforms ?? []
  return platforms.some(platform => CATALOG_PLATFORMS.some(id => id === platform.trim().toLowerCase()))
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
  const [isMaterialCenterTabSelected, setIsMaterialCenterTabSelected] = useState(false)
  const [isCollectTabSelected, setIsCollectTabSelected] = useState(false)
  const [isBuyerShowTabSelected, setIsBuyerShowTabSelected] = useState(false)
  const [isVideoStudioTabSelected, setIsVideoStudioTabSelected] = useState(false)
  const isMainImageTab = isMainImageTabSelected && isTaobaoOrTmall && taskSubTab !== 'scheduled'
  const isMaterialCenterTab = isMaterialCenterTabSelected && isTaobaoOrTmall && taskSubTab !== 'scheduled'
  const isCollectTab = isCollectTabSelected && isTaobaoOrTmall && taskSubTab !== 'scheduled'
  const isBuyerShowTab = isBuyerShowTabSelected && isTaobaoOrTmall && taskSubTab !== 'scheduled'
  const isVideoStudioTab = isVideoStudioTabSelected && isTaobaoOrTmall && taskSubTab !== 'scheduled'

  const clearCreativeTabs = () => {
    setIsMainImageTabSelected(false)
    setIsMaterialCenterTabSelected(false)
    setIsCollectTabSelected(false)
    setIsBuyerShowTabSelected(false)
    setIsVideoStudioTabSelected(false)
  }

  const onSelectOnetime = () => {
    clearCreativeTabs()
    setTaskSubTab('onetime')
    setSelectedSchedule(null)
  }

  const onSelectScheduled = () => {
    clearCreativeTabs()
    setTaskSubTab('scheduled')
  }

  const onSelectMainImage = () => {
    clearCreativeTabs()
    setIsMainImageTabSelected(true)
    setTaskSubTab('onetime')
    setSelectedTask(null)
    setSelectedSchedule(null)
  }

  const onSelectMaterialCenter = () => {
    clearCreativeTabs()
    setIsMaterialCenterTabSelected(true)
    setTaskSubTab('onetime')
    setSelectedTask(null)
    setSelectedSchedule(null)
  }

  const onSelectCollect = () => {
    clearCreativeTabs()
    setIsCollectTabSelected(true)
    setTaskSubTab('onetime')
    setSelectedTask(null)
    setSelectedSchedule(null)
  }

  const onSelectBuyerShow = () => {
    clearCreativeTabs()
    setIsBuyerShowTabSelected(true)
    setTaskSubTab('onetime')
    setSelectedTask(null)
    setSelectedSchedule(null)
  }

  const onSelectVideoStudio = () => {
    clearCreativeTabs()
    setIsVideoStudioTabSelected(true)
    setTaskSubTab('onetime')
    setSelectedTask(null)
    setSelectedSchedule(null)
  }

  return {
    isTaobaoOrTmall,
    isMainImageTab,
    isMaterialCenterTab,
    isCollectTab,
    isBuyerShowTab,
    isVideoStudioTab,
    setIsMainImageTabSelected,
    setIsMaterialCenterTabSelected,
    setIsCollectTabSelected,
    setIsBuyerShowTabSelected,
    setIsVideoStudioTabSelected,
    onSelectOnetime,
    onSelectScheduled,
    onSelectMainImage,
    onSelectMaterialCenter,
    onSelectCollect,
    onSelectBuyerShow,
    onSelectVideoStudio,
  }
}
