import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { PriceWatchForm } from './PriceWatchForm'
import { priceWatchApi } from './priceWatchApi'
import type { NotificationBot, PriceAlert, PriceSample, PriceWatch, WatchSettings } from './priceWatchApi'

export function PriceWatchPanel() {
  const { t } = useTranslation()
  const [watches, setWatches] = useState<PriceWatch[]>([])
  const [alerts, setAlerts] = useState<PriceAlert[]>([])
  const [bots, setBots] = useState<NotificationBot[]>([])
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [editing, setEditing] = useState<PriceWatch | null | undefined>(undefined)
  const [history, setHistory] = useState<{ watch: PriceWatch; items: PriceSample[] } | null>(null)

  const reload = useCallback(async (signal?: AbortSignal) => {
    const [nextWatches, nextAlerts, nextBots] = await Promise.all([
      priceWatchApi.list(), priceWatchApi.alerts(), priceWatchApi.bots(),
    ])
    if (signal?.aborted) return
    setWatches(nextWatches.items)
    setAlerts(nextAlerts.items)
    setBots(nextBots.items)
    setLoading(false)
  }, [])

  useEffect(() => {
    const ctrl = new AbortController()
    void reload(ctrl.signal).catch(e => {
      if (!ctrl.signal.aborted) {
        setError(e instanceof Error ? e.message : String(e))
        setLoading(false)
      }
    })
    return () => ctrl.abort()
  }, [reload])

  async function act(action: () => Promise<unknown>) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await action()
      try { await reload() } catch {
        setError(t('priceWatch.refreshFailed', '操作已接受，列表刷新失败，请点击刷新；无需重复提交。'))
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  async function save(values: WatchSettings & { url: string }) {
    await act(async () => {
      if (editing) {
        await priceWatchApi.update(editing.id, {
          label: values.label,
          threshold_percent: values.threshold_percent,
          interval_minutes: values.interval_minutes,
          price_selector: values.price_selector,
          notify_bot_id: values.notify_bot_id,
        })
      } else {
        await priceWatchApi.create(values)
      }
      setEditing(undefined)
    })
  }

  const button = 'rounded border border-gray-300 px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50 disabled:opacity-50'
  const date = (value: string | null) => value ? new Date(value).toLocaleString() : '—'

  return (
    <section className="h-full overflow-auto bg-gray-50 p-4 sm:p-6 space-y-4" aria-label={t('priceWatch.title', '竞品价格只读监控')}>
      <div className="flex flex-wrap justify-between items-start gap-3">
        <div>
          <h1 className="text-xl font-semibold text-gray-900">{t('priceWatch.title', '竞品价格只读监控')}</h1>
          <p className="mt-1 text-sm text-gray-600">{t('priceWatch.description', '逐个查看公开商品价格，与上次成功记录比较；绝对涨跌幅严格超过阈值时预警。遇滑块或验证页暂停，等待人工处理。')}</p>
        </div>
        <div className="flex gap-2">
          <button className={button} disabled={busy} onClick={() => void act(() => reload())}>{t('priceWatch.refresh', '刷新')}</button>
          <button className={button} disabled={busy} onClick={() => setEditing(null)}>{t('priceWatch.new', '新增监控')}</button>
        </div>
      </div>
      {error && <p role="alert" className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</p>}
      {notice && <p role="status" className="rounded border border-blue-200 bg-blue-50 p-3 text-sm text-blue-800">{notice}</p>}
      {editing !== undefined && <PriceWatchForm key={editing?.id ?? 'new'} watch={editing} bots={bots} busy={busy} onSave={save} onCancel={() => setEditing(undefined)} />}
      <div className="overflow-x-auto rounded-lg border border-gray-200 bg-white">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">{t('priceWatch.watches', '商品价格监控列表')}</caption>
          <thead className="bg-gray-100 text-gray-600"><tr>
            <th scope="col" className="p-3">{t('priceWatch.product', '商品')}</th>
            <th scope="col" className="p-3">{t('priceWatch.price', '最近价格')}</th>
            <th scope="col" className="p-3">{t('priceWatch.rule', '监控规则')}</th>
            <th scope="col" className="p-3">{t('priceWatch.status', '状态')}</th>
            <th scope="col" className="p-3">{t('priceWatch.actions', '操作')}</th>
          </tr></thead>
          <tbody>{watches.map(watch => <tr key={watch.id} className="border-t border-gray-100">
            <th scope="row" className="p-3 font-medium"><a href={watch.url} target="_blank" rel="noreferrer" className="text-orange-700 underline">{watch.label || watch.url}</a></th>
            <td className="p-3 tabular-nums">{watch.last_price ?? '—'}<div className="text-xs text-gray-500">{date(watch.last_checked_at)}</div></td>
            <td className="p-3 whitespace-nowrap">&gt; {watch.threshold_percent}% · {watch.interval_minutes} {t('priceWatch.minutes', '分钟')}</td>
            <td className="p-3">{watch.status === 'human_required' ? t('priceWatch.human', '待人工验证') : watch.paused ? t('priceWatch.paused', '已暂停') : watch.status === 'error' ? t('priceWatch.failed', '采集失败') : watch.status === 'ok' ? t('priceWatch.normal', '正常') : t('priceWatch.pending', '待采集')}<p className="max-w-xs text-xs text-red-700">{watch.last_error}</p></td>
            <td className="p-3"><div className="flex flex-wrap gap-2">
              <button className={button} disabled={busy || watch.paused} onClick={() => void act(() => priceWatchApi.check(watch.id))}>{t('priceWatch.check', '立即检查')}</button>
              <button className={button} disabled={busy} onClick={() => setEditing(watch)}>{t('priceWatch.edit', '编辑设置')}</button>
              <button className={button} disabled={busy} onClick={() => void act(async () => setHistory({ watch, items: (await priceWatchApi.history(watch.id)).items }))}>{t('priceWatch.history', '历史台账')}</button>
              {watch.status === 'human_required' && <button className={button} disabled={busy} onClick={() => void act(async () => setNotice((await priceWatchApi.humanPage(watch.id)).message))}>{t('priceWatch.openHuman', '打开验证页')}</button>}
              <button className={button} disabled={busy} onClick={() => void act(() => priceWatchApi.update(watch.id, { paused: !watch.paused }))}>{watch.paused ? t('priceWatch.resume', '人工处理后恢复') : t('priceWatch.pause', '暂停')}</button>
            </div></td>
          </tr>)}</tbody>
        </table>
        {!watches.length && <p className="p-4 text-sm text-gray-500">{loading ? t('priceWatch.loading', '正在读取台账…') : t('priceWatch.empty', '暂无监控，请添加单个商品链接。')}</p>}
      </div>
      {history && <section aria-label={t('priceWatch.ledger', '价格台账')} className="rounded-lg border border-gray-200 bg-white p-4">
        <h2 className="font-semibold">{t('priceWatch.ledger', '价格台账')} · {history.watch.label}</h2>
        <ul className="mt-2 space-y-1 text-sm">{history.items.map((sample, index) => <li key={index} className="flex flex-wrap gap-4"><time>{date(sample.observed_at)}</time><span className="tabular-nums">{sample.price}</span><span className="text-gray-500">{sample.basis}</span>{sample.screenshot_id && <a href={priceWatchApi.screenshot(history.watch.id, sample.screenshot_id)} target="_blank" rel="noreferrer" className="text-orange-700 underline">{t('priceWatch.screenshot', '页面截图')}</a>}</li>)}</ul>
      </section>}
      <section className="rounded-lg border border-gray-200 bg-white p-4" aria-label={t('priceWatch.alerts', '价格预警')}>
        <h2 className="font-semibold">{t('priceWatch.alerts', '价格预警')}</h2>
        {!alerts.length && <p className="mt-2 text-sm text-gray-500">{t('priceWatch.noAlerts', '暂无超阈值预警')}</p>}
        <ul className="divide-y divide-gray-100">{alerts.map(alert => <li key={alert.id} className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
          <span>{alert.label} · {alert.old_price} → {alert.new_price} ({alert.change_percent}%)</span>
          <span>{alert.notification_status === 'failed' ? t('priceWatch.notifyFailed', '通知发送失败') : alert.notification_status === 'sent' ? t('priceWatch.notified', '通知已发送') : t('priceWatch.listOnly', '仅在预警列表显示')}</span>
          <button className={button} disabled={busy || alert.acknowledged} onClick={() => void act(() => priceWatchApi.acknowledge(alert.id))}>{alert.acknowledged ? t('priceWatch.acknowledged', '已读') : t('priceWatch.acknowledge', '标为已读')}</button>
        </li>)}</ul>
      </section>
    </section>
  )
}
