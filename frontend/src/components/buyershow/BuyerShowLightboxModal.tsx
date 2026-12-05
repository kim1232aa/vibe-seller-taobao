import { useEffect } from 'react'

export interface BuyerShowLightboxModalProps {
  url: string | null
  title?: string
  onClose: () => void
}

export function BuyerShowLightboxModal({
  url,
  title,
  onClose,
}: BuyerShowLightboxModalProps) {
  useEffect(() => {
    if (!url) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [url, onClose])

  if (!url) return null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title || '图片预览'}
      data-testid="buyershow-lightbox"
      className="fixed inset-0 z-50 bg-black/80 backdrop-blur-xs flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        className="relative max-w-[92vw] max-h-[90vh] flex flex-col items-center gap-2"
        onClick={e => e.stopPropagation()}
      >
        <img
          src={url}
          alt={title || '预览图片'}
          className="max-w-full max-h-[82vh] object-contain rounded-lg shadow-2xl bg-black"
        />
        <div className="flex items-center gap-3 text-xs text-white/90">
          {title && <span>{title}</span>}
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1 rounded-md bg-white/15 hover:bg-white/25 text-white font-medium"
          >
            关闭预览
          </button>
        </div>
      </div>
    </div>
  )
}
