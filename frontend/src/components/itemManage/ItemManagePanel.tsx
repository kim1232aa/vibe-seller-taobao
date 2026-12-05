import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ActionsPanel } from './ActionsPanel'
import { ExcelPanel } from './ExcelPanel'
import { GuangheCommentsPanel } from './GuangheCommentsPanel'
import { GuangheContentPanel } from './GuangheContentPanel'
import { HealthPanel } from './HealthPanel'
import { PlanReview } from './PlanReview'
import { SentimentPanel } from './SentimentPanel'
import { TitleJevPanel } from './TitleJevPanel'
import { growthApi } from './growthApi'
import type { GrowthCapabilities } from './growthTypes'
import { errorMessage, itemManageApi } from './itemManageApi'
import type { Capabilities, Plan } from './types'

type PanelTab = 'actions' | 'excel' | 'health' | 'titles' | 'guanghe' | 'comments' | 'sentiment'

export function ItemManagePanel({ storeId }: { storeId: string }) {
  return <ItemManageBody key={storeId} storeId={storeId} />
}

function ItemManageBody({ storeId }: { storeId: string }) {
  const { t } = useTranslation()
  const [tab, setTab] = useState<PanelTab>('actions')
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null)
  const [growthCaps, setGrowthCaps] = useState<GrowthCapabilities | null>(null)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const key = `item-manage:${storeId}:plan`
  useEffect(() => {
    let active = true
    void itemManageApi.capabilities(storeId).then(value => { if (active) setCapabilities(value) }).catch(e => { if (active) setError(errorMessage(e)) })
    void growthApi.capabilities(storeId).then(value => { if (active) setGrowthCaps(value) }).catch(() => {})
    const saved = sessionStorage.getItem(key)
    if (saved) void itemManageApi.plan(storeId, saved).then(value => { if (active) setPlan(value) }).catch(e => { if (active) setError(errorMessage(e)) })
    return () => { active = false }
  }, [storeId, key])
  const receivePlan = (value: Plan) => { setPlan(value); sessionStorage.setItem(key, value.id) }
  return <div className="space-y-4 rounded-lg border bg-white p-4 text-sm text-gray-800">
    <div><h2 className="text-lg font-semibold">{t('itemManage.heading', '商品管理')}</h2><p className="mt-1 text-xs text-gray-600">{t('itemManage.intro', '先预览清单，人工确认后执行，再逐件回读。操作使用已绑定店铺的千牛官方页面；遇风控请人工处理。')}</p></div>
    <nav aria-label={t('itemManage.sections', '商品管理功能')} className="flex flex-wrap gap-2 border-b pb-3">
      <button type="button" aria-pressed={tab === 'actions'} disabled={busy} className={`rounded px-3 py-1.5 ${tab === 'actions' ? 'bg-indigo-600 text-white' : 'border'}`} onClick={() => setTab('actions')}>{t('itemManage.actionsTab', '上下架与回收站')}</button>
      <button type="button" aria-pressed={tab === 'excel'} disabled={busy} className={`rounded px-3 py-1.5 ${tab === 'excel' ? 'bg-indigo-600 text-white' : 'border'}`} onClick={() => setTab('excel')}>{t('itemManage.excelTab', 'Excel 批量修改')}</button>
      <button type="button" aria-pressed={tab === 'health'} disabled={busy} className={`rounded px-3 py-1.5 ${tab === 'health' ? 'bg-indigo-600 text-white' : 'border'}`} onClick={() => setTab('health')}>{t('itemManage.healthTab', '滞销候选')}</button>
      <button type="button" aria-pressed={tab === 'titles'} disabled={busy} className={`rounded px-3 py-1.5 ${tab === 'titles' ? 'bg-indigo-600 text-white' : 'border'}`} onClick={() => setTab('titles')}>{t('itemManage.growthTitlesTab', '标题两轮评审')}</button>
      <button type="button" aria-pressed={tab === 'guanghe'} disabled={busy} className={`rounded px-3 py-1.5 ${tab === 'guanghe' ? 'bg-indigo-600 text-white' : 'border'}`} onClick={() => setTab('guanghe')}>{t('itemManage.growthGuangheTab', '光合内容草稿')}</button>
      <button type="button" aria-pressed={tab === 'comments'} disabled={busy} className={`rounded px-3 py-1.5 ${tab === 'comments' ? 'bg-indigo-600 text-white' : 'border'}`} onClick={() => setTab('comments')}>{t('itemManage.growthCommentsTab', '评论巡检回复')}</button>
      <button type="button" aria-pressed={tab === 'sentiment'} disabled={busy} className={`rounded px-3 py-1.5 ${tab === 'sentiment' ? 'bg-indigo-600 text-white' : 'border'}`} onClick={() => setTab('sentiment')}>{t('itemManage.growthSentimentTab', '舆情与反馈')}</button>
    </nav>
    <div hidden={tab !== 'actions'}><ActionsPanel storeId={storeId} onPlan={receivePlan} disabled={busy} /></div>
    <div hidden={tab !== 'excel'}><ExcelPanel storeId={storeId} onPlan={receivePlan} available={capabilities?.excel_available ?? false} disabled={busy} /></div>
    <div hidden={tab !== 'health'}><HealthPanel storeId={storeId} onPlan={receivePlan} disabled={busy} /></div>
    {tab === 'titles' && <TitleJevPanel storeId={storeId} profiles={growthCaps?.ai_profiles ?? []} adapterVerified={growthCaps?.title_cdp_adapter_verified ?? false} disabled={busy} />}
    {tab === 'guanghe' && <GuangheContentPanel storeId={storeId} adapterVerified={growthCaps?.guanghe_publish_adapter_verified ?? false} pillowAvailable={growthCaps?.pillow_available ?? false} disabled={busy} />}
    {tab === 'comments' && <GuangheCommentsPanel storeId={storeId} adapterVerified={growthCaps?.comment_reply_adapter_verified ?? false} disabled={busy} />}
    {tab === 'sentiment' && <SentimentPanel storeId={storeId} disabled={busy} />}
    {capabilities?.warnings.map((warning, index) => <p key={index} className="text-xs text-amber-800">{warning}</p>)}
    {plan && ['actions', 'excel', 'health'].includes(tab) && <PlanReview key={plan.id} storeId={storeId} plan={plan} onPlan={receivePlan} onBusy={setBusy} />}
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </div>
}
