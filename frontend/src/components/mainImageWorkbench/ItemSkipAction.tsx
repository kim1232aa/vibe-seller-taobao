import { useTranslation } from 'react-i18next'
import type { Main34Item } from '../../types'

const skippable = new Set(['missing_3_4', 'ai_rejected', 'human_rejected', 'readback_failed'])

export function ItemSkipAction({ item, busy, onSkip, onResume }: {
  item: Main34Item
  busy: boolean
  onSkip?: (item: Main34Item) => void
  onResume: (item: Main34Item) => void
}) {
  const { t } = useTranslation()
  const resume = item.status === 'skipped'
  const action = resume ? onResume : onSkip
  if (!action || (!resume && !skippable.has(item.status))) return null
  return (
    <button
      type="button"
      onClick={() => action(item)}
      disabled={busy}
      className="px-2.5 py-1 text-xs font-medium bg-gray-100 text-gray-700 rounded hover:bg-gray-200 disabled:opacity-50 whitespace-nowrap"
    >
      {resume ? t('mainImageWorkbench.actions.resumeSkipped', '恢复并重新生成') : t('mainImageWorkbench.actions.skipItem', '跳过这个商品')}
    </button>
  )
}
