import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { HumanTakeover } from '../collect/HumanTakeover'
import { competitorApi } from './competitorApi'
import { CompetitorDiffTable } from './CompetitorDiffTable'
import type {
  CompetitorDiff,
  CompetitorPolicy,
  CompetitorScanOutcome,
  CompetitorShop,
  CompetitorSnapshot,
  CompetitorSnapshotSummary,
} from './competitorTypes'

const fieldClass =
  'w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white text-xs'
const buttonClass =
  'rounded border border-gray-300 bg-white px-2.5 py-1 text-xs hover:bg-gray-50 disabled:opacity-50'
const primaryClass =
  'rounded bg-slate-800 px-2.5 py-1 text-xs text-white hover:bg-slate-700 disabled:opacity-50'

export interface CompetitorWatchPanelProps {
  storeId?: string | null
  canTakeOver?: boolean
  className?: string
}

export function CompetitorWatchPanel({
  storeId = null,
  canTakeOver = true,
  className = '',
}: CompetitorWatchPanelProps) {
  const { t } = useTranslation()
  const [shops, setShops] = useState<CompetitorShop[]>([])
  const [policy, setPolicy] = useState<CompetitorPolicy | null>(null)
  const [riskNotice, setRiskNotice] = useState('')
  const [input, setInput] = useState('')
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [policyNotes, setPolicyNotes] = useState<string[]>([])
  const [activeKey, setActiveKey] = useState<string | null>(null)
  const [outcome, setOutcome] = useState<CompetitorScanOutcome | null>(null)
  const [diff, setDiff] = useState<CompetitorDiff | null>(null)
  const [snapshots, setSnapshots] = useState<CompetitorSnapshotSummary[]>([])
  const [snapshot, setSnapshot] = useState<CompetitorSnapshot | null>(null)
  const [baseId, setBaseId] = useState('')
  const [targetId, setTargetId] = useState('')
  const [policyDraft, setPolicyDraft] = useState({
    min_interval_s: '',
    max_pages: '',
    page_gap_s: '',
  })

  const loadShops = useCallback(async () => {
    try {
      const res = await competitorApi.listShops()
      setShops(res.items || [])
      setRiskNotice(res.risk_notice || '')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }, [])

  const loadPolicy = useCallback(async () => {
    try {
      const res = await competitorApi.getPolicy()
      setPolicy(res.policy)
      setRiskNotice(current => current || res.risk_notice || '')
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }, [])

  useEffect(() => {
    void loadShops()
    void loadPolicy()
  }, [loadShops, loadPolicy])

  const loadHistory = useCallback(async (shopKey: string) => {
    setActiveKey(shopKey)
    setOutcome(null)
    setDiff(null)
    setSnapshot(null)
    try {
      const res = await competitorApi.listSnapshots(shopKey)
      setSnapshots(res.items || [])
      setTargetId(res.items?.[0]?.snapshot_id || '')
      setBaseId(res.items?.[1]?.snapshot_id || '')
      if (res.items?.[0]) {
        setSnapshot(
          await competitorApi.getSnapshot(shopKey, res.items[0].snapshot_id),
        )
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    }
  }, [])

  const addShop = async () => {
    if (!input.trim()) return
    setBusy(true)
    setError(null)
    try {
      const res = await competitorApi.addShop(input.trim(), label.trim())
      setInput('')
      setLabel('')
      await loadShops()
      await loadHistory(res.shop.key)
      if (res.notes?.length) setPolicyNotes(res.notes)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const showScan = async (res: CompetitorScanOutcome) => {
    setActiveKey(res.shop_key)
    setOutcome(res)
    setDiff(res.diff)
    if (res.snapshot) setSnapshot(res.snapshot)
    await loadShops()
    const history = await competitorApi.listSnapshots(res.shop_key)
    setSnapshots(history.items || [])
  }

  const runScan = async (shopKey: string) => {
    setBusy(true)
    setError(null)
    setActiveKey(shopKey)
    setOutcome(null)
    try {
      await showScan(await competitorApi.scan(shopKey, {
        store_id: storeId || undefined,
        human_takeover: canTakeOver,
      }))
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      await loadShops()
    } finally {
      setBusy(false)
    }
  }

  const retryScan = async (id: string) => {
    setBusy(true)
    setError(null)
    try {
      await showScan(await competitorApi.retry(id))
    } catch (err) {
      await loadShops()
      throw err
    } finally {
      setBusy(false)
    }
  }

  const resumeShop = async (shopKey: string) => {
    if (!canTakeOver) return
    setBusy(true)
    setError(null)
    try {
      await competitorApi.resume(shopKey)
      await loadShops()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const runDiff = async () => {
    if (!activeKey) return
    setBusy(true)
    setError(null)
    try {
      setDiff(
        await competitorApi.diff(
          activeKey,
          baseId || undefined,
          targetId || undefined,
        ),
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  const savePolicy = async () => {
    setBusy(true)
    setError(null)
    try {
      const body: Record<string, number> = {}
      if (policyDraft.min_interval_s)
        body.min_interval_s = Number(policyDraft.min_interval_s)
      if (policyDraft.max_pages) body.max_pages = Number(policyDraft.max_pages)
      if (policyDraft.page_gap_s) body.page_gap_s = Number(policyDraft.page_gap_s)
      const res = await competitorApi.putPolicy(body)
      setPolicy(res.policy)
      setPolicyNotes(res.notes || [])
      setPolicyDraft({ min_interval_s: '', max_pages: '', page_gap_s: '' })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={`space-y-3 text-xs ${className}`}>
      <div className="rounded border border-rose-300 bg-rose-50 px-2.5 py-2 text-rose-800">
        <div className="font-medium">
          {t('competitor.riskTitle', '只读扫描 · 风控提醒')}
        </div>
        <p className="mt-0.5">
          {riskNotice ||
            t(
              'competitor.riskNotice',
              '频繁扫描同行可能触发风控，请控制频率。遇到滑块/验证/登录会暂停并等待人工处理，不会自动绕过。',
            )}
        </p>
      </div>

      {error && (
        <div className="rounded border border-rose-300 bg-white px-2.5 py-2 text-rose-700">
          {error}
        </div>
      )}

      <div className="rounded border border-gray-200 p-2.5">
        <div className="mb-1.5 font-medium text-gray-700">
          {t('competitor.addTitle', '添加同行店铺')}
        </div>
        <div className="flex flex-wrap gap-1.5">
          <input
            className={`${fieldClass} flex-1 min-w-[16rem]`}
            placeholder={t(
              'competitor.inputPlaceholder',
              '粘贴店铺链接（建议"所有宝贝"页）或店铺 ID',
            )}
            value={input}
            onChange={event => setInput(event.target.value)}
          />
          <input
            className={`${fieldClass} w-32`}
            placeholder={t('competitor.labelPlaceholder', '备注名')}
            value={label}
            onChange={event => setLabel(event.target.value)}
          />
          <button
            type="button"
            className={primaryClass}
            disabled={busy || !input.trim()}
            onClick={() => void addShop()}
          >
            {t('competitor.add', '添加')}
          </button>
        </div>
        <p className="mt-1 text-gray-500">
          {t(
            'competitor.templateHint',
            '只填店铺 ID 时，店铺页 URL 由未验证模板拼出；粘贴完整链接更可靠。',
          )}
        </p>
      </div>

      {policy && (
        <div className="rounded border border-gray-200 p-2.5">
          <div className="mb-1.5 font-medium text-gray-700">
            {t('competitor.policyTitle', '限速设置（只能调慢，不能调快）')}
          </div>
          <div className="flex flex-wrap items-end gap-1.5">
            <label className="flex flex-col gap-0.5">
              <span className="text-gray-500">
                {t('competitor.policyInterval', '每店扫描间隔（秒）')}
              </span>
              <input
                className={`${fieldClass} w-24`}
                type="number"
                min={policy.min_interval_floor_s}
                placeholder={String(policy.min_interval_s)}
                value={policyDraft.min_interval_s}
                onChange={event =>
                  setPolicyDraft(d => ({ ...d, min_interval_s: event.target.value }))
                }
              />
            </label>
            <label className="flex flex-col gap-0.5">
              <span className="text-gray-500">
                {t('competitor.policyPages', '单次最多页数')}
              </span>
              <input
                className={`${fieldClass} w-20`}
                type="number"
                min={1}
                max={policy.max_pages_cap}
                placeholder={String(policy.max_pages)}
                value={policyDraft.max_pages}
                onChange={event =>
                  setPolicyDraft(d => ({ ...d, max_pages: event.target.value }))
                }
              />
            </label>
            <label className="flex flex-col gap-0.5">
              <span className="text-gray-500">
                {t('competitor.policyPageGap', '翻页间隔（秒）')}
              </span>
              <input
                className={`${fieldClass} w-24`}
                type="number"
                min={policy.page_gap_floor_s}
                placeholder={String(policy.page_gap_s)}
                value={policyDraft.page_gap_s}
                onChange={event =>
                  setPolicyDraft(d => ({ ...d, page_gap_s: event.target.value }))
                }
              />
            </label>
            <button
              type="button"
              className={buttonClass}
              disabled={busy}
              onClick={() => void savePolicy()}
            >
              {t('competitor.policySave', '保存')}
            </button>
            <span className="text-gray-500">
              {t('competitor.policyCurrent', '当前')}：
              {policy.min_interval_s}s / {policy.max_pages}
              {t('competitor.policyPagesUnit', '页')} / {policy.page_gap_s}s
            </span>
          </div>
          {policyNotes.length > 0 && (
            <ul className="mt-1 list-disc pl-4 text-amber-700">
              {policyNotes.map(note => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="rounded border border-gray-200 p-2.5">
        <div className="mb-1.5 font-medium text-gray-700">
          {t('competitor.shopsTitle', '同行店铺')}（{shops.length}）
        </div>
        {shops.length === 0 ? (
          <div className="text-gray-500">
            {t('competitor.shopsEmpty', '还没有添加同行店铺')}
          </div>
        ) : (
          <ul className="space-y-1.5">
            {shops.map(shop => (
              <li
                key={shop.key}
                className={`rounded border px-2 py-1.5 ${
                  activeKey === shop.key
                    ? 'border-slate-400 bg-slate-50'
                    : 'border-gray-200'
                }`}
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    className="font-medium text-slate-800 underline"
                    onClick={() => void loadHistory(shop.key)}
                  >
                    {shop.label || shop.host || shop.key}
                  </button>
                  <span className="text-gray-400">{shop.key}</span>
                  {shop.template_used && (
                    <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-800">
                      {t('competitor.templateUsed', 'URL 模板未验证')}
                    </span>
                  )}
                  {shop.paused && (
                    <span className="rounded bg-rose-100 px-1.5 py-0.5 text-rose-800">
                      {t('competitor.paused', '已暂停 · 需人工处理')}
                    </span>
                  )}
                  <span className="ml-auto flex gap-1.5">
                    <button
                      type="button"
                      className={primaryClass}
                      disabled={busy || shop.paused}
                      onClick={() => void runScan(shop.key)}
                    >
                      {t('competitor.scan', '扫描')}
                    </button>
                    {shop.paused && canTakeOver && !(outcome?.shop_key === shop.key && outcome.takeover_id) && (
                      <button
                        type="button"
                        className={buttonClass}
                        disabled={busy}
                        onClick={() => void resumeShop(shop.key)}
                      >
                        {t('competitor.resume', '我已人工处理，恢复扫描')}
                      </button>
                    )}
                  </span>
                </div>
                <div className="mt-0.5 truncate text-gray-500">
                  {shop.entry_url}
                </div>
                {shop.paused && shop.pause_reason && (
                  <div className="mt-0.5 text-rose-700">
                    {t('competitor.pauseReason', '暂停原因')}：{shop.pause_reason}
                    {' · '}
                    {t(
                      'competitor.pauseHint',
                      '请在浏览器里手动完成验证/登录，确认页面正常后再点恢复',
                    )}
                  </div>
                )}
                {shop.last_scan_at && (
                  <div className="text-gray-400">
                    {t('competitor.lastScan', '上次扫描')}：{shop.last_scan_at}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      {outcome?.access_status && (
        <HumanTakeover
          key={outcome.takeover_id ?? outcome.shop_key}
          access={{
            ...outcome,
            access_status: outcome.access_status,
            human_required: outcome.human_required === true,
            human_action_hint: outcome.human_action_hint || '',
          }}
          canTakeOver={canTakeOver}
          disabled={busy}
          openPage={competitorApi.humanPage}
          retry={retryScan}
        />
      )}

      {outcome && !outcome.ok && !outcome.access_status && (
        <div className="rounded border border-amber-300 bg-amber-50 px-2.5 py-2 text-amber-800">
          <div className="font-medium">
            {outcome.kind === 'paused'
              ? t('competitor.outcomePaused', '扫描已暂停，等待人工处理')
              : t('competitor.outcomeBlocked', '本次扫描未完成')}
          </div>
          <p className="mt-0.5">{outcome.error}</p>
          {outcome.challenge && (
            <p className="mt-0.5">
              {t('competitor.challenge', '拦截原因')}：{outcome.challenge}
            </p>
          )}
        </div>
      )}

      {activeKey && snapshots.length > 0 && (
        <div className="rounded border border-gray-200 p-2.5">
          <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
            <span className="font-medium text-gray-700">
              {t('competitor.compareTitle', '两次快照对比')}
            </span>
            <select
              className={`${fieldClass} w-auto`}
              value={baseId}
              onChange={event => setBaseId(event.target.value)}
            >
              <option value="">
                {t('competitor.baseAuto', '上一次（自动）')}
              </option>
              {snapshots.map(row => (
                <option key={row.snapshot_id} value={row.snapshot_id}>
                  {row.scanned_at}（{row.item_count}）
                </option>
              ))}
            </select>
            <span className="text-gray-400">→</span>
            <select
              className={`${fieldClass} w-auto`}
              value={targetId}
              onChange={event => setTargetId(event.target.value)}
            >
              {snapshots.map(row => (
                <option key={row.snapshot_id} value={row.snapshot_id}>
                  {row.scanned_at}（{row.item_count}）
                </option>
              ))}
            </select>
            <button
              type="button"
              className={buttonClass}
              disabled={busy}
              onClick={() => void runDiff()}
            >
              {t('competitor.compare', '对比')}
            </button>
          </div>
          {diff && <CompetitorDiffTable diff={diff} />}
        </div>
      )}

      {snapshot && (
        <div className="rounded border border-gray-200 p-2.5">
          <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
            <span className="font-medium text-gray-700">
              {t('competitor.snapshotTitle', '本次读到的商品')}（
              {snapshot.items.length}）
            </span>
            <span className="text-gray-400">
              {snapshot.scanned_at} · {snapshot.pages}
              {t('competitor.pagesUnit', '页')} · {snapshot.source}
            </span>
            {snapshot.truncated && (
              <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-800">
                {t('competitor.truncated', '未读完整店铺')}
              </span>
            )}
          </div>
          {snapshot.notes.length > 0 && (
            <ul className="mb-1.5 list-disc pl-4 text-gray-500">
              {snapshot.notes.map(note => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
          <div className="max-h-72 overflow-y-auto">
            <table className="w-full border-collapse">
              <thead className="bg-gray-50 text-gray-600">
                <tr>
                  <th className="px-2 py-1.5 text-left font-medium">
                    {t('competitor.colItem', '商品')}
                  </th>
                  <th className="px-2 py-1.5 text-left font-medium">
                    {t('competitor.colPrice', '价格')}
                  </th>
                  <th className="px-2 py-1.5 text-left font-medium">
                    {t('competitor.colSold', '销量展示值')}
                  </th>
                  <th className="px-2 py-1.5 text-left font-medium">
                    {t('competitor.colListed', '上新时间')}
                  </th>
                </tr>
              </thead>
              <tbody>
                {snapshot.items.map(item => (
                  <tr key={item.item_id} className="border-t border-gray-100">
                    <td className="px-2 py-1.5">
                      <div className="flex items-center gap-2">
                        {item.image ? (
                          <img
                            src={item.image}
                            alt=""
                            className="h-8 w-8 rounded object-cover"
                          />
                        ) : (
                          <div className="h-8 w-8 rounded bg-gray-100" />
                        )}
                        <div className="min-w-0">
                          {item.url ? (
                            <a
                              href={item.url}
                              target="_blank"
                              rel="noreferrer"
                              className="block max-w-[20rem] truncate text-slate-800 underline"
                            >
                              {item.title || item.item_id}
                            </a>
                          ) : (
                            <span className="block max-w-[20rem] truncate">
                              {item.title || item.item_id}
                            </span>
                          )}
                          <span className="text-gray-400">{item.item_id}</span>
                        </div>
                      </div>
                    </td>
                    <td className="px-2 py-1.5">{item.price || '--'}</td>
                    <td className="px-2 py-1.5">{item.sold_text || '--'}</td>
                    <td className="px-2 py-1.5 text-gray-500">
                      {item.listed_at ||
                        t('competitor.notShown', '页面未提供')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}