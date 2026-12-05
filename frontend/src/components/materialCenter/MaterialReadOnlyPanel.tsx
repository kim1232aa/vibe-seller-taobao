import { useCallback, useEffect, useState } from 'react'
import { materialCenterApi } from '../../materialCenterApi'

interface ReadOnlyRow {
  item_id: string | null
  task_id?: string | null
  title: string
  status?: string | null
  item_status?: string | null
  cover_url?: string | null
  price?: string | null
  tags?: string[]
  materials: Array<{ url: string; kind?: string | null; status?: string | null }>
}

interface ReadOnlyPage {
  current_page: number
  page_size: number
  total: number
  items: ReadOnlyRow[]
  fetched_at: string | null
}

export function MaterialReadOnlyPanel({ storeId }: { storeId: string }) {
  const [entry, setEntry] = useState<'feeds' | 'tests'>('feeds')
  const [page, setPage] = useState(1)
  const [data, setData] = useState<ReadOnlyPage | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async (targetEntry: 'feeds' | 'tests', targetPage: number) => {
    setLoading(true)
    setError(null)
    try {
      const res = await materialCenterApi.getReadOnly(storeId, targetEntry, targetPage)
      setData(res as ReadOnlyPage)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }, [storeId])

  useEffect(() => {
    void load(entry, page)
  }, [entry, page, load])

  const refresh = async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await materialCenterApi.refreshReadOnly(storeId, entry, page)
      setData(res as ReadOnlyPage)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="p-4 space-y-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 bg-white border border-gray-200 rounded-lg p-3">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => { setEntry('feeds'); setPage(1) }}
            className={`px-3 py-1 rounded-md font-medium ${entry === 'feeds' ? 'bg-indigo-600 text-white' : 'bg-gray-100 text-gray-700 hover:bg-gray-200'}`}
          >
            搜推素材（只读）
          </button>
          <button
            type="button"
            onClick={() => { setEntry('tests'); setPage(1) }}
            className={`px-3 py-1 rounded-md font-medium ${entry === 'tests' ? 'bg-indigo-600 text-white' : 'bg-gray-100 text-gray-700 hover:bg-gray-200'}`}
          >
            素材测试（只读）
          </button>
        </div>

        <div className="flex items-center gap-2">
          {data?.fetched_at && (
            <span className="text-gray-500">
              上次拉取：{new Date(data.fetched_at).toLocaleString()}
            </span>
          )}
          <button
            type="button"
            disabled={loading}
            onClick={() => void refresh()}
            className="px-3 py-1 bg-indigo-600 text-white rounded-md hover:bg-indigo-700 disabled:opacity-50"
          >
            {loading ? '同步中…' : '从千牛同步本页'}
          </button>
          <a
            href="https://myseller.taobao.com/home.htm/material-center/material-management"
            target="_blank"
            rel="noreferrer"
            className="px-3 py-1 bg-white border border-gray-300 text-gray-700 rounded-md hover:bg-gray-50"
          >
            打开千牛素材中心 ↗
          </a>
        </div>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-rose-800">
          {error}
        </div>
      )}

      {data && (
        <div className="bg-white border border-gray-200 rounded-lg p-3 space-y-2">
          {data.items.length === 0 ? (
            <p className="py-8 text-center text-gray-400">
              {data.fetched_at === null ? '本页尚未拉取过数据，点击右上角「从千牛同步本页」。' : '暂无记录'}
            </p>
          ) : (
            <ul className="divide-y divide-gray-100">
              {data.items.map((row, idx) => (
                <li key={`${row.item_id ?? row.task_id}-${idx}`} className="py-2.5 flex items-start gap-3">
                  {row.cover_url && (
                    <img src={row.cover_url} alt={row.title} referrerPolicy="no-referrer" className="w-12 h-12 rounded border object-cover shrink-0" />
                  )}
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="font-medium text-gray-900">{row.title || row.item_id}</div>
                    <div className="flex flex-wrap gap-2 text-[11px] text-gray-500">
                      {row.item_id && <span>ID: {row.item_id}</span>}
                      {row.status && <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700">{row.status}</span>}
                      {row.tags?.map(tag => (
                        <span key={tag} className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700">{tag}</span>
                      ))}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}

          <div className="flex items-center justify-between pt-2 border-t border-gray-100">
            <span className="text-gray-500">第 {data.current_page} 页 · 共 {data.total} 条</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={page <= 1 || loading}
                onClick={() => setPage(p => Math.max(1, p - 1))}
                className="px-2.5 py-1 border rounded disabled:opacity-40"
              >
                上一页
              </button>
              <button
                type="button"
                disabled={page * data.page_size >= data.total || loading}
                onClick={() => setPage(p => p + 1)}
                className="px-2.5 py-1 border rounded disabled:opacity-40"
              >
                下一页
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
