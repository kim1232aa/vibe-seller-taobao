import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { buyerShowApi } from '../../buyerShowApi'
import type {
  BuyerShowColorQueue,
  BuyerShowHumanDecision,
  BuyerShowTask,
} from '../../buyerShowTypes'
import { isCircuitBrokenTask } from './batchTypes'

export interface BuyerShowTaskCardProps {
  task: BuyerShowTask
  colorQueues: BuyerShowColorQueue[]
  selected: boolean
  busy: boolean
  onToggleSelect: (taskId: string) => void
  onReverse: (taskId: string) => void
  onGenerate: (taskId: string, opts?: { colorId?: string; forceReverse?: boolean }) => void
  onTrimBorders: (taskId: string) => void
  onHumanReview: (taskId: string, decision: BuyerShowHumanDecision, note: string) => void
  onDelete: (taskId: string) => void
  onPreview: (url: string, title?: string) => void
}

function StatusBadge({
  status,
  circuitBroken,
}: {
  status: BuyerShowTask['status'] | string
  circuitBroken: boolean
}) {
  const { t } = useTranslation()
  if (circuitBroken) {
    return (
      <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-orange-100 text-orange-800 border border-orange-200">
        {t('buyerShow.status.circuitBroken', '因熔断未执行')}
      </span>
    )
  }
  const styles: Record<string, string> = {
    pending: 'bg-gray-100 text-gray-700',
    running: 'bg-sky-100 text-sky-700',
    succeeded: 'bg-emerald-100 text-emerald-800',
    failed: 'bg-rose-100 text-rose-800',
    stopped: 'bg-amber-100 text-amber-800',
  }
  const labels: Record<string, string> = {
    pending: '待生成',
    running: '处理中…',
    succeeded: '生成完成',
    failed: '生成失败',
    stopped: '已停止',
  }
  const key = status in labels ? status : 'pending'
  return (
    <span className={`px-2 py-0.5 rounded-full text-[11px] font-medium ${styles[key]}`}>
      {labels[key]}
    </span>
  )
}

export function BuyerShowTaskCard({
  task,
  colorQueues,
  selected,
  busy,
  onToggleSelect,
  onReverse,
  onGenerate,
  onTrimBorders,
  onHumanReview,
  onDelete,
  onPreview,
}: BuyerShowTaskCardProps) {
  const { t } = useTranslation()
  const [selectedColorId, setSelectedColorId] = useState<string>('')
  const [reviewNote, setReviewNote] = useState<string>(task.human_review?.note ?? '')
  const [showRawReport, setShowRawReport] = useState(false)

  const circuitBroken = isCircuitBrokenTask(task)
  const reviewDecision = task.human_review?.decision
  const hasOutputs = task.status === 'succeeded' && task.splits.length > 0

  return (
    <article
      data-testid={`buyershow-task-${task.task_id}`}
      className="bg-white border border-gray-200 rounded-xl shadow-xs overflow-hidden"
    >
      {/* Header */}
      <div className="px-4 py-2.5 bg-gray-50 border-b border-gray-200 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <input
            type="checkbox"
            checked={selected}
            onChange={() => onToggleSelect(task.task_id)}
            aria-label={`选中任务 ${task.source_filename}`}
            className="rounded border-gray-300 text-indigo-600"
          />
          <span className="text-xs font-bold text-gray-900 truncate" title={task.source_relative_path || task.source_filename}>
            {task.source_relative_path || task.source_filename || task.title}
          </span>
          <StatusBadge status={task.status} circuitBroken={circuitBroken} />
          <span className="text-[11px] px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700">
            {task.mode === 'triptych' ? '27:16 三联→3×9:16' : `${task.aspect_ratio} 单图`}
          </span>
          {task.engine_mode === 'chatgpt_same_conv' && (
            <span className="text-[11px] px-1.5 py-0.5 rounded bg-violet-100 text-violet-800 font-medium">
              ChatGPT同会话{task.conversation_id ? ` (${task.conversation_id.slice(0, 8)})` : ''}
            </span>
          )}
          {task.elapsed_s != null && (
            <span className="text-[11px] text-gray-500 font-mono">{task.elapsed_s}s</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <select
            aria-label={`指定色系 ${task.source_filename}`}
            value={selectedColorId}
            onChange={e => setSelectedColorId(e.target.value)}
            className="px-2 py-1 text-[11px] border border-gray-300 rounded bg-white text-gray-700"
          >
            <option value="">色系：按反推自动匹配</option>
            {colorQueues.map(q => (
              <option key={q.id} value={q.id}>
                指定：{q.name} ({q.count}张)
              </option>
            ))}
          </select>

          <button
            type="button"
            disabled={busy || task.status === 'running'}
            onClick={() => onReverse(task.task_id)}
            className="px-2.5 py-1 text-xs border border-gray-300 bg-white hover:bg-gray-100 text-gray-700 rounded-md disabled:opacity-50"
          >
            视觉反推
          </button>

          <button
            type="button"
            disabled={busy || task.status === 'running'}
            onClick={() =>
              onGenerate(task.task_id, {
                colorId: selectedColorId || undefined,
                forceReverse: task.status === 'succeeded',
              })
            }
            className="px-2.5 py-1 text-xs font-medium bg-indigo-600 hover:bg-indigo-700 text-white rounded-md disabled:opacity-50"
          >
            {task.status === 'succeeded' ? '重新生成' : '生成买家秀'}
          </button>

          {hasOutputs && (
            <button
              type="button"
              disabled={busy}
              onClick={() => onTrimBorders(task.task_id)}
              className="px-2.5 py-1 text-xs border border-gray-300 bg-white hover:bg-gray-100 text-gray-700 rounded-md disabled:opacity-50"
            >
              去白边
            </button>
          )}

          <button
            type="button"
            disabled={busy}
            onClick={() => onDelete(task.task_id)}
            className="px-2 py-1 text-xs text-rose-600 hover:bg-rose-50 rounded-md disabled:opacity-50"
          >
            删除
          </button>
        </div>
      </div>

      {/* Failure / Stopped / Circuit-Broken Banner */}
      {(task.status === 'failed' || task.status === 'stopped' || circuitBroken) && (
        <div
          role="alert"
          className={`px-4 py-2 border-b text-xs flex flex-wrap items-center gap-2 ${
            circuitBroken
              ? 'bg-orange-50 border-orange-200 text-orange-900'
              : task.status === 'stopped'
                ? 'bg-amber-50 border-amber-200 text-amber-800'
                : 'bg-rose-50 border-rose-200 text-rose-800'
          }`}
        >
          <span className="font-semibold">
            {circuitBroken
              ? t('buyerShow.task.circuitBrokenLabel', '熔断跳过（未执行）')
              : task.status === 'stopped'
                ? '已停止'
                : '失败原因'}
            {task.error_code ? ` [${task.error_code}]` : ''}：
          </span>
          <span>
            {task.error_message ||
              (circuitBroken
                ? t('buyerShow.task.circuitBrokenDefault', '连续失败触发自动熔断，本任务未执行')
                : '未知错误')}
          </span>
        </div>
      )}

      {/* Reverse Inference & Color Match Banner */}
      {(task.reverse_info || task.matched_color_name || task.decision_reason) && (
        <div className="px-4 py-2 bg-indigo-50/40 border-b border-gray-200 text-xs space-y-1">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              {task.detected_color && (
                <span className="px-2 py-0.5 rounded bg-white border border-gray-200 text-gray-700">
                  反推主色：<strong>{task.detected_color}</strong>
                </span>
              )}
              {task.matched_color_name && (
                <span className="px-2 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800">
                  匹配色系：<strong>{task.matched_color_name}</strong>
                  {task.is_fallback_color ? '（兜底抽取）' : ''}
                </span>
              )}
              {task.decision_reason && (
                <span className="text-[11px] text-gray-600">{task.decision_reason}</span>
              )}
            </div>
            {task.reverse_info?.raw_report && (
              <button
                type="button"
                onClick={() => setShowRawReport(v => !v)}
                className="text-[11px] text-indigo-600 hover:underline"
              >
                {showRawReport ? '收起完整反推' : '查看反推详情'}
              </button>
            )}
          </div>
          {task.reverse_info?.scene_prompt_cn && (
            <p className="text-[11px] text-gray-700 leading-relaxed">
              <span className="font-semibold text-gray-800">反推场景提示词：</span>
              {task.reverse_info.scene_prompt_cn}
            </p>
          )}
          {showRawReport && task.reverse_info?.raw_report && (
            <pre className="mt-1 p-2 bg-white border border-gray-200 rounded text-[11px] text-gray-700 whitespace-pre-wrap max-h-40 overflow-y-auto">
              {task.reverse_info.raw_report}
            </pre>
          )}
        </div>
      )}

      {/* 3-Column Visual Grid */}
      <div className="p-3 grid grid-cols-1 md:grid-cols-[140px_130px_1fr] gap-3">
        {/* Column 1: Source Image */}
        <div className="border border-gray-200 rounded-lg p-2 bg-gray-50 flex flex-col">
          <span className="text-[11px] font-semibold text-gray-600 mb-1.5">① 原参考图</span>
          <button
            type="button"
            onClick={() => onPreview(task.source_url, task.source_filename)}
            className="w-full h-40 bg-black/5 rounded overflow-hidden flex items-center justify-center"
          >
            <img
              src={task.source_url}
              alt={task.source_filename}
              className="max-w-full max-h-full object-contain"
            />
          </button>
        </div>

        {/* Column 2: Drawn Product Reference Images */}
        <div className="border border-gray-200 rounded-lg p-2 bg-gray-50 flex flex-col">
          <span className="text-[11px] font-semibold text-gray-600 mb-1.5">② 色系抽图</span>
          {task.drawn_images.length > 0 ? (
            <div className="space-y-1.5">
              {task.drawn_images.map((img, i) => (
                <button
                  key={`${img.name}-${i}`}
                  type="button"
                  onClick={() => onPreview(img.url, `${img.color_name} · ${img.name}`)}
                  className="w-full h-20 rounded border border-gray-200 bg-white overflow-hidden block"
                >
                  <img src={img.url} alt={img.name} className="w-full h-full object-cover" />
                </button>
              ))}
            </div>
          ) : (
            <div className="h-40 rounded border border-dashed border-gray-300 flex items-center justify-center text-[11px] text-gray-400 text-center px-2">
              生成时从色系队列抽取
            </div>
          )}
        </div>

        {/* Column 3: Triptych Panorama & 9:16 Splits */}
        <div className="border border-gray-200 rounded-lg p-2 bg-gray-50 flex flex-col gap-2 min-w-0">
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-semibold text-gray-600">
              {task.mode === 'triptych'
                ? '③ 27:16 全景母图 & 3×9:16 切片'
                : '③ 生成买家秀成片'}
            </span>
            {task.panorama_width && task.panorama_height && (
              <span className="font-mono text-gray-500">
                母图 {task.panorama_width}×{task.panorama_height}
              </span>
            )}
          </div>

          {hasOutputs ? (
            <div className="space-y-2">
              {task.mode === 'triptych' && task.panorama_url && (
                <button
                  type="button"
                  onClick={() => onPreview(task.panorama_url!, '27:16 全景母图')}
                  className="w-full h-24 rounded border border-gray-200 bg-white overflow-hidden block relative"
                >
                  <img
                    src={task.panorama_url}
                    alt="27:16 全景母图"
                    className="w-full h-full object-cover"
                  />
                  <span className="absolute bottom-1 right-1 bg-black/70 text-white text-[10px] px-1.5 py-0.5 rounded">
                    27:16 母图
                  </span>
                </button>
              )}

              <div className={`grid gap-2 ${task.splits.length > 1 ? 'grid-cols-3' : 'grid-cols-1 max-w-[180px]'}`}>
                {task.splits.map(frame => (
                  <div
                    key={frame.filename}
                    className="bg-white border border-gray-200 rounded-md p-1 flex flex-col gap-1"
                  >
                    <button
                      type="button"
                      onClick={() => onPreview(frame.url, frame.label)}
                      className="w-full h-32 bg-black/5 rounded overflow-hidden block"
                    >
                      <img
                        src={frame.url}
                        alt={frame.label}
                        className="w-full h-full object-cover"
                      />
                    </button>
                    <div className="flex items-center justify-between gap-1 text-[10px] text-gray-600 px-0.5">
                      <span className="truncate">{frame.label}</span>
                      <span className="font-mono shrink-0">
                        {frame.width}×{frame.height}
                      </span>
                    </div>
                    {task.export_allowed ? (
                      <a
                        href={frame.download_url}
                        download={frame.filename}
                        className="text-center py-0.5 text-[10px] font-medium text-indigo-700 bg-indigo-50 hover:bg-indigo-100 rounded"
                      >
                        下载单张
                      </a>
                    ) : (
                      <span className="text-center py-0.5 text-[10px] text-gray-400 bg-gray-100 rounded">
                        待审核解锁
                      </span>
                    )}
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div className="h-40 rounded border border-dashed border-gray-300 flex items-center justify-center text-xs text-gray-400">
              {task.status === 'running'
                ? '正在执行视觉反推与三联图渲染切分…'
                : circuitBroken
                  ? t('buyerShow.task.circuitBrokenEmpty', '因连续失败熔断未执行，排查后可重新生成')
                  : task.status === 'failed'
                    ? '本次生成失败，请检查原因或调整参数后重试'
                    : '点击右上角「生成买家秀」开始处理'}
            </div>
          )}
        </div>
      </div>

      {/* Human Confirmation & Export Gate Bar */}
      <div className="px-4 py-2.5 bg-gray-50 border-t border-gray-200 flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-2 flex-1 min-w-[240px]">
          <span
            className={`px-2 py-0.5 rounded font-medium ${
              reviewDecision === 'approve'
                ? 'bg-emerald-100 text-emerald-800'
                : reviewDecision === 'reject'
                  ? 'bg-amber-100 text-amber-800'
                  : 'bg-gray-200 text-gray-700'
            }`}
          >
            {reviewDecision === 'approve'
              ? '人工审核：已确认通过'
              : reviewDecision === 'reject'
                ? '人工审核：已退回'
                : '人工审核：待确认'}
          </span>

          <input
            type="text"
            value={reviewNote}
            onChange={e => setReviewNote(e.target.value)}
            placeholder="审核备注 / 退回重做意见（可选）"
            className="flex-1 min-w-[160px] px-2.5 py-1 text-xs bg-white border border-gray-300 rounded-md"
          />

          <button
            type="button"
            disabled={busy || !hasOutputs}
            onClick={() => onHumanReview(task.task_id, 'approve', reviewNote)}
            className="px-2.5 py-1 text-xs font-medium bg-emerald-600 hover:bg-emerald-700 text-white rounded-md disabled:opacity-50"
          >
            确认通过
          </button>

          <button
            type="button"
            disabled={busy || !hasOutputs}
            onClick={() => onHumanReview(task.task_id, 'reject', reviewNote)}
            className="px-2.5 py-1 text-xs font-medium bg-white border border-amber-300 text-amber-700 hover:bg-amber-50 rounded-md disabled:opacity-50"
          >
            退回重做
          </button>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {task.export_allowed ? (
            <a
              href={buyerShowApi.exportZipUrl(task.task_id)}
              download
              data-testid={`buyershow-export-${task.task_id}`}
              className="px-3 py-1.5 text-xs font-semibold bg-indigo-600 hover:bg-indigo-700 text-white rounded-md shadow-xs"
            >
              导出 ZIP 买家秀
            </a>
          ) : (
            <button
              type="button"
              disabled
              data-testid={`buyershow-export-locked-${task.task_id}`}
              title="需人工审核确认通过后才允许导出"
              className="px-3 py-1.5 text-xs font-medium bg-gray-200 text-gray-500 rounded-md cursor-not-allowed"
            >
              请先人工确认后导出
            </button>
          )}
        </div>
      </div>
    </article>
  )
}
