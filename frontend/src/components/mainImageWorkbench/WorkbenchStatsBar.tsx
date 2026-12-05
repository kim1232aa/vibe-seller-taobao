import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Main34Counts } from '../../types'
import { getStatusDescriptionMeta } from './statusConfig'

export interface WorkbenchStatsBarProps {
  counts: Main34Counts
  statusFilter: string
  onSelectStatus: (status: string) => void
}

interface StatCardDef {
  key: string
  label: string
  count: number
  color: string
  desc: string
}

export function WorkbenchStatsBar({
  counts,
  statusFilter,
  onSelectStatus,
}: WorkbenchStatsBarProps) {
  const { t } = useTranslation()
  const [hoveredKey, setHoveredKey] = useState<string | null>(null)
  const [tooltipPos, setTooltipPos] = useState<{ top: number; left: number; placeBelow: boolean } | null>(null)
  const cardRefs = useRef<Record<string, HTMLButtonElement | null>>({})
  const tooltipBaseId = useId()

  useEffect(() => {
    if (!hoveredKey) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setHoveredKey(null)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [hoveredKey])

  const getDesc = (key: string) => {
    const meta = getStatusDescriptionMeta(key)
    return meta ? t(meta.i18nKey, meta.defaultDesc) : ''
  }

  const statCards: StatCardDef[] = [
    {
      key: 'missing_3_4',
      label: t('mainImageWorkbench.stats.missing_3_4', '缺 3:4'),
      count: counts.missing_3_4 ?? counts.missing ?? 0,
      color: 'text-amber-700 bg-amber-50 border-amber-200',
      desc: getDesc('missing_3_4'),
    },
    {
      key: 'generating',
      label: t('mainImageWorkbench.stats.generating', '生成中'),
      count: counts.generating ?? 0,
      color: 'text-blue-700 bg-blue-50 border-blue-200',
      desc: getDesc('generating'),
    },
    {
      key: 'ai_rejected',
      label: t('mainImageWorkbench.stats.ai_rejected', 'AI 驳回'),
      count: counts.ai_rejected ?? 0,
      color: 'text-rose-700 bg-rose-50 border-rose-200',
      desc: getDesc('ai_rejected'),
    },
    {
      key: 'pending_human_review',
      label: t('mainImageWorkbench.stats.pending_human_review', '待人工看图'),
      count: counts.pending_human_review ?? counts.pending_human ?? 0,
      color: 'text-purple-700 bg-purple-50 border-purple-200',
      desc: getDesc('pending_human_review'),
    },
    {
      key: 'pending_writeback',
      label: t('mainImageWorkbench.stats.pending_writeback', '待补图'),
      count: counts.pending_writeback ?? 0,
      color: 'text-orange-700 bg-orange-50 border-orange-200',
      desc: getDesc('pending_writeback'),
    },
    {
      key: 'readback_failed',
      label: t('mainImageWorkbench.stats.readback_failed', '回读失败'),
      count: counts.readback_failed ?? 0,
      color: 'text-red-700 bg-red-50 border-red-200',
      desc: getDesc('readback_failed'),
    },
  ]

  const openTooltipFor = (key: string) => {
    const el = cardRefs.current[key]
    if (el) {
      const rect = el.getBoundingClientRect()
      const viewportW = typeof window !== 'undefined' ? window.innerWidth : 1280
      const placeBelow = rect.top < 72
      const top = placeBelow ? rect.bottom + 6 : rect.top - 6
      const left = Math.max(128, Math.min(viewportW - 128, rect.left + rect.width / 2))
      setTooltipPos({ top, left, placeBelow })
    }
    setHoveredKey(key)
  }

  const activeCard = hoveredKey ? statCards.find(c => c.key === hoveredKey) : null

  return (
    <div
      data-testid="workbench-stats-grid"
      className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 mt-4 auto-rows-fr items-stretch"
    >
      {statCards.map(card => {
        const isActive = statusFilter === card.key
        const isTipOpen = hoveredKey === card.key
        const tipId = `${tooltipBaseId}-${card.key}`
        return (
          <button
            key={card.key}
            ref={el => { cardRefs.current[card.key] = el }}
            type="button"
            data-testid={`stat-card-${card.key}`}
            title={card.desc}
            aria-describedby={isTipOpen ? tipId : undefined}
            aria-pressed={isActive}
            onClick={() => onSelectStatus(card.key)}
            onMouseEnter={() => openTooltipFor(card.key)}
            onMouseLeave={() => setHoveredKey(prev => (prev === card.key ? null : prev))}
            onFocus={() => openTooltipFor(card.key)}
            onBlur={() => setHoveredKey(prev => (prev === card.key ? null : prev))}
            className={`h-full min-h-[78px] w-full p-3 rounded-lg border flex flex-col justify-between text-left transition-all ${card.color} ${
              isActive ? 'ring-2 ring-indigo-500 shadow-sm' : 'hover:opacity-90'
            }`}
          >
            <div className="w-full flex items-start justify-between gap-1.5">
              <span className="text-xs font-medium leading-4 opacity-90">{card.label}</span>
              <span aria-hidden="true" className="text-[10px] opacity-45 leading-4 shrink-0">ⓘ</span>
            </div>
            <div className="text-xl font-bold leading-none tabular-nums pt-2">
              {card.count ?? 0}
            </div>
          </button>
        )
      })}
      {activeCard && activeCard.desc && (
        <div
          id={`${tooltipBaseId}-${activeCard.key}`}
          role="tooltip"
          style={
            tooltipPos
              ? {
                  position: 'fixed',
                  top: `${tooltipPos.top}px`,
                  left: `${tooltipPos.left}px`,
                  transform: tooltipPos.placeBelow ? 'translate(-50%, 0)' : 'translate(-50%, -100%)',
                }
              : undefined
          }
          className="z-50 max-w-[240px] w-max px-2.5 py-1.5 rounded-md bg-gray-900 text-white text-[11px] font-normal leading-snug shadow-lg whitespace-normal pointer-events-none"
        >
          {activeCard.desc}
        </div>
      )}
    </div>
  )
}
