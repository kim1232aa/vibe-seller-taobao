import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'

type Entry = 'center' | 'feeds' | 'tests'

interface MaterialImage {
  url: string
  kind: string | null
  status: string | null
}

interface MaterialSummary {
  group: string
  name: string
  label: string
  status: string | null
  text: string | null
  count: number | null
  image_url: string | null
}

interface MaterialExperiment {
  task_id: string | null
  source: string | null
  status: string | null
  images_1_1: string[]
  images_3_4: string[]
}

interface MaterialRow {
  item_id: string | null
  task_id?: string | null
  title: string
  item_status?: string | null
  status?: string | null
  cover_url?: string | null
  price?: string | null
  origin_1_1_url?: string | null
  origin_3_4_url?: string | null
  materials: MaterialImage[]
  summaries?: MaterialSummary[]
  tags?: string[]
  experiments?: MaterialExperiment[]
}

interface MaterialPage {
  current_page: number
  page_size: number
  total: number
  items: MaterialRow[]
  fetched_at: string | null
}

interface MaterialSlots {
  item_id: string
  square: (string | null)[]
  portrait: (string | null)[]
}

type QueryResult<T> =
  | { url: string; data: T }
  | { url: string; error: string; message?: string }

const button = 'rounded border px-2 py-1 text-xs disabled:opacity-40'
const copy = 'mainImageWorkbench.materialEntries'

function queryError(error: unknown): string {
  const code = (error as { detail?: { code?: string } } | null)?.detail?.code
  if (code) return code
  // No structured code at all (network layer down, HTML error page): the
  // generic fallback is honest; everything the backend names passes through.
  return 'unavailable'
}

function useMaterialRead<T>(url: string | null, attempt: number) {
  const [result, setResult] = useState<(QueryResult<T> & { attempt: number }) | null>(null)
  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    api.get(url, { signal: controller.signal }).then(
      (data: T) => {
        if (!controller.signal.aborted) setResult({ url, attempt, data })
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          const detail = (error as { detail?: { code?: string; message?: string } } | null)?.detail
          setResult({
            url,
            attempt,
            error: queryError(error),
            // The backend writes a full operator-facing sentence for each
            // code; prefer it over a bare i18n key when it exists.
            message: detail?.message,
          })
        }
      },
    )
    return () => controller.abort()
  }, [url, attempt])
  return result?.url === url && result.attempt === attempt ? result : null
}

function SlotPreview({ slots }: { slots: MaterialSlots }) {
  const { t } = useTranslation()
  return (
    <section aria-label={t(`${copy}.slots`)} className="mt-2 space-y-2 rounded border p-2">
      {(['square', 'portrait'] as const).map(format => (
        <div key={format} role="group" aria-label={t(`${copy}.${format}`)}>
          <p className="mb-1 font-medium">{t(`${copy}.${format}`)}</p>
          <ol className="grid grid-cols-5 gap-2">
            {slots[format].map((url, index) => (
              <li key={index} className="flex flex-col gap-1">
                {url ? (
                  <img src={url} alt={t(`${copy}.slot`, { index: index + 1 })}
                    loading="lazy" referrerPolicy="no-referrer" className="h-12 object-contain" />
                ) : (
                  <span className="flex h-12 items-center justify-center rounded border border-dashed text-gray-500">
                    {t(`${copy}.emptySlot`)}
                  </span>
                )}
                <span className="text-center text-gray-600">{index + 1}</span>
              </li>
            ))}
          </ol>
        </div>
      ))}
    </section>
  )
}

function TestExperiments({ row }: { row: MaterialRow }) {
  const { t } = useTranslation()
  const experiments = row.experiments ?? []
  return (
    <div className="mt-2 space-y-2">
      {(row.origin_1_1_url || row.origin_3_4_url) && (
        <div className="flex flex-wrap gap-3">
          {row.origin_1_1_url && (
            <div className="flex flex-col gap-1">
              <img src={row.origin_1_1_url} alt={t(`${copy}.origin11`, '1:1 原图')}
                loading="lazy" referrerPolicy="no-referrer" className="h-12 w-12 rounded border object-contain" />
              <span className="text-gray-600">{t(`${copy}.origin11`, '1:1 原图')}</span>
            </div>
          )}
          {row.origin_3_4_url && (
            <div className="flex flex-col gap-1">
              <img src={row.origin_3_4_url} alt={t(`${copy}.origin34`, '3:4 原图')}
                loading="lazy" referrerPolicy="no-referrer" className="h-12 w-12 rounded border object-contain" />
              <span className="text-gray-600">{t(`${copy}.origin34`, '3:4 原图')}</span>
            </div>
          )}
        </div>
      )}
      {experiments.map((exp, index) => (
        <div key={`${exp.task_id ?? 'exp'}-${index}`} className="rounded bg-slate-50 p-2 space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            {exp.task_id && <span className="text-gray-700">{t(`${copy}.taskId`, { id: exp.task_id })}</span>}
            {exp.source && <span className="rounded bg-white px-1.5 py-0.5 border text-gray-700">{exp.source}</span>}
            {exp.status && (
              <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-indigo-700">
                {t(`${copy}.testStatusMap.${exp.status}`,
                   { defaultValue: `测图状态 ${exp.status}`, status: exp.status })}
              </span>
            )}
          </div>
          <div className="flex flex-wrap gap-3">
            {exp.images_1_1.length > 0 && (
              <div role="group" aria-label={t(`${copy}.ratio11`, '1:1 对照图')} className="space-y-1">
                <p className="text-gray-600">{t(`${copy}.ratio11`, '1:1 对照图')}</p>
                <div className="flex flex-wrap gap-1.5">
                  {exp.images_1_1.map((url, idx) => (
                    <img key={`${url}-${idx}`} src={url} alt={t(`${copy}.ratio11Image`, '1:1 对照图 {{index}}', { index: idx + 1 })}
                      loading="lazy" referrerPolicy="no-referrer" className="h-12 w-12 rounded border bg-white object-contain" />
                  ))}
                </div>
              </div>
            )}
            {exp.images_3_4.length > 0 && (
              <div role="group" aria-label={t(`${copy}.ratio34`, '3:4 对照图')} className="space-y-1">
                <p className="text-gray-600">{t(`${copy}.ratio34`, '3:4 对照图')}</p>
                <div className="flex flex-wrap gap-1.5">
                  {exp.images_3_4.map((url, idx) => (
                    <img key={`${url}-${idx}`} src={url} alt={t(`${copy}.ratio34Image`, '3:4 对照图 {{index}}', { index: idx + 1 })}
                      loading="lazy" referrerPolicy="no-referrer" className="h-12 w-12 rounded border bg-white object-contain" />
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      ))}
    </div>
  )
}

export function QianniuMaterialEntries({ storeId }: { storeId: string }) {
  const { t } = useTranslation()
  const panelId = useId()
  const [entry, setEntry] = useState<Entry | null>(null)
  const [page, setPage] = useState(1)
  const [itemId, setItemId] = useState<string | null>(null)
  const [listAttempt, setListAttempt] = useState(0)
  const [slotAttempt, setSlotAttempt] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  const [refreshError, setRefreshError] = useState<string | null>(null)
  const root = `/api/stores/${encodeURIComponent(storeId)}/main-3-4`
  const entryUrl = entry ? `${root}/material-entries/${entry}` : null
  const result = useMaterialRead<MaterialPage>(entryUrl ? `${entryUrl}?page=${page}` : null, listAttempt)
  const slots = useMaterialRead<MaterialSlots>(entry && itemId ? `${root}/materials/${encodeURIComponent(itemId)}/slots` : null, slotAttempt)
  const current = result && 'data' in result ? result.data : null

  const refresh = async () => {
    if (!entryUrl || refreshing) return
    setRefreshing(true)
    setRefreshError(null)
    try {
      await api.post(`${entryUrl}/refresh?page=${page}`, {})
      setListAttempt(value => value + 1)
    } catch (error) {
      const detail = (error as { detail?: { message?: string } } | null)?.detail
      setRefreshError(detail?.message || t(`${copy}.${queryError(error)}`))
    } finally {
      setRefreshing(false)
    }
  }

  const changeEntry = (next: Entry | null) => {
    setRefreshError(null)
    setEntry(next)
    setPage(1)
    setItemId(null)
    setListAttempt(value => value + 1)
  }
  const changePage = (next: number) => {
    setPage(next)
    setItemId(null)
    setListAttempt(value => value + 1)
  }
  const showSlots = (id: string) => {
    setItemId(value => value === id ? null : id)
    setSlotAttempt(value => value + 1)
  }
  const notice = (message: string, retry: () => void) => (
    <div className="flex flex-wrap items-center gap-2 rounded bg-amber-50 p-2 text-amber-950">
      <span role="alert">{t(`${copy}.${message}`)}</span>
      <button type="button" className={button} onClick={retry}>{t(`${copy}.retry`)}</button>
    </div>
  )

  return (
    <section className="mx-3 mt-3 shrink-0 rounded-lg border bg-white p-3 text-xs text-gray-800"
      aria-label={t(`${copy}.title`)}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{t(`${copy}.title`)}</span>
        <button type="button" className={button} aria-controls={panelId}
          aria-expanded={entry === 'center' || entry === 'feeds'}
          onClick={() => changeEntry(entry === 'center' || entry === 'feeds' ? null : 'center')}>
          {t(`${copy}.center`)}
        </button>
        <button type="button" className={button} aria-controls={panelId}
          aria-expanded={entry === 'tests'}
          onClick={() => changeEntry(entry === 'tests' ? null : 'tests')}>
          {t(`${copy}.tests`)}
        </button>
      </div>
      <div id={panelId} hidden={entry === null} className="mt-2 space-y-2">
        {entry && entry !== 'tests' && (
          <div className="flex gap-2">
            <button type="button" className={button} aria-pressed={entry === 'center'}
              onClick={() => { if (entry !== 'center') changeEntry('center') }}>
              {t(`${copy}.products`)}
            </button>
            <button type="button" className={button} aria-pressed={entry === 'feeds'}
              onClick={() => { if (entry !== 'feeds') changeEntry('feeds') }}>
              {t(`${copy}.feeds`)}
            </button>
          </div>
        )}
        {entry && (
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={button} disabled={refreshing}
              onClick={refresh}>{t(`${copy}.refresh`, '刷新')}</button>
            {refreshing && <span role="status">{t('common.loading')}</span>}
            {current?.fetched_at && (
              <time dateTime={current.fetched_at}>
                {t(`${copy}.fetchedAt`, '已抓取：{{date}}', { date: new Date(current.fetched_at).toLocaleString() })}
              </time>
            )}
          </div>
        )}
        {refreshError && <p role="alert">{refreshError}</p>}
        {entry && !result && <p role="status">{t('common.loading')}</p>}
        {result && 'error' in result
          && notice(
            result.message || t(`${copy}.${result.error}`),
            () => setListAttempt(value => value + 1),
          )}
        {current && (
          <>
            {current.items.length === 0 ? (
              <p>{current.fetched_at === null
                ? t(`${copy}.notFetched`, '本页尚未入库，请点击刷新。')
                : t(`${copy}.empty`)}</p>
            ) : (
              <ul className="grid max-h-96 gap-2 overflow-y-auto">
                {current.items.map((row, index) => {
                  const summaries = row.summaries ?? []
                  const tags = row.tags ?? []
                  const experiments = row.experiments ?? []
                  return (
                    <li key={`${row.task_id ?? row.item_id}-${index}`} className="rounded border p-2">
                      <div className="flex flex-wrap items-center gap-2">
                        {row.cover_url && (
                          <img src={row.cover_url} alt={row.title || row.item_id || t(`${copy}.cover`, '商品封面')}
                            loading="lazy" referrerPolicy="no-referrer" className="h-10 w-10 rounded border object-contain" />
                        )}
                        <strong>{row.title || row.item_id || row.task_id}</strong>
                        {row.item_id && row.title && <span className="text-gray-600">{row.item_id}</span>}
                        {row.item_status && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-700">{row.item_status}</span>
                        )}
                        {row.status && entry !== 'tests' && (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-700">{row.status}</span>
                        )}
                        {row.price && <span className="text-gray-600">¥{row.price}</span>}
                        {entry === 'tests' && row.task_id && (
                          <span className="text-gray-600">{t(`${copy}.taskId`, { id: row.task_id })}</span>
                        )}
                        {entry === 'tests' && !row.task_id && experiments.length === 0 && (
                          <span className="rounded bg-gray-100 px-1.5 py-0.5 text-gray-600">
                            {t(`${copy}.notTested`, '未开测图')}
                          </span>
                        )}
                        {entry === 'tests' && row.status && (
                          <span className="rounded bg-indigo-50 px-1.5 py-0.5 text-indigo-700">
                            {t(`${copy}.testStatus`, '测图状态 {{status}}', { status: row.status })}
                          </span>
                        )}
                        {entry !== 'tests' && row.item_id && (
                          <button type="button" className={button} aria-expanded={itemId === row.item_id}
                            onClick={() => { if (row.item_id) showSlots(row.item_id) }}>
                            {t(`${copy}.viewSlots`)}
                          </button>
                        )}
                      </div>
                      {summaries.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-1.5" aria-label={t(`${copy}.materialSummary`, '素材摘要')}>
                          {summaries.map((summary, sIdx) => (
                            <span key={`${summary.name || summary.label}-${sIdx}`}
                              className="rounded border bg-slate-50 px-1.5 py-0.5 text-gray-700">
                              <span>{summary.label || summary.group || summary.name}</span>
                              {summary.count !== null && <span> ({summary.count})</span>}
                              {summary.text && <span>: {summary.text}</span>}
                              {summary.status && <span className="text-gray-500"> · {summary.status}</span>}
                            </span>
                          ))}
                        </div>
                      )}
                      {tags.length > 0 && (
                        <div className="mt-2 flex flex-wrap gap-1.5" aria-label={t(`${copy}.feedTags`, '搜推标签')}>
                          {tags.map(tag => (
                            <span key={tag} className="rounded bg-blue-50 px-1.5 py-0.5 text-blue-800">{tag}</span>
                          ))}
                        </div>
                      )}
                      {entry === 'tests' && (experiments.length > 0 || row.origin_1_1_url || row.origin_3_4_url) && (
                        <TestExperiments row={row} />
                      )}
                      {row.materials.length > 0 && !(entry === 'tests' && experiments.length > 0) && (
                        <div className="mt-2 flex flex-wrap gap-2">
                          {row.materials.map((material, materialIndex) => (
                            <div key={`${material.url}-${materialIndex}`} className="flex flex-col gap-1">
                              <img src={material.url} alt={t(`${copy}.image`, { index: materialIndex + 1 })}
                                loading="lazy" referrerPolicy="no-referrer" className="h-12 w-12 rounded border object-contain" />
                              {material.kind && <span>{material.kind}</span>}
                              {material.status && <span>{material.status}</span>}
                            </div>
                          ))}
                        </div>
                      )}
                      {itemId && itemId === row.item_id && (
                        slots ? (
                          'data' in slots ? <SlotPreview slots={slots.data} /> :
                            notice(slots.error, () => setSlotAttempt(value => value + 1))
                        ) : <p role="status" className="mt-2">{t('common.loading')}</p>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className={button} disabled={page <= 1}
                onClick={() => changePage(page - 1)}>{t(`${copy}.previous`)}</button>
              <span>{t(`${copy}.page`, { page: current.current_page, total: current.total })}</span>
              <button type="button" className={button} disabled={page * current.page_size >= current.total}
                onClick={() => changePage(page + 1)}>{t(`${copy}.next`)}</button>
            </div>
          </>
        )}
      </div>
    </section>
  )
}
