// 营销活动 / 优惠券 / 单品折扣面板（自家店）。
// 草稿 → 预览 → 人工确认 → 生成 AI 任务指令；执行在店铺浏览器里
// 按 qianniu-marketing 技能逐步人工确认，本面板不直接写店铺。
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  errorMessage,
  marketingApi,
  type DraftInput,
  type DraftStatus,
  type ItemResult,
  type MarketingDraft,
  type MarketingItem,
  type MarketingKind,
  type StoreOption,
} from './api'

const fieldClass =
  'w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white text-xs'
const btnClass =
  'px-3 py-1.5 rounded border border-gray-300 bg-white hover:bg-gray-50 text-xs'
const primaryClass =
  'px-3 py-1.5 rounded bg-indigo-600 text-white hover:bg-indigo-700 text-xs'

const KIND_LABELS: Record<MarketingKind, string> = {
  activity: '店铺活动',
  coupon: '优惠券',
  item_discount: '单品折扣',
}

const STATUS_LABELS: Record<DraftStatus, string> = {
  draft: '草稿',
  previewed: '已预览',
  confirmed: '已确认',
  executing: '执行中',
  completed: '已完成',
  failed: '有失败',
  cancelled: '已取消',
}

function parseItems(text: string): MarketingItem[] {
  return text
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .map(line => {
      const [id, title, price] = line.split(/[,，]/).map(part => part.trim())
      return {
        item_id: id,
        title: title || '',
        price: price === undefined || price === '' ? null : price,
      }
    })
}

export function MarketingPanel({ initialStoreId }: { initialStoreId?: string }) {
  const { t } = useTranslation()
  const [stores, setStores] = useState<StoreOption[]>([])
  const [storeId, setStoreId] = useState(initialStoreId || '')
  const [drafts, setDrafts] = useState<MarketingDraft[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const [kind, setKind] = useState<MarketingKind>('coupon')
  const [name, setName] = useState('')
  const [startAt, setStartAt] = useState('')
  const [endAt, setEndAt] = useState('')
  const [scopeMode, setScopeMode] = useState<'all' | 'include' | 'exclude'>('include')
  const [itemIdsText, setItemIdsText] = useState('')
  const [amountOff, setAmountOff] = useState('10')
  const [threshold, setThreshold] = useState('100')
  const [totalCount, setTotalCount] = useState('100')
  const [perUserLimit, setPerUserLimit] = useState('1')
  const [discountRate, setDiscountRate] = useState('8.5')
  const [notes, setNotes] = useState('')

  const [itemsText, setItemsText] = useState('')
  const [confirmChecked, setConfirmChecked] = useState(false)
  const [taskId, setTaskId] = useState('')
  const [resultsText, setResultsText] = useState('')
  const [finished, setFinished] = useState<'true' | 'false' | 'none'>('none')
  const [prompt, setPrompt] = useState('')

  const selected = drafts.find(d => d.id === selectedId) || null

  const refresh = useCallback(async (sid: string) => {
    const res = await marketingApi.list(sid || undefined)
    setDrafts(res.drafts)
  }, [])

  useEffect(() => {
    let alive = true
    marketingApi.stores()
      .then(list => {
        if (!alive) return
        setStores(list)
        const first = initialStoreId || list[0]?.id || ''
        setStoreId(current => current || first)
      })
      .catch(e => alive && setError(errorMessage(e)))
    return () => { alive = false }
  }, [initialStoreId])

  useEffect(() => {
    if (!storeId) return
    refresh(storeId).catch(e => setError(errorMessage(e)))
  }, [storeId, refresh])

  const run = async (fn: () => Promise<void>) => {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await fn()
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const buildInput = (): DraftInput => {
    const ids = itemIdsText.split(/[\s,，]+/).map(s => s.trim()).filter(Boolean)
    return {
      store_id: storeId,
      kind,
      name: name.trim(),
      start_at: startAt,
      end_at: endAt,
      scope: { mode: scopeMode, item_ids: scopeMode === 'all' ? [] : ids },
      coupon: kind === 'coupon'
        ? {
          amount_off: amountOff,
          threshold: threshold || '0',
          total_count: Number(totalCount),
          per_user_limit: Number(perUserLimit) || 1,
        }
        : null,
      discount: kind === 'item_discount' ? { discount_rate: discountRate } : null,
      notes,
    }
  }

  const createDraft = () => run(async () => {
    const res = await marketingApi.create(buildInput())
    setSelectedId(res.draft.id)
    setConfirmChecked(false)
    setPrompt('')
    await refresh(storeId)
    setNotice(t('marketing.created', '草稿已创建，请生成预览'))
  })

  const doPreview = () => run(async () => {
    if (!selected) return
    await marketingApi.preview(selected.id, parseItems(itemsText))
    setConfirmChecked(false)
    await refresh(storeId)
    setNotice(t('marketing.previewed', '预览已生成，请核对后确认'))
  })

  const doConfirm = () => run(async () => {
    if (!selected?.preview) return
    await marketingApi.confirm(selected.id, selected.preview.draft_hash)
    await refresh(storeId)
    setNotice(t('marketing.confirmed', '已人工确认，可生成 AI 任务指令'))
  })

  const doCancel = () => run(async () => {
    if (!selected) return
    await marketingApi.cancel(selected.id)
    await refresh(storeId)
  })

  const loadPrompt = () => run(async () => {
    if (!selected) return
    const res = await marketingApi.taskPrompt(selected.id)
    setPrompt(res.prompt)
  })

  const copyPrompt = () => run(async () => {
    await navigator.clipboard.writeText(prompt)
    setNotice(t('marketing.copied', '任务指令已复制，去任务页粘贴创建店铺任务'))
  })

  const doMarkExecution = () => run(async () => {
    if (!selected) return
    await marketingApi.markExecution(selected.id, taskId.trim())
    await refresh(storeId)
  })

  const doRecordResults = () => run(async () => {
    if (!selected) return
    const parsed = JSON.parse(resultsText) as ItemResult[]
    await marketingApi.recordResults(
      selected.id,
      parsed,
      finished === 'none' ? null : finished === 'true',
    )
    await refresh(storeId)
  })

  return (
    <div className="space-y-4 text-xs text-gray-800">
      <div className="p-3 rounded-lg border border-amber-300 bg-amber-50 text-amber-800">
        {t(
          'marketing.risk',
          '营销写操作（发券/折扣/活动）直接影响线上店铺：一律先生成预览，人工确认后才由 AI 任务在店铺浏览器里逐步执行；遇到验证码/滑块/风控会暂停转人工。营销中心端点未验证，本面板不直连接口。',
        )}
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <label className="space-y-1">
          <span>{t('marketing.store', '店铺')}</span>
          <select
            aria-label={t('marketing.store', '店铺')}
            className={fieldClass}
            value={storeId}
            onChange={e => { setStoreId(e.target.value); setSelectedId('') }}
          >
            <option value="">{t('marketing.pickStore', '选择店铺')}</option>
            {stores.map(s => (
              <option key={s.id} value={s.id}>{s.name}</option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className={btnClass}
          disabled={!storeId || busy}
          onClick={() => run(() => refresh(storeId))}
        >
          {t('marketing.refresh', '刷新')}
        </button>
      </div>

      {error && <p role="alert" className="text-red-600">{error}</p>}
      {notice && <p role="status" className="text-indigo-700">{notice}</p>}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="p-3 border border-gray-200 rounded-lg space-y-2">
          <h3 className="text-sm font-semibold">
            {t('marketing.newDraft', '新建草稿')}
          </h3>
          <label className="space-y-1 block">
            <span>{t('marketing.kind', '类型')}</span>
            <select
              aria-label={t('marketing.kind', '类型')}
              className={fieldClass}
              value={kind}
              onChange={e => setKind(e.target.value as MarketingKind)}
            >
              {(Object.keys(KIND_LABELS) as MarketingKind[]).map(k => (
                <option key={k} value={k}>
                  {t(`marketing.kind.${k}`, KIND_LABELS[k])}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1 block">
            <span>{t('marketing.name', '名称')}</span>
            <input
              aria-label={t('marketing.name', '名称')}
              className={fieldClass}
              value={name}
              maxLength={60}
              onChange={e => setName(e.target.value)}
            />
          </label>
          <div className="grid grid-cols-2 gap-2">
            <label className="space-y-1">
              <span>{t('marketing.start', '开始时间')}</span>
              <input
                aria-label={t('marketing.start', '开始时间')}
                type="datetime-local"
                className={fieldClass}
                value={startAt}
                onChange={e => setStartAt(e.target.value)}
              />
            </label>
            <label className="space-y-1">
              <span>{t('marketing.end', '结束时间')}</span>
              <input
                aria-label={t('marketing.end', '结束时间')}
                type="datetime-local"
                className={fieldClass}
                value={endAt}
                onChange={e => setEndAt(e.target.value)}
              />
            </label>
          </div>
          <label className="space-y-1 block">
            <span>{t('marketing.scope', '商品范围')}</span>
            <select
              aria-label={t('marketing.scope', '商品范围')}
              className={fieldClass}
              value={scopeMode}
              onChange={e => setScopeMode(e.target.value as typeof scopeMode)}
            >
              <option value="include">{t('marketing.scopeInclude', '指定商品')}</option>
              <option value="all">{t('marketing.scopeAll', '全店商品')}</option>
              <option value="exclude">{t('marketing.scopeExclude', '排除商品')}</option>
            </select>
          </label>
          {scopeMode !== 'all' && (
            <label className="space-y-1 block">
              <span>{t('marketing.itemIds', '商品 ID（逗号或换行分隔）')}</span>
              <textarea
                aria-label={t('marketing.itemIds', '商品 ID（逗号或换行分隔）')}
                rows={2}
                className={fieldClass}
                value={itemIdsText}
                onChange={e => setItemIdsText(e.target.value)}
                placeholder="100000000001, 100000000002"
              />
            </label>
          )}
          {kind === 'coupon' && (
            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span>{t('marketing.amountOff', '券面额（元）')}</span>
                <input
                  aria-label={t('marketing.amountOff', '券面额（元）')}
                  className={fieldClass}
                  value={amountOff}
                  onChange={e => setAmountOff(e.target.value)}
                />
              </label>
              <label className="space-y-1">
                <span>{t('marketing.threshold', '使用门槛（元，0 为无门槛）')}</span>
                <input
                  aria-label={t('marketing.threshold', '使用门槛（元，0 为无门槛）')}
                  className={fieldClass}
                  value={threshold}
                  onChange={e => setThreshold(e.target.value)}
                />
              </label>
              <label className="space-y-1">
                <span>{t('marketing.totalCount', '发行量（张）')}</span>
                <input
                  aria-label={t('marketing.totalCount', '发行量（张）')}
                  className={fieldClass}
                  value={totalCount}
                  onChange={e => setTotalCount(e.target.value)}
                />
              </label>
              <label className="space-y-1">
                <span>{t('marketing.perUser', '每人限领')}</span>
                <input
                  aria-label={t('marketing.perUser', '每人限领')}
                  className={fieldClass}
                  value={perUserLimit}
                  onChange={e => setPerUserLimit(e.target.value)}
                />
              </label>
            </div>
          )}
          {kind === 'item_discount' && (
            <label className="space-y-1 block">
              <span>{t('marketing.rate', '折扣力度（折，如 8.5）')}</span>
              <input
                aria-label={t('marketing.rate', '折扣力度（折，如 8.5）')}
                className={fieldClass}
                value={discountRate}
                onChange={e => setDiscountRate(e.target.value)}
              />
            </label>
          )}
          <label className="space-y-1 block">
            <span>{t('marketing.notes', '备注')}</span>
            <textarea
              aria-label={t('marketing.notes', '备注')}
              rows={2}
              className={fieldClass}
              value={notes}
              onChange={e => setNotes(e.target.value)}
            />
          </label>
          <button
            type="button"
            className={primaryClass}
            disabled={!storeId || busy}
            onClick={createDraft}
          >
            {t('marketing.create', '创建草稿')}
          </button>
        </section>

        <section className="p-3 border border-gray-200 rounded-lg space-y-2">
          <h3 className="text-sm font-semibold">
            {t('marketing.drafts', '草稿列表')}
          </h3>
          {drafts.length === 0 && (
            <p className="text-gray-500">{t('marketing.empty', '暂无草稿')}</p>
          )}
          <ul className="space-y-1 max-h-64 overflow-auto">
            {drafts.map(d => (
              <li key={d.id}>
                <button
                  type="button"
                  className={`w-full text-left px-2 py-1.5 rounded border ${
                    d.id === selectedId
                      ? 'border-indigo-400 bg-indigo-50'
                      : 'border-gray-200 hover:bg-gray-50'
                  }`}
                  onClick={() => { setSelectedId(d.id); setPrompt('') }}
                >
                  <span className="font-medium">{d.name}</span>
                  <span className="ml-2 text-gray-500">
                    {t(`marketing.kind.${d.kind}`, KIND_LABELS[d.kind])}
                  </span>
                  <span className="ml-2 px-1.5 py-0.5 rounded bg-gray-100">
                    {t(`marketing.status.${d.status}`, STATUS_LABELS[d.status])}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      </div>

      {selected && (
        <section className="p-3 border border-gray-200 rounded-lg space-y-3">
          <h3 className="text-sm font-semibold">
            {selected.name}
            <span className="ml-2 text-gray-500 font-normal">
              {selected.start_at} → {selected.end_at}
            </span>
          </h3>

          {(selected.status === 'draft' || selected.status === 'previewed') && (
            <div className="space-y-2">
              <label className="space-y-1 block">
                <span>
                  {t(
                    'marketing.itemsSnapshot',
                    '商品价格快照（每行：商品ID,标题,价格；用于预览计算，执行以页面实时价为准）',
                  )}
                </span>
                <textarea
                  aria-label={t('marketing.itemsSnapshot', '商品价格快照')}
                  rows={3}
                  className={fieldClass}
                  value={itemsText}
                  onChange={e => setItemsText(e.target.value)}
                  placeholder={'100000000001,示例商品,199.00'}
                />
              </label>
              <button
                type="button"
                className={btnClass}
                disabled={busy}
                onClick={doPreview}
              >
                {t('marketing.preview', '生成预览')}
              </button>
            </div>
          )}

          {selected.preview && (
            <div className="space-y-2">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-gray-200 text-gray-500">
                    <th className="py-1 pr-2">{t('marketing.item', '商品')}</th>
                    <th className="py-1 pr-2">{t('marketing.current', '现价')}</th>
                    <th className="py-1 pr-2">{t('marketing.new', '折后/券后')}</th>
                    <th className="py-1">{t('marketing.change', '力度')}</th>
                  </tr>
                </thead>
                <tbody>
                  {selected.preview.items.map(item => (
                    <tr key={item.item_id} className="border-b border-gray-100">
                      <td className="py-1 pr-2">
                        {item.title || item.item_id}
                        <span className="text-gray-400 ml-1">{item.item_id}</span>
                      </td>
                      <td className="py-1 pr-2">{item.current_price ?? '—'}</td>
                      <td className="py-1 pr-2">{item.new_price ?? '—'}</td>
                      <td className="py-1">{item.change}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {selected.preview.estimated_max_cost != null && (
                <p>
                  {t('marketing.maxCost', '预估最大成本（元）：')}
                  <span className="font-semibold">
                    {selected.preview.estimated_max_cost}
                  </span>
                </p>
              )}
              {[...selected.preview.warnings, ...selected.preview.notes].map(
                (w, i) => <p key={i} className="text-amber-700">{w}</p>,
              )}
              {selected.preview.items.some(i => i.warnings.length > 0) && (
                <div className="text-amber-700">
                  {selected.preview.items.flatMap(i =>
                    i.warnings.map((w, j) => (
                      <p key={`${i.item_id}-${j}`}>{i.item_id}: {w}</p>
                    )),
                  )}
                </div>
              )}
            </div>
          )}

          {selected.status === 'previewed' && selected.preview && (
            <div className="space-y-2 p-2 rounded border border-indigo-200 bg-indigo-50/50">
              <label className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={confirmChecked}
                  onChange={e => setConfirmChecked(e.target.checked)}
                />
                <span>
                  {t(
                    'marketing.confirmCheck',
                    '我已逐条核对预览（商品、时间、力度、成本），确认按此执行',
                  )}
                </span>
              </label>
              <button
                type="button"
                className={primaryClass}
                disabled={!confirmChecked || busy}
                onClick={doConfirm}
              >
                {t('marketing.confirm', '人工确认')}
              </button>
            </div>
          )}

          {(selected.status === 'confirmed' || selected.status === 'executing') && (
            <div className="space-y-2">
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className={btnClass}
                  disabled={busy}
                  onClick={loadPrompt}
                >
                  {t('marketing.loadPrompt', '生成 AI 任务指令')}
                </button>
                {prompt && (
                  <button
                    type="button"
                    className={btnClass}
                    disabled={busy}
                    onClick={copyPrompt}
                  >
                    {t('marketing.copyPrompt', '复制指令')}
                  </button>
                )}
              </div>
              {prompt && (
                <pre className="p-2 rounded bg-gray-50 border border-gray-200 whitespace-pre-wrap max-h-48 overflow-auto">
                  {prompt}
                </pre>
              )}
              {selected.status === 'confirmed' && (
                <div className="flex flex-wrap items-end gap-2">
                  <label className="space-y-1">
                    <span>{t('marketing.taskId', 'AI 任务 ID（创建任务后填入）')}</span>
                    <input
                      aria-label={t('marketing.taskId', 'AI 任务 ID')}
                      className={fieldClass}
                      value={taskId}
                      onChange={e => setTaskId(e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    className={btnClass}
                    disabled={!taskId.trim() || busy}
                    onClick={doMarkExecution}
                  >
                    {t('marketing.markExecuting', '标记执行中')}
                  </button>
                </div>
              )}
              {selected.status === 'executing' && (
                <div className="space-y-2">
                  <label className="space-y-1 block">
                    <span>
                      {t(
                        'marketing.results',
                        '回传执行结果 JSON（[{"item_id":"100000000001","ok":true,"message":"..."}]）',
                      )}
                    </span>
                    <textarea
                      aria-label={t('marketing.results', '回传执行结果 JSON')}
                      rows={3}
                      className={fieldClass}
                      value={resultsText}
                      onChange={e => setResultsText(e.target.value)}
                    />
                  </label>
                  <div className="flex flex-wrap items-center gap-2">
                    <select
                      aria-label={t('marketing.finished', '是否全部结束')}
                      className={fieldClass}
                      value={finished}
                      onChange={e => setFinished(e.target.value as typeof finished)}
                    >
                      <option value="none">{t('marketing.notFinished', '未结束')}</option>
                      <option value="true">{t('marketing.finishedOk', '全部完成')}</option>
                      <option value="false">{t('marketing.finishedFail', '结束（有失败）')}</option>
                    </select>
                    <button
                      type="button"
                      className={btnClass}
                      disabled={busy || !resultsText.trim()}
                      onClick={doRecordResults}
                    >
                      {t('marketing.recordResults', '回传结果')}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {selected.results.length > 0 && (
            <ul className="space-y-1">
              {selected.results.map(r => (
                <li key={r.item_id} className={r.ok ? 'text-green-700' : 'text-red-600'}>
                  {r.item_id}: {r.ok === null ? '未知' : r.ok ? '成功' : '失败'}
                  {r.message ? ` — ${r.message}` : ''}
                </li>
              ))}
            </ul>
          )}

          {['draft', 'previewed', 'confirmed'].includes(selected.status) && (
            <button
              type="button"
              className={btnClass}
              disabled={busy}
              onClick={doCancel}
            >
              {t('marketing.cancel', '取消草稿')}
            </button>
          )}
        </section>
      )}
    </div>
  )
}