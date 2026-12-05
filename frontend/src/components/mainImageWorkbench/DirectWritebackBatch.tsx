import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'

export interface DirectWritebackBatchProps {
  itemCount: number
  imageCount: number
  showPrompt: boolean
  start: () => void
  cancel: () => void
  submit: (remember: boolean) => void
}

export function DirectWritebackBatch({ batch, disabled }: {
  batch: DirectWritebackBatchProps
  disabled: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  const label = t('mainImageWorkbench.directWriteback.batchAction')
  return (
    <div className="flex flex-wrap items-center gap-2">
      <button
        type="button"
        onClick={batch.start}
        disabled={disabled || batch.showPrompt}
        aria-expanded={batch.showPrompt}
        aria-controls={id}
        className="min-h-6 rounded-md border border-orange-600 px-3 py-1 text-xs font-medium text-orange-800 hover:bg-orange-50 disabled:opacity-50"
      >
        {label}
      </button>
      <div id={id} hidden={!batch.showPrompt}>
        {batch.showPrompt && <BatchConfirmation label={label} batch={batch} disabled={disabled} />}
      </div>
    </div>
  )
}

function BatchConfirmation({ label, batch, disabled }: {
  label: string
  batch: DirectWritebackBatchProps
  disabled: boolean
}) {
  const { t } = useTranslation()
  const [remember, setRemember] = useState(false)
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-center gap-2 rounded border border-orange-200 bg-orange-50 px-2 py-1 text-xs text-orange-950">
      <span role="status">{t('mainImageWorkbench.directWriteback.batchConfirm', { items: batch.itemCount, images: batch.imageCount })}</span>
      <label className="inline-flex min-h-6 items-center gap-1">
        <input type="checkbox" checked={remember} onChange={event => setRemember(event.currentTarget.checked)} />
        {t('mainImageWorkbench.directWriteback.remember')}
      </label>
      <button
        type="button"
        onClick={() => batch.submit(remember)}
        disabled={disabled}
        className="min-h-6 rounded bg-orange-700 px-2 py-1 font-medium text-white hover:bg-orange-800 disabled:opacity-50"
      >
        {t('mainImageWorkbench.directWriteback.confirm')}
      </button>
      <button type="button" onClick={batch.cancel} className="min-h-6 px-2 py-1 underline">
        {t('common.cancel')}
      </button>
    </div>
  )
}
