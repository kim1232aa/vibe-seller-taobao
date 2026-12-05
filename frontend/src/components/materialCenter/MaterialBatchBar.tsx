import { useState } from 'react'
import type { MaterialBatchJobOut, MaterialBatchSlotType } from '../../materialCenterTypes'
import { canResumeMaterialBatch, isMaterialBatchActive } from './useMaterialBatch'

const SLOT_LABELS: Record<MaterialBatchSlotType, string> = {
  white_bg: '白底图',
  transparent: '透明图',
  scene: '场景图',
  copy: '卖点文案',
}

const STATUS_META: Record<MaterialBatchJobOut['status'], { label: string; cls: string }> = {
  queued: { label: '排队中', cls: 'bg-indigo-100 text-indigo-800' },
  running: { label: '批量执行中', cls: 'bg-indigo-600 text-white' },
  stopping: { label: '停止中（等待当前卡位完成）', cls: 'bg-amber-500 text-white' },
  stopped: { label: '已停止', cls: 'bg-amber-100 text-amber-800' },
  interrupted: { label: '运行中断（可继续）', cls: 'bg-rose-100 text-rose-800' },
  completed: { label: '已完成', cls: 'bg-emerald-100 text-emerald-800' },
  failed: { label: '异常结束', cls: 'bg-rose-600 text-white' },
}

const SLOT_STATUS_STYLE: Record<string, string> = {
  queued: 'bg-gray-100 text-gray-600',
  running: 'bg-indigo-100 text-indigo-700 font-medium',
  succeeded: 'bg-emerald-100 text-emerald-800',
  skipped: 'bg-sky-100 text-sky-800',
  failed: 'bg-rose-100 text-rose-800',
  stopped: 'bg-amber-100 text-amber-800',
  interrupted: 'bg-rose-100 text-rose-800',
}

const SLOT_STATUS_TEXT: Record<string, string> = {
  queued: '排队',
  running: '生成中',
  succeeded: '成功',
  skipped: '已跳过',
  failed: '失败',
  stopped: '已停止',
  interrupted: '中断',
}

export interface MaterialBatchBarProps {
  job: MaterialBatchJobOut
  submitting: boolean
  stopping: boolean
  onStop: () => void
  onResumePending: () => void
  onRedoAll: () => void
  onDismiss: () => void
}

export function MaterialBatchBar({
  job,
  submitting,
  stopping,
  onStop,
  onResumePending,
  onRedoAll,
  onDismiss,
}: MaterialBatchBarProps) {
  const [expanded, setExpanded] = useState(false)
  const active = isMaterialBatchActive(job)
  const resumable = canResumeMaterialBatch(job)
  const meta = STATUS_META[job.status]
  const pct = job.total > 0 ? Math.min(100, Math.round((job.completed / job.total) * 100)) : 0
  const activeSlot = job.slots.find(s => s.slot_key === job.current_slot_key || s.status === 'running')
  const remainingCount = job.total - job.succeeded - job.skipped

  return (
    <div
      data-testid="mc-batch-bar"
      className="mx-3 mt-2 rounded-lg border border-indigo-200 bg-white px-3.5 py-2.5 shadow-sm space-y-2 shrink-0"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${meta.cls}`}>
            {meta.label}
          </span>
          <span className="font-medium text-gray-800">
            进度 {job.completed}/{job.total} 格（{pct}%）
          </span>
          <span className="text-gray-500">
            成功 {job.succeeded} · 跳过 {job.skipped} · 失败 {job.failed}
            {job.stopped > 0 ? ` · 已停 ${job.stopped}` : ''}
            {job.interrupted > 0 ? ` · 中断 ${job.interrupted}` : ''}
          </span>
          {activeSlot && (
            <span className="text-indigo-700">
              当前：{activeSlot.item_title || activeSlot.item_id} · {SLOT_LABELS[activeSlot.slot_type]}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setExpanded(v => !v)}
            className="px-2 py-1 text-[11px] border border-gray-200 rounded hover:bg-gray-50 text-gray-600"
          >
            {expanded ? '收起卡位明细' : '查看卡位明细'}
          </button>

          {active ? (
            <button
              type="button"
              data-testid="mc-batch-stop-btn"
              disabled={stopping || job.status === 'stopping'}
              onClick={onStop}
              className="px-3 py-1 text-xs font-medium bg-rose-600 text-white rounded hover:bg-rose-700 disabled:opacity-50"
            >
              {stopping || job.status === 'stopping'
                ? '正在停止（等当前卡位完成）…'
                : '当前卡位结束后停止'}
            </button>
          ) : (
            <>
              {resumable && remainingCount > 0 && (
                <button
                  type="button"
                  data-testid="mc-batch-resume-btn"
                  disabled={submitting}
                  onClick={onResumePending}
                  className="px-3 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
                >
                  继续剩余（{remainingCount} 格，跳过成功格）
                </button>
              )}
              <button
                type="button"
                data-testid="mc-batch-redo-all-btn"
                disabled={submitting}
                onClick={onRedoAll}
                className="px-3 py-1 text-xs font-medium bg-white border border-gray-300 text-gray-700 rounded hover:bg-gray-50 disabled:opacity-50"
              >
                重做全部（{job.total} 格）
              </button>
              <button
                type="button"
                onClick={onDismiss}
                className="px-1.5 py-0.5 text-xs text-gray-400 hover:text-gray-700"
                aria-label="收起批次栏"
              >
                ✕
              </button>
            </>
          )}
        </div>
      </div>

      <div className="h-1.5 w-full rounded-full bg-gray-100 overflow-hidden">
        <div
          className={`h-full transition-all ${job.failed > 0 ? 'bg-amber-500' : active ? 'bg-indigo-600' : 'bg-emerald-500'}`}
          style={{ width: `${pct}%` }}
        />
      </div>

      {expanded && (
        <div className="flex flex-wrap gap-1.5 pt-1 max-h-36 overflow-y-auto">
          {job.slots.map(s => (
            <span
              key={s.slot_key}
              title={s.error || undefined}
              className={`px-2 py-0.5 rounded text-[11px] ${SLOT_STATUS_STYLE[s.status] || 'bg-gray-100 text-gray-600'}`}
            >
              {s.item_id} · {SLOT_LABELS[s.slot_type]}：{SLOT_STATUS_TEXT[s.status] || s.status}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}
