import { useId, useState } from 'react'
import type { FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type { NotificationBot, PriceWatch, WatchSettings } from './priceWatchApi'

export function PriceWatchForm({ watch, bots, busy, onSave, onCancel }: {
  watch: PriceWatch | null
  bots: NotificationBot[]
  busy: boolean
  onSave: (settings: WatchSettings & { url: string }) => Promise<void>
  onCancel: () => void
}) {
  const { t } = useTranslation()
  const id = useId()
  const [url, setUrl] = useState(watch?.url ?? '')
  const [label, setLabel] = useState(watch?.label ?? '')
  const [threshold, setThreshold] = useState(watch?.threshold_percent ?? '5')
  const [interval, setInterval] = useState(watch?.interval_minutes ?? 60)
  const [selector, setSelector] = useState(watch?.price_selector ?? '')
  const [bot, setBot] = useState(watch?.notify_bot_id ?? '')
  const input = 'mt-1 w-full rounded border border-gray-300 bg-white px-3 py-2 text-sm text-gray-900'

  async function submit(event: FormEvent) {
    event.preventDefault()
    await onSave({ url, label, threshold_percent: threshold, interval_minutes: interval, price_selector: selector, notify_bot_id: bot })
  }

  return (
    <form aria-label={t('priceWatch.settings', '监控设置')} onSubmit={submit} className="space-y-3 rounded-lg border border-gray-200 bg-gray-50 p-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <label htmlFor={`${id}-url`} className="text-sm text-gray-700">
          {t('priceWatch.url', '买家端商品链接')}
          <input id={`${id}-url`} type="url" required disabled={!!watch || busy} value={url} onChange={e => setUrl(e.target.value)} className={input} placeholder="https://item.taobao.com/item.htm?id=100000000001" />
        </label>
        <label htmlFor={`${id}-label`} className="text-sm text-gray-700">
          {t('priceWatch.label', '监控备注（含规格）')}
          <input id={`${id}-label`} maxLength={120} value={label} disabled={busy} onChange={e => setLabel(e.target.value)} className={input} />
        </label>
        <label htmlFor={`${id}-threshold`} className="text-sm text-gray-700">
          {t('priceWatch.threshold', '预警阈值（%）')}
          <input id={`${id}-threshold`} type="number" min="0.01" max="1000" step="0.01" required value={threshold} disabled={busy} onChange={e => setThreshold(e.target.value)} className={input} />
        </label>
        <label htmlFor={`${id}-interval`} className="text-sm text-gray-700">
          {t('priceWatch.interval', '检查间隔（分钟）')}
          <input id={`${id}-interval`} type="number" min="1" max="10080" step="1" required value={interval} disabled={busy} onChange={e => setInterval(Number(e.target.value))} className={input} />
        </label>
        <label htmlFor={`${id}-selector`} className="text-sm text-gray-700">
          {t('priceWatch.selector', '价格 CSS 选择器（可选）')}
          <input id={`${id}-selector`} maxLength={500} value={selector} disabled={busy} onChange={e => setSelector(e.target.value)} className={input} />
        </label>
        <label htmlFor={`${id}-bot`} className="text-sm text-gray-700">
          {t('priceWatch.bot', '通知机器人')}
          <select id={`${id}-bot`} value={bot} disabled={busy} onChange={e => setBot(e.target.value)} className={input}>
            <option value="">{t('priceWatch.listOnly', '仅在预警列表显示')}</option>
            {bots.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
      </div>
      <p className="text-xs text-gray-600">{t('priceWatch.basisHint', '请固定商品规格和价格位置；变更价格选择器后，会从下一次采集重新建立比较基准。')}</p>
      <div className="flex gap-2">
        <button type="submit" disabled={busy} className="rounded bg-orange-600 px-4 py-2 text-sm text-white disabled:opacity-50">{watch ? t('priceWatch.save', '保存设置') : t('priceWatch.add', '添加监控')}</button>
        <button type="button" disabled={busy} onClick={onCancel} className="rounded border border-gray-300 px-4 py-2 text-sm">{t('priceWatch.cancel', '取消')}</button>
      </div>
    </form>
  )
}
