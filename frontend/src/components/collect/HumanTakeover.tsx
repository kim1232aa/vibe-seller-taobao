import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { CollectAccess } from './humanTakeoverApi'

interface HumanTakeoverProps {
  access: CollectAccess
  canTakeOver: boolean
  disabled?: boolean
  openPage: (id: string) => Promise<unknown>
  retry: (id: string) => Promise<void>
}

export function HumanTakeover({
  access, canTakeOver, disabled = false, openPage, retry,
}: HumanTakeoverProps) {
  const { t } = useTranslation()
  const [action, setAction] = useState<'open' | 'retry' | null>(null)
  const [feedback, setFeedback] = useState<{ opened?: boolean; error?: string }>({})
  const pending = useRef(false)
  const id = access.human_required && canTakeOver ? access.takeover_id : null

  async function run(next: 'open' | 'retry') {
    if (!id || disabled || pending.current) return
    pending.current = true
    setAction(next)
    setFeedback({})
    try {
      if (next === 'open') {
        await openPage(id)
        setFeedback({ opened: true })
      } else {
        await retry(id)
      }
    } catch (err) {
      setFeedback({ error: err instanceof Error ? err.message : String(err) })
    } finally {
      pending.current = false
      setAction(null)
    }
  }

  const button = 'rounded border border-current px-2.5 py-1 font-medium hover:bg-white disabled:opacity-50'
  const statusClass = access.access_status === 'ok'
    ? 'border-emerald-300 bg-emerald-50 text-emerald-900'
    : 'border-amber-300 bg-amber-50 text-amber-900'

  return (
    <section aria-label={t('humanTakeover.title')} className={`space-y-1.5 rounded border p-2.5 ${statusClass}`}>
      <div role="status">
        <p className="font-medium">{t(`humanTakeover.status.${access.access_status}`)}</p>
        {access.human_action_hint && <p>{access.human_action_hint}</p>}
        {access.error && access.error !== access.human_action_hint && <p>{access.error}</p>}
      </div>
      {id && (
        <div className="flex flex-wrap gap-1.5">
          <button type="button" className={button} disabled={disabled || action !== null} onClick={() => void run('open')}>
            {t(action === 'open' ? 'humanTakeover.opening' : 'humanTakeover.open')}
          </button>
          <button type="button" className={button} disabled={disabled || action !== null} onClick={() => void run('retry')}>
            {t(action === 'retry' ? 'humanTakeover.retrying' : 'humanTakeover.retry')}
          </button>
        </div>
      )}
      {feedback.opened && <p role="status">{t('humanTakeover.opened')}</p>}
      {feedback.error && <p role="alert">{feedback.error}</p>}
    </section>
  )
}
