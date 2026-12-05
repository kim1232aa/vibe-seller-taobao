import { useTranslation } from 'react-i18next'
import { marketGroups } from '../lib/storeMarkets'

export function StoreMarketPicker({ value, toggle }: { value: string[]; toggle: (platform: string) => void }) {
  const { t } = useTranslation()
  return <fieldset className="min-w-0 space-y-2">
    <legend className="text-xs font-medium text-gray-600">{t('settings.storePlatforms')}</legend>
    {Object.entries(marketGroups).map(([group, ids]) => <fieldset key={group} className="min-w-0">
      <legend className="mb-1 text-xs text-gray-500">{t(`settings.marketGroup_${group}`)}</legend>
      <div className="flex flex-wrap gap-1.5">{ids.map(id => <button key={id} type="button" aria-pressed={value.includes(id)} onClick={() => toggle(id)} className={`rounded border px-2.5 py-1 text-xs focus-visible:outline-2 ${value.includes(id) ? 'border-teal-700 bg-teal-700 text-white' : 'border-gray-300 bg-white text-gray-700'}`}>{t(`settings.platform_${id}`)}</button>)}</div>
    </fieldset>)}
    <p className="text-xs text-gray-500">{t('settings.storePlatformsHint')}</p>
  </fieldset>
}
