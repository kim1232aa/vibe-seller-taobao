import type React from 'react'
import { useEffect, useId, useRef, useState } from 'react'

export interface HintTooltipProps {
  text: string
  children: React.ReactNode
  className?: string
  showTriggerIcon?: boolean
  triggerLabel?: string
}

/**
 * Accessible hover/focus/toggletip tooltip compliant with WCAG 1.4.13:
 * - Hoverable over both trigger and tooltip bubble
 * - Keyboard focusable & dismissible via Escape
 * - Fixed viewport positioning so table overflow containers never clip it
 */
export function HintTooltip({
  text,
  children,
  className = '',
  showTriggerIcon = false,
  triggerLabel = '查看说明',
}: HintTooltipProps) {
  const tooltipId = useId()
  const wrapperRef = useRef<HTMLSpanElement>(null)
  const closeTimerRef = useRef<number | null>(null)
  const [open, setOpen] = useState(false)
  const [coords, setCoords] = useState<{ top: number; left: number; placeBelow: boolean } | null>(null)

  const clearCloseTimer = () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current)
      closeTimerRef.current = null
    }
  }

  const updatePosition = () => {
    const el = wrapperRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const viewportW = typeof window !== 'undefined' ? window.innerWidth : 1280
    const placeBelow = rect.top < 72
    const top = placeBelow ? rect.bottom + 6 : rect.top - 6
    const center = rect.left + rect.width / 2
    const left = Math.max(128, Math.min(viewportW - 128, center))
    setCoords({ top, left, placeBelow })
  }

  const handleOpen = () => {
    clearCloseTimer()
    updatePosition()
    setOpen(true)
  }

  const handleScheduleClose = () => {
    clearCloseTimer()
    closeTimerRef.current = window.setTimeout(() => {
      setOpen(false)
    }, 80)
  }

  useEffect(() => {
    if (!open) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  useEffect(() => () => clearCloseTimer(), [])

  if (!text) return <>{children}</>

  return (
    <span
      ref={wrapperRef}
      className={`relative inline-flex items-center gap-1 ${className}`}
      onMouseEnter={handleOpen}
      onMouseLeave={handleScheduleClose}
      onFocus={handleOpen}
      onBlur={handleScheduleClose}
    >
      <span title={text} aria-describedby={open ? tooltipId : undefined}>
        {children}
      </span>
      {showTriggerIcon && (
        <button
          type="button"
          aria-label={triggerLabel}
          aria-expanded={open}
          aria-describedby={open ? tooltipId : undefined}
          title={text}
          onClick={e => {
            e.stopPropagation()
            if (open) {
              setOpen(false)
            } else {
              handleOpen()
            }
          }}
          className="inline-flex items-center justify-center w-3.5 h-3.5 rounded-full text-[9px] font-semibold bg-gray-200/80 text-gray-600 hover:bg-gray-300 focus:outline-none focus:ring-1 focus:ring-indigo-500 shrink-0"
        >
          ?
        </button>
      )}
      {open && (
        <div
          id={tooltipId}
          role="tooltip"
          onMouseEnter={clearCloseTimer}
          onMouseLeave={handleScheduleClose}
          style={
            coords
              ? {
                  position: 'fixed',
                  top: `${coords.top}px`,
                  left: `${coords.left}px`,
                  transform: coords.placeBelow ? 'translate(-50%, 0)' : 'translate(-50%, -100%)',
                }
              : undefined
          }
          className="z-50 max-w-[240px] w-max px-2.5 py-1.5 rounded-md bg-gray-900 text-white text-[11px] font-normal leading-snug shadow-lg whitespace-normal pointer-events-auto"
        >
          {text}
        </div>
      )}
    </span>
  )
}
