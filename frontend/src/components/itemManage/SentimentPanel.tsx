import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from './itemManageApi'
import { growthApi, readFileAsBase64 } from './growthApi'
import type {
  SentimentItem,
  SentimentSearchResponse,
  SentimentSourceMeta,
  SentimentStats,
} from './growthTypes'

export function SentimentPanel({
  storeId,
  disabled,
}: {
  storeId: string
  disabled: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  const [sources, setSources] = useState<SentimentSourceMeta[]>([])
  const [items, setItems] = useState<SentimentItem[]>([])
  const [stats, setStats] = useState<SentimentStats | null>(null)
  const [suggestions, setSuggestions] = useState<string[]>([])
  const [providerConfigured, setProviderConfigured] = useState(false)
  const [sourceType, setSourceType] = useState('qianniu_reviews')
  const [defaultItemId, setDefaultItemId] = useState('')
  const [rawText, setRawText] = useState('')
  const [csvFile, setCsvFile] = useState<File | null>(null)
  const [keyword, setKeyword] = useState('')
  const [scope, setScope] = useState<'domestic' | 'overseas' | 'global'>('domestic')
  const [searchResult, setSearchResult] = useState<SentimentSearchResponse | null>(null)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const working = busy || disabled

  const reload = async () => {
    const res = await growthApi.listSentiment(storeId)
    setItems(res.items)
    setStats(res.stats)
    setSources(res.sources)
    setSuggestions(res.growth_suggestions)
    setProviderConfigured(res.search_provider_configured)
  }

  useEffect(() => {
    let active = true
    void growthApi.listSentiment(storeId).then(res => {
      if (!active) return
      setItems(res.items)
      setStats(res.stats)
      setSources(res.sources)
      setSuggestions(res.growth_suggestions)
      setProviderConfigured(res.search_provider_configured)
    }).catch(() => {})
    return () => { active = false }
  }, [storeId])

  const doImport = async () => {
    setBusy(true); setError(''); setNotice('')
    try {
      const csvBase64 = csvFile ? await readFileAsBase64(csvFile) : ''
      const res = await growthApi.importSentiment(storeId, {
        source_type: sourceType,
        raw_text: rawText,
        csv_base64: csvBase64,
        default_item_id: defaultItemId,
      })
      setNotice(`已导入 ${res.imported_count} 条反馈（跳过重复 ${res.duplicate_count} 条）`)
      setRawText(''); setCsvFile(null)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const doSearch = async () => {
    if (!keyword.trim()) { setError('请输入检索关键词或型号'); return }
    setBusy(true); setError(''); setNotice('')
    try {
      setSearchResult(await growthApi.searchSentiment(storeId, {
        keyword: keyword.trim(),
        scope,
        include_external: true,
        max_results: 10,
      }))
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  return <section className="space-y-3" aria-busy={working}>
    <p className="text-xs text-gray-600">
      {t('itemManage.growthSentimentIntro', '支持商户自有数据（千牛评价导出、问大家摘录、本店评论、旺旺咨询）及已配置公开搜索源检索；受登录墙/反爬限制的平台（如小红书、微博、天眼查等）不自动爬取或绕过验证。')}
    </p>
    {!providerConfigured && (
      <p role="status" className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
        {t('itemManage.growthNoSearchProvider', '未配置外部公开搜索凭据（SERPER_API_KEY 或 VIBE_PUBLIC_SEARCH_URL）；当前仅检索已导入的商户自有/合规摘录数据。')}
      </p>
    )}

    <fieldset disabled={working} className="space-y-2 rounded border p-3 text-xs">
      <legend className="px-1">{t('itemManage.growthSentimentImport', '导入商户自有或合规公开反馈')}</legend>
      <div className="grid gap-2 sm:grid-cols-3">
        <label htmlFor={`${id}-src`} className="grid gap-1">数据来源
          <select id={`${id}-src`} value={sourceType} onChange={e => setSourceType(e.target.value)} className="rounded border p-1.5">
            {sources.filter(s => s.supports_import).map(s => (
              <option key={s.id} value={s.id}>{s.label}</option>
            ))}
          </select>
        </label>
        <label htmlFor={`${id}-item`} className="grid gap-1">默认关联商品 ID（可选）
          <input id={`${id}-item`} value={defaultItemId} onChange={e => setDefaultItemId(e.target.value)} className="rounded border p-1.5 font-mono" />
        </label>
        <label htmlFor={`${id}-csv`} className="grid gap-1">导入 CSV（UTF-8 / GB18030）
          <input id={`${id}-csv`} type="file" accept=".csv" onChange={e => setCsvFile(e.target.files?.[0] ?? null)} />
        </label>
      </div>
      <label htmlFor={`${id}-raw`} className="grid gap-1">粘贴反馈文本（每行一条）
        <textarea id={`${id}-raw`} rows={3} value={rawText} onChange={e => setRawText(e.target.value)} className="rounded border p-1.5" />
      </label>
      <button type="button" disabled={working} onClick={() => void doImport()} className="rounded border px-3 py-1.5">
        {t('itemManage.growthImportBtn', '导入并分析反馈')}
      </button>
    </fieldset>

    <div className="grid gap-2 rounded border p-3 text-xs sm:grid-cols-3">
      <label htmlFor={`${id}-kw`} className="grid gap-1 sm:col-span-2">检索关键词 / 型号 / 品牌
        <input id={`${id}-kw`} value={keyword} onChange={e => setKeyword(e.target.value)} disabled={working} className="rounded border p-1.5" />
      </label>
      <label htmlFor={`${id}-scope`} className="grid gap-1">检索范围
        <select id={`${id}-scope`} value={scope} onChange={e => setScope(e.target.value as typeof scope)} disabled={working} className="rounded border p-1.5">
          <option value="domestic">国内口径</option>
          <option value="overseas">海外口径</option>
          <option value="global">全球口径</option>
        </select>
      </label>
      <div>
        <button type="button" disabled={working} onClick={() => void doSearch()} className="rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50">
          {t('itemManage.growthSearchSentiment', '检索舆情与反馈')}
        </button>
      </div>
    </div>

    {notice && <p role="status" className="text-xs text-indigo-800">{notice}</p>}

    {(searchResult || stats) && (
      <div className="space-y-2 rounded border bg-gray-50 p-3 text-xs">
        {(() => {
          const activeStats = searchResult?.stats ?? stats!
          const activeItems = searchResult?.results ?? items
          const activeSuggestions = searchResult?.growth_suggestions ?? suggestions
          return <>
            <div className="font-medium">
              共 {activeStats.total} 条 · 负面 {activeStats.negative} 条（{activeStats.negative_ratio}%）· 风险等级：{activeStats.risk_level}
            </div>
            {searchResult?.notices.map((n, i) => <div key={i} className="text-amber-800">{n}</div>)}
            {activeSuggestions.map((s, i) => <div key={i} className="text-indigo-800">增长联动建议：{s}</div>)}
            {activeItems.map(item => (
              <div key={item.id} className="rounded border bg-white p-2">
                <div className="font-medium">[{item.sentiment}] {item.category} · {item.source_label}</div>
                <div>{item.title && `${item.title} — `}{item.content}</div>
              </div>
            ))}
          </>
        })()}
      </div>
    )}

    <details className="text-xs text-gray-600">
      <summary>{t('itemManage.growthRestrictedSources', '数据源授权与未授权来源说明')}</summary>
      <ul className="mt-1 space-y-1">
        {sources.map(s => (
          <li key={s.id}>
            {s.authorized ? '✅' : '⛔'} {s.label}（{s.tier}）：{s.reason}
          </li>
        ))}
      </ul>
    </details>

    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
