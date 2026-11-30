import { useTranslation } from 'react-i18next'
import type {
  PublishListingField,
  PublishListingOptions,
  PublishListingSelection,
  PublishSkuMapping,
} from '../../api'

const fieldClass = 'w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white'

const shelfLabels = { instock: 'publishListing.shelf_instock', onsale: 'publishListing.shelf_onsale' } as const

function shelfLabelKey(value: unknown) {
  return value === 'instock' || value === 'onsale' ? shelfLabels[value] : null
}

export function PublishShelfStatus({ listing }: { listing: unknown }) {
  const { t } = useTranslation()
  if (!listing || typeof listing !== 'object' || !('shelf_status' in listing)) return null
  const key = shelfLabelKey(listing.shelf_status)
  return key && <div>{t('publishListing.shelf_status')}: {t(key)}</div>
}

export function PublishListingSettings({
  options, selection, mapping, onChoice, onMap, onCategory,
}: {
  options: PublishListingOptions
  onCategory: (category: PublishListingOptions['category_options'][number]) => void
  selection: PublishListingSelection
  mapping: PublishSkuMapping
  onChoice: (field: PublishListingField, value: string | string[]) => void
  onMap: (pid: string, key: string, value: string) => void
}) {
  const { t } = useTranslation()
  return (
    <>
      {options.category_options.length > 0 && (
        <label className="block space-y-1">
          <span>{t('publishListing.category')}</span>
          <select className={fieldClass} value="" onChange={e => {
            const selected = options.category_options.find(row => row.id === e.target.value)
            if (selected) onCategory(selected)
          }}>
            <option value="">{t('publishListing.choose')}</option>
            {options.category_options.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
          </select>
        </label>
      )}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
        {(Object.keys(options.listing) as PublishListingField[]).map(field => {
          const control = options.listing[field]
          if (!control || (field === 'shelf_status' && control.options.length === 0)) return null
          const multiple = field === 'delivery' || field === 'shop_category'
          return (
            <label key={field} className="space-y-1">
              <span>{t(`publishListing.${field}`)}</span>
              <select
                className={fieldClass}
                multiple={multiple}
                value={selection[field] ?? (multiple ? [] : '')}
                onChange={e => onChoice(field, multiple
                  ? Array.from(e.currentTarget.selectedOptions, option => option.value)
                  : e.currentTarget.value)}
              >
                {!multiple && <option value="" disabled={field === 'shelf_status'}>{t(control.required || field === 'shelf_status' ? 'publishListing.choose' : 'publishListing.keep')}</option>}
                {control.options.map(row => {
                  const key = field === 'shelf_status' ? shelfLabelKey(row.value) : null
                  return <option key={row.value} value={row.value}>{key ? t(key) : row.label}</option>
                })}
              </select>
            </label>
          )
        })}
      </div>
      {options.sku.groups.length > 0 && (
        <fieldset className="p-2 border border-gray-200 rounded space-y-2">
          <legend>{t('publishListing.sku')}</legend>
          {options.sku.groups.map(group => {
            const explicit = mapping[group.pid]
            const pid = explicit?.pid || group.dst_pid || ''
            return (
              <div key={group.pid} className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                <label className="space-y-1">
                  <span>{group.name || group.pid}</span>
                  <select className={fieldClass} value={pid} onChange={e => onMap(group.pid, 'pid', e.target.value)}>
                    <option value="">{t('publishListing.unmatched')}</option>
                    {options.sku.prop_options.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
                  </select>
                </label>
                {group.values.map(value => {
                  const key = `vid:${value.vid}`
                  return (
                    <label key={key} className="space-y-1">
                      <span>{value.name || value.vid}</span>
                      <select
                        className={fieldClass}
                        value={explicit?.[key] || (pid === group.dst_pid ? value.dst_vid || '' : '')}
                        onChange={e => onMap(group.pid, key, e.target.value)}
                      >
                        <option value="">{t('publishListing.unmatched')}</option>
                        {(options.sku.values_by_pid[pid] || []).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
                      </select>
                    </label>
                  )
                })}
              </div>
            )
          })}
        </fieldset>
      )}
    </>
  )
}

const flags = [
  'NoPcPic', 'NoAppPic', 'AutoClearDescription', 'IsSkuMainPic', 'IsRandomMainImgPos',
  'IsCustomMainImage', 'DeleteMImages', 'IsThreeFourImage',
] as const
const counts = [
  'ReleaseHeaderImgRemove', 'ReleaseFooterImgRemove', 'ReleaseDownloadImgCount',
  'PicUploadPath',
] as const

type ReleaseField = typeof flags[number] | typeof counts[number] | 'CustomMainImages' | 'upload_route'
export type ReleaseImages = Partial<Record<ReleaseField, boolean | string | number | string[]>>

export function PublishImageSettings({ settings, onChange, hasVertical }: {
  settings: ReleaseImages
  onChange: (settings: ReleaseImages) => void
  hasVertical: boolean
}) {
  const { t } = useTranslation()
  const update = (key: ReleaseField, value: ReleaseImages[ReleaseField]) => {
    onChange({ ...settings, [key]: value })
  }
  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs">
      {flags.map(key => (
        <label key={key} className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={Boolean(settings[key] ?? (key === 'IsThreeFourImage' && hasVertical))}
            onChange={e => update(key, e.target.checked)}
          />
          {t(`publishListing.${key}`)}
        </label>
      ))}
      {settings.IsCustomMainImage && (
        <label className="sm:col-span-3 space-y-1">
          <span>{t('publishListing.CustomMainImages')}</span>
          <textarea className={fieldClass} onChange={e => update('CustomMainImages', e.target.value)} />
        </label>
      )}
      {counts.map(key => (
        <label key={key} className="space-y-1">
          <span>{t(`publishListing.${key}`)}</span>
          <input
            type="number" min={0} step={1} className={fieldClass}
            value={String(settings[key] ?? '')}
            onChange={e => update(key, e.target.value === '' ? undefined : Number(e.target.value))}
          />
        </label>
      ))}
      <label className="space-y-1">
        <span>{t('publishListing.upload_route')}</span>
        <select className={fieldClass} value={String(settings.upload_route ?? 0)} onChange={e => update('upload_route', Number(e.target.value))}>
          {['routeRandom', 'routeRegular', 'routeBatch', 'routeMedia', 'routeWangpu'].map((key, index) => (
            <option key={key} value={index} disabled={index > 1}>{t(`publishListing.${key}`)}</option>
          ))}
        </select>
      </label>
    </div>
  )
}
