import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'

export const PAGE_SIZE_OPTIONS = [20, 50, 100] as const

export interface WorkbenchPaginationProps {
  total: number
  page: number
  pageSize: number
  loading?: boolean
  onPageChange: (page: number) => void
  onPageSizeChange: (size: number) => void
}

export function WorkbenchPagination({
  total,
  page,
  pageSize,
  loading = false,
  onPageChange,
  onPageSizeChange,
}: WorkbenchPaginationProps) {
  const { t } = useTranslation()
  const totalPages = Math.max(1, Math.ceil(total / Math.max(1, pageSize)))
  const [jumpInput, setJumpInput] = useState(String(page))

  useEffect(() => {
    setJumpInput(String(page))
  }, [page])

  const commitJump = () => {
    const parsed = Number.parseInt(jumpInput.trim(), 10)
    if (!Number.isFinite(parsed)) {
      setJumpInput(String(page))
      return
    }
    const clamped = Math.max(1, Math.min(totalPages, parsed))
    setJumpInput(String(clamped))
    if (clamped !== page) onPageChange(clamped)
  }

  return (
    <div
      data-testid="workbench-pagination"
      className="px-3 py-2 border-t border-gray-200 bg-gray-50/70 text-xs text-gray-600 shrink-0 flex flex-wrap items-center justify-between gap-2"
    >
      <div className="flex items-center gap-3">
        <span data-testid="pagination-total">
          {t('mainImageWorkbench.pagination.total', {
            count: total,
            defaultValue: `共 ${total} 件`,
          })}
        </span>
        <label className="inline-flex items-center gap-1.5">
          <span>{t('mainImageWorkbench.pagination.pageSizeLabel', '每页')}</span>
          <select
            data-testid="pagination-page-size"
            value={pageSize}
            disabled={loading}
            onChange={e => onPageSizeChange(Number(e.target.value))}
            className="px-1.5 py-0.5 border border-gray-300 rounded bg-white text-gray-800 text-xs focus:outline-none focus:ring-1 focus:ring-indigo-500 disabled:opacity-50"
          >
            {PAGE_SIZE_OPTIONS.map(opt => (
              <option key={opt} value={opt}>
                {t('mainImageWorkbench.pagination.pageSizeOption', {
                  count: opt,
                  defaultValue: `${opt} 条/页`,
                })}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="flex items-center gap-2 flex-wrap">
        <button
          type="button"
          data-testid="pagination-prev"
          disabled={loading || page <= 1}
          onClick={() => onPageChange(page - 1)}
          className="px-2 py-1 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-100 disabled:opacity-40 disabled:cursor-not-allowed"
        >
          {t('mainImageWorkbench.pagination.prev', '上一页')}
        </button>
        <span data-testid="pagination-info" className="tabular-nums text-gray-700">
          {t('mainImageWorkbench.pagination.pageInfo', {
            page,
            totalPages,
            defaultValue: `第 ${page} / ${totalPages} 页`,
          })}
        </span>
        <button
          type="button"
          data-testid="pagination-next"
          disabled={loading || page >= totalPages}
          onClick={() => onPageChange(page + 1)}
          className="px-2 py-1 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-100 disabled:opacity-40 disabled:cursor-not-allowed"
        >
          {t('mainImageWorkbench.pagination.next', '下一页')}
        </button>
        <label className="inline-flex items-center gap-1">
          <span>{t('mainImageWorkbench.pagination.jumpLabel', '跳转')}</span>
          <input
            type="number"
            min={1}
            max={totalPages}
            data-testid="pagination-jump-input"
            value={jumpInput}
            disabled={loading || totalPages <= 1}
            onChange={e => setJumpInput(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter') commitJump()
            }}
            className="w-14 px-1.5 py-0.5 border border-gray-300 rounded bg-white text-gray-800 text-xs tabular-nums focus:outline-none focus:ring-1 focus:ring-indigo-500 disabled:opacity-50"
          />
          <button
            type="button"
            data-testid="pagination-jump-btn"
            disabled={loading || totalPages <= 1}
            onClick={commitJump}
            className="px-2 py-0.5 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-100 disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {t('mainImageWorkbench.pagination.jumpGo', '跳转')}
          </button>
        </label>
      </div>
    </div>
  )
}
