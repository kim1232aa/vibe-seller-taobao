import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from './itemManageApi'
import { downloadTextFile, growthApi } from './growthApi'
import type {
  AIProfileOption,
  TitleExportPayload,
  TitlePlan,
  TitlePrepareResponse,
} from './growthTypes'

export function TitleJevPanel({
  storeId,
  profiles,
  adapterVerified,
  disabled,
}: {
  storeId: string
  profiles: AIProfileOption[]
  adapterVerified: boolean
  disabled: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  const [itemId, setItemId] = useState('')
  const [currentTitle, setCurrentTitle] = useState('')
  const [candidateB, setCandidateB] = useState('')
  const [candidateC, setCandidateC] = useState('')
  const [coreKeyword, setCoreKeyword] = useState('')
  const [guideTitle, setGuideTitle] = useState('')
  const [totalSales, setTotalSales] = useState('')
  const [sales30d, setSales30d] = useState('')
  const [attributes, setAttributes] = useState('')
  const [competitors, setCompetitors] = useState('')
  const [onSaleText, setOnSaleText] = useState('')
  const [recentIds, setRecentIds] = useState('')
  const [profileId, setProfileId] = useState(() => profiles.find(p => p.usable)?.id ?? '')
  const [prepared, setPrepared] = useState<TitlePrepareResponse | null>(null)
  const [plan, setPlan] = useState<TitlePlan | null>(null)
  const [exported, setExported] = useState<TitleExportPayload | null>(null)
  const [confirmation, setConfirmation] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const working = busy || disabled

  const buildPayload = () => {
    const items = itemId.trim() && currentTitle.trim()
      ? [{
          item_id: itemId.trim(),
          current_title: currentTitle.trim(),
          guide_title: guideTitle.trim(),
          core_keyword: coreKeyword.trim(),
          attributes: attributes.trim(),
          total_sales: totalSales !== '' ? Number(totalSales) : null,
          sales_30d: sales30d !== '' ? Number(sales30d) : null,
          competitor_titles: competitors.split(/\n+/).map(s => s.trim()).filter(Boolean),
          candidate_titles: [candidateB.trim(), candidateC.trim()].filter(Boolean),
        }]
      : []
    return {
      on_sale_text: onSaleText,
      items,
      recently_optimized_ids: recentIds.split(/[\s,，]+/).map(s => s.trim()).filter(Boolean),
      batch_limit: 10,
      ...(profileId ? { profile_id: profileId } : {}),
    }
  }

  const runPrepare = async () => {
    setBusy(true); setError('')
    try {
      setPrepared(await growthApi.prepareTitles(storeId, buildPayload()))
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const runJudge = async () => {
    setBusy(true); setError(''); setExported(null)
    try {
      const nextPlan = await growthApi.judgeTitles(storeId, buildPayload())
      setPlan(nextPlan)
      setConfirmation('')
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const confirmPlan = async () => {
    if (!plan) return
    setBusy(true); setError('')
    try { setPlan(await growthApi.confirmTitlePlan(storeId, plan.id, confirmation)) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const exportPlan = async () => {
    if (!plan) return
    setBusy(true); setError('')
    try { setExported(await growthApi.exportTitlePlan(storeId, plan.id)) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const executeOrReadback = async (kind: 'execute' | 'readback') => {
    if (!plan) return
    setBusy(true); setError('')
    try {
      const next = kind === 'execute'
        ? await growthApi.executeTitlePlan(storeId, plan.id)
        : await growthApi.readbackTitlePlan(storeId, plan.id)
      setPlan(next)
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  return <section className="space-y-3" aria-busy={working}>
    <p className="text-xs text-gray-600">
      {t('itemManage.growthTitlesIntro', '按累计销量排序并过滤运费补差/赠品/专拍及近期已改商品；先用 60 字节与六段式校验，再由 Jev 两轮结构化判断（任一票置信度 < 0.5 触发前两名取舍复判，不通过则拦截维持）。')}
    </p>
    {!adapterVerified && (
      <p role="status" className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
        {t('itemManage.growthTitleAdapterNote', '说明：千牛 v2 编辑页标题直写选择器尚未在真实店铺核实，评审确认后请导出台账或使用「Excel 批量修改」官方导入并回读。')}
      </p>
    )}
    <div className="grid gap-3 sm:grid-cols-3">
      <label htmlFor={`${id}-item-id`} className="grid gap-1">{t('itemManage.growthItemId', '商品 ID')}
        <input id={`${id}-item-id`} value={itemId} onChange={e => setItemId(e.target.value)} disabled={working} placeholder="100000000001" className="rounded border p-1.5 font-mono" />
      </label>
      <label htmlFor={`${id}-core`} className="grid gap-1">{t('itemManage.growthCoreKw', '核心词（须在前 16 汉字）')}
        <input id={`${id}-core`} value={coreKeyword} onChange={e => setCoreKeyword(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-profile`} className="grid gap-1">{t('itemManage.growthAiProfile', '评审 AI 配置')}
        <select id={`${id}-profile`} value={profileId} onChange={e => setProfileId(e.target.value)} disabled={working} className="rounded border p-1.5">
          <option value="">{t('itemManage.growthDefaultProfile', '系统默认配置')}</option>
          {profiles.map(p => (
            <option key={p.id} value={p.id}>
              {p.name} ({p.usable ? p.host : `不可用: ${p.reason}`})
            </option>
          ))}
        </select>
      </label>
    </div>
    <div className="grid gap-3 sm:grid-cols-2">
      <label htmlFor={`${id}-cur-title`} className="grid gap-1">{t('itemManage.growthCurTitle', '现标题（对照组 A）')}
        <input id={`${id}-cur-title`} value={currentTitle} onChange={e => setCurrentTitle(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-guide`} className="grid gap-1">{t('itemManage.growthGuideTitle', '导购标题（≤ 15 汉字）')}
        <input id={`${id}-guide`} value={guideTitle} onChange={e => setGuideTitle(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-cand-b`} className="grid gap-1">{t('itemManage.growthCandB', '候选标题 B')}
        <input id={`${id}-cand-b`} value={candidateB} onChange={e => setCandidateB(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-cand-c`} className="grid gap-1">{t('itemManage.growthCandC', '候选标题 C')}
        <input id={`${id}-cand-c`} value={candidateC} onChange={e => setCandidateC(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-total-sales`} className="grid gap-1">{t('itemManage.growthTotalSales', '累计销量')}
        <input id={`${id}-total-sales`} type="number" min="0" value={totalSales} onChange={e => setTotalSales(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-sales-30d`} className="grid gap-1">{t('itemManage.growthSales30d', '30 日销量')}
        <input id={`${id}-sales-30d`} type="number" min="0" value={sales30d} onChange={e => setSales30d(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
    </div>
    <div className="grid gap-3 sm:grid-cols-2">
      <label htmlFor={`${id}-attrs`} className="grid gap-1">{t('itemManage.growthAttrs', '核实属性 / SKU 实词')}
        <input id={`${id}-attrs`} value={attributes} onChange={e => setAttributes(e.target.value)} disabled={working} placeholder="材质=304不锈钢, 场景=实验室" className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-recent`} className="grid gap-1">{t('itemManage.growthRecentIds', '台账近期已改 ID（逗号分隔去重）')}
        <input id={`${id}-recent`} value={recentIds} onChange={e => setRecentIds(e.target.value)} disabled={working} className="rounded border p-1.5 font-mono" />
      </label>
    </div>
    <div className="grid gap-3 sm:grid-cols-2">
      <label htmlFor={`${id}-comps`} className="grid gap-1">{t('itemManage.growthCompetitors', '首屏竞品标题（每行一条，可选）')}
        <textarea id={`${id}-comps`} rows={2} value={competitors} onChange={e => setCompetitors(e.target.value)} disabled={working} className="rounded border p-1.5 text-xs" />
      </label>
      <label htmlFor={`${id}-onsale`} className="grid gap-1">{t('itemManage.growthOnSaleDump', '或粘贴 SellManage 在售文本批量建队')}
        <textarea id={`${id}-onsale`} rows={2} value={onSaleText} onChange={e => setOnSaleText(e.target.value)} disabled={working} className="rounded border p-1.5 text-xs" />
      </label>
    </div>
    <div className="flex flex-wrap gap-2">
      <button type="button" disabled={working} onClick={() => void runPrepare()} className="rounded border px-3 py-1.5 disabled:opacity-50">
        {t('itemManage.growthPrepareTitles', '预筛选与 60 字节校验')}
      </button>
      <button type="button" disabled={working} onClick={() => void runJudge()} className="rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50">
        {t('itemManage.growthRunJev', '运行两轮 Jev 评审')}
      </button>
    </div>

    {prepared && (
      <div className="space-y-2 rounded border bg-gray-50 p-3 text-xs">
        <div>
          {t('itemManage.growthPreparedSummary', '入队 {{queued}} 件 · 跳过 {{skipped}} 件（累计榜首: {{totalTop}} / 30日榜首: {{d30Top}}）', {
            queued: prepared.queued_count,
            skipped: prepared.skipped_count,
            totalTop: prepared.sales_leaders.total_sales_top ?? '—',
            d30Top: prepared.sales_leaders.sales_30d_top ?? '—',
          })}
        </div>
        {prepared.skipped.map(s => (
          <div key={s.item_id} className="text-amber-800">跳过 {s.item_id}（{s.title}）：{s.reason}</div>
        ))}
        {prepared.queue.map(entry => (
          <div key={entry.item.item_id} className="rounded border bg-white p-2">
            <div className="font-medium">{entry.item.item_id} · {entry.sales_label} · 现 {entry.current_bytes}/60B</div>
            <ul className="mt-1 space-y-1">
              {entry.options.map(opt => (
                <li key={opt.key} className={opt.ok ? 'text-gray-700' : 'text-rose-700'}>
                  [{opt.key}] {opt.title}（{opt.byte_len}/60B，移动首屏：{opt.mobile_preview}）
                  {opt.errors.length > 0 && ` 错误：${opt.errors.join('；')}`}
                  {opt.warnings.length > 0 && ` 提示：${opt.warnings.join('；')}`}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    )}

    {plan && (
      <div className="space-y-3 rounded border border-indigo-200 bg-indigo-50/30 p-3 text-xs">
        <div className="font-medium">
          计划 {plan.id} · 状态：{plan.state} · 通过闸门 {plan.approved_count} 件 / 拦截维持 {plan.hold_count} 件
        </div>
        <div className="space-y-2">
          {plan.decisions.map(d => (
            <div key={d.item_id} className="rounded border bg-white p-2">
              <div className="flex flex-wrap justify-between gap-2 font-medium">
                <span>{d.item_id} · {d.sales_label}</span>
                <span className={d.gate === 'approve_candidate' ? 'text-emerald-700' : 'text-amber-800'}>
                  {d.gate === 'approve_candidate' ? `通过 [${d.chosen_key}]` : '拦截维持'} · 标题置信 {d.final_title_confidence.toFixed(2)} / 执行置信 {d.final_execute_confidence.toFixed(2)}
                </span>
              </div>
              <div className="mt-1">旧标题（{d.old_bytes}B）：{d.old_title}</div>
              <div>评审结果（{d.chosen_bytes}B）：{d.chosen_title}</div>
              {d.recheck_triggered && (
                <div className="text-indigo-700">已触发第 2 轮低置信定向复判（对照：{d.recheck_top2.join(' vs ')}）</div>
              )}
              <div className="text-gray-600">{d.gate_reason}</div>
            </div>
          ))}
        </div>
        {plan.state === 'preview' && plan.approved_count > 0 && (
          <div className="space-y-2 rounded border border-amber-200 bg-amber-50 p-2">
            <div>输入确认文字：<span className="font-mono font-medium">{plan.confirmation}</span></div>
            <label htmlFor={`${id}-confirm`} className="sr-only">{t('itemManage.typeConfirmation', '输入确认文字')}</label>
            <input id={`${id}-confirm`} value={confirmation} onChange={e => setConfirmation(e.target.value)} disabled={working} className="w-full rounded border bg-white p-1.5" />
            <button type="button" disabled={working || confirmation !== plan.confirmation} onClick={() => void confirmPlan()} className="rounded bg-rose-700 px-3 py-1.5 text-white disabled:opacity-50">
              {t('itemManage.growthConfirmTitlePlan', '人工确认标题计划')}
            </button>
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          <button type="button" disabled={working} onClick={() => void exportPlan()} className="rounded border bg-white px-3 py-1.5 disabled:opacity-50">
            {t('itemManage.growthExportTitles', '生成台账与 Excel 差异')}
          </button>
          {plan.state === 'confirmed' && (
            <button type="button" disabled={working} onClick={() => void executeOrReadback('execute')} className="rounded border bg-white px-3 py-1.5 disabled:opacity-50">
              {t('itemManage.growthExecuteTitles', '提交千牛编辑页')}
            </button>
          )}
          <button type="button" disabled={working} onClick={() => void executeOrReadback('readback')} className="rounded border bg-white px-3 py-1.5 disabled:opacity-50">
            {t('itemManage.growthReadbackTitles', '回读页面标题')}
          </button>
        </div>
        {exported && (
          <div className="flex flex-wrap gap-2 rounded border bg-white p-2">
            <span>已导出 {exported.approved_count} 件修改：</span>
            <button type="button" onClick={() => downloadTextFile(`title-ledger-${plan.id.slice(0, 8)}.md`, exported.ledger_md, 'text/markdown;charset=utf-8')} className="rounded border px-2 py-1">下载台账 .md</button>
            <button type="button" onClick={() => downloadTextFile(`title-ledger-${plan.id.slice(0, 8)}.csv`, exported.ledger_csv, 'text/csv;charset=utf-8')} className="rounded border px-2 py-1">下载台账 .csv</button>
            <button type="button" onClick={() => downloadTextFile(`batch-candidates-${plan.id.slice(0, 8)}.json`, JSON.stringify(exported.candidates_json, null, 2), 'application/json')} className="rounded border px-2 py-1">下载校验 JSON</button>
          </div>
        )}
        {plan.execution_rows.map(row => (
          <div key={row.item_id} className="rounded border bg-white p-2">
            {row.item_id} [{row.status}]：{row.message}
          </div>
        ))}
      </div>
    )}

    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
