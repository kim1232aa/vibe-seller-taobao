import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from './itemManageApi'
import { growthApi } from './growthApi'
import type {
  GuangheCalendarTemplate,
  GuangheDraft,
  GuangheDraftsResponse,
  TopicType,
} from './growthTypes'

export function GuangheContentPanel({
  storeId,
  adapterVerified,
  pillowAvailable,
  disabled,
}: {
  storeId: string
  adapterVerified: boolean
  pillowAvailable: boolean
  disabled: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  const [calendar, setCalendar] = useState<GuangheCalendarTemplate[]>([])
  const [listData, setListData] = useState<GuangheDraftsResponse | null>(null)
  const [draftId, setDraftId] = useState('')
  const [topicType, setTopicType] = useState<TopicType>('selection')
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [itemIds, setItemIds] = useState('')
  const [topics, setTopics] = useState('')
  const [declaration, setDeclaration] = useState('个人观点，仅供参考')
  const [rejectionReason, setRejectionReason] = useState<'none' | 'marketing' | 'aesthetics' | 'account_abnormal'>('none')
  const [reeditCount, setReeditCount] = useState('0')
  const [pointLabel, setPointLabel] = useState('选型对比要点')
  const [pointDetail, setPointDetail] = useState('')
  const [pointTone, setPointTone] = useState<'good' | 'caution' | 'avoid' | 'neutral'>('good')
  const [activeDraft, setActiveDraft] = useState<GuangheDraft | null>(null)
  const [checkedTitle, setCheckedTitle] = useState(false)
  const [checkedBody, setCheckedBody] = useState(false)
  const [checkedItems, setCheckedItems] = useState(false)
  const [confirmation, setConfirmation] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const working = busy || disabled

  const reload = async () => {
    const [tpl, drafts] = await Promise.all([
      growthApi.guangheTemplates(storeId),
      growthApi.listGuangheDrafts(storeId),
    ])
    setCalendar(tpl.calendar)
    setListData(drafts)
  }

  useEffect(() => {
    let active = true
    void Promise.all([
      growthApi.guangheTemplates(storeId),
      growthApi.listGuangheDrafts(storeId),
    ]).then(([tpl, drafts]) => {
      if (!active) return
      setCalendar(tpl.calendar)
      setListData(drafts)
    }).catch(() => {})
    return () => { active = false }
  }, [storeId])

  const saveDraft = async () => {
    setBusy(true); setError('')
    try {
      const saved = await growthApi.saveGuangheDraft(storeId, {
        ...(draftId ? { draft_id: draftId } : {}),
        topic_type: topicType,
        title,
        body,
        item_ids: itemIds.split(/[\s,，]+/).map(s => s.trim()).filter(Boolean),
        topics: topics.split(/[\s,，]+/).map(s => s.trim()).filter(Boolean),
        creator_declaration: declaration,
        card_points: pointDetail.trim()
          ? [{ label: pointLabel.trim() || '核心要点', detail: pointDetail.trim(), tone: pointTone }]
          : [],
        rejection_reason: rejectionReason,
        reedit_count: Number(reeditCount || 0),
        render_card: pillowAvailable,
      })
      setActiveDraft(saved)
      setDraftId(saved.id)
      setConfirmation('')
      setCheckedTitle(false); setCheckedBody(false); setCheckedItems(false)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const approveDraft = async () => {
    if (!activeDraft) return
    setBusy(true); setError('')
    try {
      const updated = await growthApi.approveGuangheDraft(storeId, activeDraft.id, {
        confirmed: true,
        confirmation,
        checked_title: checkedTitle,
        checked_body: checkedBody,
        checked_items_and_declaration: checkedItems,
      })
      setActiveDraft(updated)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const submitOrReadback = async (kind: 'submit' | 'readback') => {
    if (!activeDraft) return
    setBusy(true); setError('')
    try {
      const updated = kind === 'submit'
        ? await growthApi.submitGuangheDraft(storeId, activeDraft.id)
        : await growthApi.readbackGuangheDraft(storeId, activeDraft.id)
      setActiveDraft(updated)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  return <section className="space-y-3" aria-busy={working}>
    <p className="text-xs text-gray-600">
      {t('itemManage.growthGuangheIntro', '按 4:3:2:1（选型/科普/避坑/日常）制作纯知识正文，正文零硬广零联系方式，仅通过「关联商品」挂链接；PC 端光合 2.0 发布后不可编辑，提交前须核对三要素。')}
    </p>
    {!adapterVerified && (
      <p role="status" className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
        {t('itemManage.growthGuangheAdapterNote', '说明：PC 端光合发布页表单控件尚未在真实店铺核实，已提供红线检测、1440×1440 白底知识图卡生成、内容包下载及本店页面回读核验。')}
      </p>
    )}
    {listData && (
      <div className="flex flex-wrap gap-3 rounded border bg-gray-50 p-2 text-xs">
        {listData.balance.breakdown.map(b => (
          <span key={b.topic_type}>
            {b.label}：{b.count} 篇（{Math.round(b.actual_ratio * 100)}% / 目标 {Math.round(b.target_ratio * 100)}%）
          </span>
        ))}
      </div>
    )}
    {calendar.length > 0 && (
      <div className="flex flex-wrap gap-2 text-xs">
        <span className="self-center text-gray-600">选题日历模板：</span>
        {calendar.slice(0, 4).map(tpl => (
          <button
            key={`${tpl.week}-${tpl.day}`}
            type="button"
            disabled={working}
            onClick={() => { setTopicType(tpl.topic_type); setTitle(tpl.title); setPointDetail(tpl.outline) }}
            className="rounded border px-2 py-1 hover:bg-gray-50"
          >
            {tpl.week}{tpl.day}·{tpl.title.slice(0, 12)}
          </button>
        ))}
      </div>
    )}

    <div className="grid gap-3 sm:grid-cols-2">
      <label htmlFor={`${id}-topic`} className="grid gap-1">{t('itemManage.growthTopicType', '选题分类')}
        <select id={`${id}-topic`} value={topicType} onChange={e => setTopicType(e.target.value as TopicType)} disabled={working} className="rounded border p-1.5">
          <option value="selection">选型指南 (40%)</option>
          <option value="science">参数科普 (30%)</option>
          <option value="pitfall">场景/避坑 (20%)</option>
          <option value="daily">日常/实拍 (10%)</option>
        </select>
      </label>
      <label htmlFor={`${id}-title`} className="grid gap-1">{t('itemManage.growthPostTitle', '光合标题')}
        <input id={`${id}-title`} value={title} onChange={e => setTitle(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
    </div>
    <label htmlFor={`${id}-body`} className="grid gap-1">
      <span>{t('itemManage.growthPostBody', '纯知识正文')}（{body.length}/1000）</span>
      <textarea id={`${id}-body`} rows={4} value={body} onChange={e => setBody(e.target.value)} disabled={working} className="rounded border p-2 text-xs" />
    </label>
    <div className="grid gap-3 sm:grid-cols-3">
      <label htmlFor={`${id}-items`} className="grid gap-1">{t('itemManage.growthAssocItems', '关联商品 ID（逗号分隔）')}
        <input id={`${id}-items`} value={itemIds} onChange={e => setItemIds(e.target.value)} disabled={working} placeholder="100000000001" className="rounded border p-1.5 font-mono" />
      </label>
      <label htmlFor={`${id}-topics`} className="grid gap-1">{t('itemManage.growthTopics', '话题标签')}
        <input id={`${id}-topics`} value={topics} onChange={e => setTopics(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-decl`} className="grid gap-1">{t('itemManage.growthDecl', '创作者声明')}
        <input id={`${id}-decl`} value={declaration} onChange={e => setDeclaration(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
    </div>
    <div className="grid gap-3 sm:grid-cols-3">
      <label htmlFor={`${id}-pt-label`} className="grid gap-1">{t('itemManage.growthCardLabel', '图卡要点标题')}
        <input id={`${id}-pt-label`} value={pointLabel} onChange={e => setPointLabel(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-pt-detail`} className="grid gap-1">{t('itemManage.growthCardDetail', '图卡说明（1440×1440）')}
        <input id={`${id}-pt-detail`} value={pointDetail} onChange={e => setPointDetail(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-pt-tone`} className="grid gap-1">{t('itemManage.growthCardTone', '三态色标注')}
        <select id={`${id}-pt-tone`} value={pointTone} onChange={e => setPointTone(e.target.value as typeof pointTone)} disabled={working} className="rounded border p-1.5">
          <option value="good">适用（绿）</option>
          <option value="caution">谨慎（橙）</option>
          <option value="avoid">禁用（红）</option>
          <option value="neutral">中性要点（蓝）</option>
        </select>
      </label>
    </div>
    <div className="grid gap-3 sm:grid-cols-2">
      <label htmlFor={`${id}-reject`} className="grid gap-1">{t('itemManage.growthRejReason', '历史驳回诊断')}
        <select id={`${id}-reject`} value={rejectionReason} onChange={e => setRejectionReason(e.target.value as typeof rejectionReason)} disabled={working} className="rounded border p-1.5">
          <option value="none">首稿/正常</option>
          <option value="marketing">含过多营销及商业信息</option>
          <option value="aesthetics">基础美观不达标</option>
          <option value="account_abnormal">账号处于异常状态（立即停投）</option>
        </select>
      </label>
      <label htmlFor={`${id}-reedit`} className="grid gap-1">{t('itemManage.growthReeditCount', '已编辑重提次数')}
        <input id={`${id}-reedit`} type="number" min="0" value={reeditCount} onChange={e => setReeditCount(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
    </div>
    <button type="button" disabled={working} onClick={() => void saveDraft()} className="rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50">
      {t('itemManage.growthSaveLintCard', '保存并红线检测 / 生成图卡')}
    </button>

    {activeDraft && (
      <div className="space-y-2 rounded border border-indigo-200 bg-indigo-50/30 p-3 text-xs">
        <div className="font-medium">
          草稿 {activeDraft.id} · 状态：{activeDraft.state} · 红线检测：{activeDraft.lint.passed ? '通过' : '未通过'}
        </div>
        {activeDraft.lint.errors.map((err, i) => <div key={i} className="text-rose-700">{err}</div>)}
        {activeDraft.lint.warnings.map((w, i) => <div key={i} className="text-amber-800">{w}</div>)}
        {activeDraft.has_card && (
          <div className="flex flex-wrap items-center gap-3">
            <a href={growthApi.guangheCardUrl(storeId, activeDraft.id)} target="_blank" rel="noreferrer" className="rounded border bg-white px-2 py-1 text-indigo-700 underline">
              查看 1440×1440 知识图卡
            </a>
            <a href={growthApi.guangheBundleUrl(storeId, activeDraft.id)} className="rounded border bg-white px-2 py-1 text-indigo-700 underline">
              下载光合发布包 (.zip)
            </a>
          </div>
        )}
        {activeDraft.state === 'reviewed' && activeDraft.lint.passed && (
          <div className="space-y-2 rounded border border-amber-200 bg-amber-50 p-2">
            <label className="flex items-center gap-2"><input type="checkbox" checked={checkedTitle} onChange={e => setCheckedTitle(e.target.checked)} />已核对标题与选题</label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={checkedBody} onChange={e => setCheckedBody(e.target.checked)} />已核对正文纯知识且字数与 0/1000 一致</label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={checkedItems} onChange={e => setCheckedItems(e.target.checked)} />已核对关联商品与创作者声明（非定时发布）</label>
            <div>输入确认文字：<span className="font-mono font-medium">{activeDraft.confirmation}</span></div>
            <label htmlFor={`${id}-approve`} className="sr-only">{t('itemManage.typeConfirmation', '输入确认文字')}</label>
            <input id={`${id}-approve`} value={confirmation} onChange={e => setConfirmation(e.target.value)} disabled={working} className="w-full rounded border bg-white p-1.5" />
            <button type="button" disabled={working || confirmation !== activeDraft.confirmation || !checkedTitle || !checkedBody || !checkedItems} onClick={() => void approveDraft()} className="rounded bg-rose-700 px-3 py-1.5 text-white disabled:opacity-50">
              {t('itemManage.growthApproveDraft', '人审确认光合草稿')}
            </button>
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          {activeDraft.state === 'approved' && (
            <button type="button" disabled={working} onClick={() => void submitOrReadback('submit')} className="rounded border bg-white px-3 py-1.5 disabled:opacity-50">
              {t('itemManage.growthSubmitGuanghe', '走本店光合页提交')}
            </button>
          )}
          <button type="button" disabled={working} onClick={() => void submitOrReadback('readback')} className="rounded border bg-white px-3 py-1.5 disabled:opacity-50">
            {t('itemManage.growthReadbackGuanghe', '从本店光合页回读核验')}
          </button>
        </div>
        {activeDraft.readback && (
          <div className="rounded border bg-white p-2">
            回读地址：{activeDraft.readback.url} · 状态：{activeDraft.readback.status_text} · 标题命中：{activeDraft.readback.found ? '是' : '未确认'}
            {activeDraft.readback.account_abnormal && ' · 检测到账号异常提示！'}
          </div>
        )}
      </div>
    )}

    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
