import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { buyerShowApi, formatBuyerShowError } from '../../buyerShowApi'
import type { BuyerShowColorMatchPreview, BuyerShowDrawCount } from '../../buyerShowTypes'

const copy = 'buyerShow.colorMatchPreview'

export function ColorMatchPreview({ drawCount, onPreview }: {
  drawCount: BuyerShowDrawCount
  onPreview: (url: string, title?: string) => void
}) {
  const { t } = useTranslation()
  const fieldId = useId()
  const [text, setText] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<BuyerShowColorMatchPreview | null>(null)

  const runPreview = async () => {
    if (!text.trim() || loading) return
    setLoading(true)
    setError('')
    setResult(null)
    try {
      setResult(await buyerShowApi.matchColorPreview(text.trim(), drawCount === '1' ? 1 : 2))
    } catch (failure) {
      setError(formatBuyerShowError(failure))
    } finally {
      setLoading(false)
    }
  }

  return (
    <details className="space-y-2 rounded-lg border border-gray-200 bg-gray-50 px-2.5 py-2 text-xs">
      <summary className="cursor-pointer font-medium text-indigo-700">{t(`${copy}.title`)}</summary>
      <p className="text-[11px] text-gray-600">{t(`${copy}.readOnly`)}</p>
      <form className="space-y-1.5" onSubmit={event => { event.preventDefault(); void runPreview() }}>
        <label htmlFor={fieldId} className="block text-gray-700">{t(`${copy}.description`)}</label>
        <div className="flex flex-wrap gap-1.5">
          <input
            id={fieldId}
            value={text}
            disabled={loading}
            onChange={event => { setText(event.target.value); setResult(null); setError('') }}
            placeholder={t(`${copy}.placeholder`)}
            className="min-w-24 flex-1 rounded border border-gray-300 bg-white px-2 py-1"
          />
          <button type="submit" disabled={!text.trim() || loading}
            className="rounded border border-indigo-300 bg-white px-2 py-1 font-medium text-indigo-700 disabled:opacity-50">
            {t(`${copy}.run`)}
          </button>
        </div>
      </form>
      {error && <p role="alert" className="break-words text-rose-700">{error}</p>}
      {(loading || result) && (
        <div role="status" aria-busy={loading} className="space-y-1.5">
          {loading && <p className="text-gray-600">{t(`${copy}.loading`)}</p>}
          {result && (
            <>
              {result.matched_color_name && (result.ok || result.is_fallback) && (
                <p className={`font-medium ${result.is_fallback ? 'text-amber-800' : 'text-emerald-800'}`}>
                  {t(`${copy}.${result.is_fallback ? 'fallback' : 'matched'}`, { name: result.matched_color_name })}
                </p>
              )}
              {!result.ok && <p className="text-gray-600">{t(`${copy}.empty`)}</p>}
              {result.decision_reason && <p className="break-words text-[11px] text-gray-600">{result.decision_reason}</p>}
              <div className="flex flex-wrap gap-2">
                {result.preview_images.map(image => (
                  <button type="button" key={image.url} onClick={() => onPreview(image.url, image.name)}
                    className="size-16 overflow-hidden rounded border border-gray-200 bg-white hover:border-indigo-400">
                    <img src={image.url} alt={image.name} className="size-full object-contain" />
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </details>
  )
}
