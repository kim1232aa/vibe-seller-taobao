import type { BatchPublicItem } from '../../videoStudioTypes'

const PIPELINE_STEPS: ReadonlyArray<{
  key: string
  short: string
  label: string
}> = [
  { key: 'create', short: '创建', label: '创建项目' },
  { key: 'resolve', short: '解析', label: '解析链接' },
  { key: 'stage1', short: '拆解', label: '阶段 1 · 拆解' },
  { key: 'products', short: '产品图', label: '上传产品图' },
  { key: 'stage2', short: '产品', label: '阶段 2 · 产品' },
  { key: 'stage3', short: '改写', label: '阶段 3 · 改写' },
  { key: 'stage4', short: '参考帧', label: '阶段 4 · 参考帧' },
  { key: 'stage6', short: '出片模板', label: '阶段 6 · 出片模板' },
  { key: 'stage7', short: '轮播合成', label: '阶段 7 · 轮播合成' },
  { key: 'save', short: '保存', label: '保存成片' },
]

const STEP_INDEX = new Map(PIPELINE_STEPS.map((s, i) => [s.key, i]))

function itemProgressPct(item: BatchPublicItem): number {
  if (item.status === 'done') return 100
  if (item.status === 'waiting') return 0
  const idx = item.step ? STEP_INDEX.get(item.step) : undefined
  if (idx === undefined) return item.status === 'running' ? 8 : 0
  return Math.min(95, Math.round(((idx + 1) / PIPELINE_STEPS.length) * 100))
}

export function BatchQueueList({
  items,
  isRunning,
  submitting,
  onSelectProjectId,
  onRetryItem,
}: {
  items: BatchPublicItem[]
  isRunning: boolean
  submitting: boolean
  onSelectProjectId: (projectId: string) => void
  onRetryItem: (itemIndex: number) => void
}) {
  if (items.length === 0) return null
  return (
    <ol
      data-testid="vs-batch-queue"
      className="space-y-2 max-h-96 overflow-y-auto pt-1"
    >
      {items.map((item, idx) => {
        const activeIdx = item.step ? (STEP_INDEX.get(item.step) ?? -1) : -1
        const pct = itemProgressPct(item)
        return (
          <li
            key={`${item.url}-${idx}`}
            data-testid={`vs-batch-item-${idx}`}
            className="p-2.5 rounded-lg border border-gray-200 bg-gray-50/70 space-y-1.5 text-xs"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <span className="font-mono text-[11px] font-semibold text-gray-500">
                  {String(idx + 1).padStart(2, '0')}
                </span>
                {item.project_id && (
                  <button
                    type="button"
                    onClick={() => onSelectProjectId(item.project_id)}
                    className="px-1.5 py-0.5 text-[11px] bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100"
                  >
                    #{item.project_id} ↗
                  </button>
                )}
                <span className="truncate text-gray-800 max-w-sm">
                  {item.url}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                {item.status === 'failed' && !isRunning && (
                  <button
                    type="button"
                    data-testid={`vs-batch-retry-item-${idx}`}
                    disabled={submitting}
                    onClick={() => onRetryItem(idx)}
                    className="px-2 py-0.5 text-[11px] bg-rose-600 text-white rounded hover:bg-rose-700 disabled:opacity-50"
                  >
                    重试此项
                  </button>
                )}
                <span
                  className={`px-2 py-0.5 rounded text-[11px] font-medium ${
                    item.status === 'done'
                      ? 'bg-emerald-100 text-emerald-800'
                      : item.status === 'failed'
                        ? 'bg-rose-100 text-rose-800'
                        : item.status === 'running'
                          ? 'bg-indigo-100 text-indigo-800'
                          : item.status === 'stopped'
                            ? 'bg-orange-100 text-orange-800'
                            : 'bg-gray-100 text-gray-700'
                  }`}
                >
                  {item.note || item.label || item.status} ({pct}%)
                </span>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-1 text-[10px]">
              {PIPELINE_STEPS.map((st, sIdx) => {
                const isDone = item.status === 'done' || sIdx < activeIdx
                const isCur = item.status !== 'done' && sIdx === activeIdx
                return (
                  <span
                    key={st.key}
                    title={st.label}
                    className={`px-1.5 py-0.5 rounded ${
                      isDone
                        ? 'bg-emerald-100 text-emerald-800'
                        : isCur && item.status === 'failed'
                          ? 'bg-rose-200 text-rose-900 font-semibold'
                          : isCur && item.status === 'stopped'
                            ? 'bg-orange-200 text-orange-900'
                            : isCur
                              ? 'bg-indigo-600 text-white font-semibold'
                              : 'bg-white border border-gray-200 text-gray-400'
                    }`}
                  >
                    {st.short}
                  </span>
                )
              })}
            </div>

            {item.file && (
              <div className="text-[11px] text-emerald-700 truncate">
                已导出产物：{item.file}
              </div>
            )}
          </li>
        )
      })}
    </ol>
  )
}
