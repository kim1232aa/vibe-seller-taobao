import { useTranslation } from 'react-i18next'
import { getReferenceUsageShortLabel } from './referenceControl'
import type { FreeStudioTurn, GeneratedImageItem } from './types'

export interface TurnCardProps {
  sessionId: string
  turn: FreeStudioTurn
  turnIndex: number
  modelLabel: string
  onReuseConfig: (turn: FreeStudioTurn) => void
  onRegenerateTurn: (turnId: string) => void
  onDeleteTurn: (turnId: string) => void
  onCancelTurn: (turnId: string) => void
  onRetryImage: (turnId: string, imageId: string) => void
  onUseImageAsReference: (turnId: string, imageId: string) => void
  onPreviewImages: (
    images: Array<{ url: string; title: string }>,
    startIndex: number,
  ) => void
}

function statusBadge(status: FreeStudioTurn['status']) {
  const styles: Record<FreeStudioTurn['status'], string> = {
    queued: 'bg-gray-100 text-gray-700',
    generating: 'bg-sky-100 text-sky-700',
    success: 'bg-emerald-100 text-emerald-800',
    error: 'bg-rose-100 text-rose-800',
    canceled: 'bg-amber-100 text-amber-800',
  }
  const labels: Record<FreeStudioTurn['status'], string> = {
    queued: '排队中',
    generating: '生成中…',
    success: '已完成',
    error: '部分/全部失败',
    canceled: '已取消',
  }
  return (
    <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${styles[status]}`}>
      {labels[status]}
    </span>
  )
}

function formatBytes(bytes: number): string {
  if (!bytes) return ''
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

export function TurnCard({
  sessionId,
  turn,
  turnIndex,
  modelLabel,
  onReuseConfig,
  onRegenerateTurn,
  onDeleteTurn,
  onCancelTurn,
  onRetryImage,
  onUseImageAsReference,
  onPreviewImages,
}: TurnCardProps) {
  const { t } = useTranslation()
  const isBusy = turn.status === 'queued' || turn.status === 'generating'
  const successList = turn.images
    .filter((im): im is GeneratedImageItem & { image_url: string } =>
      im.status === 'success' && Boolean(im.image_url),
    )
    .map(im => ({
      id: im.id,
      url: im.image_url,
      title: `第 ${turnIndex + 1} 轮 · 图 ${im.index + 1}`,
    }))

  const aspectDisplay = turn.resolved_aspect_ratio || turn.aspect_ratio || '自动'

  return (
    <article
      data-testid={`turn-card-${turn.id}`}
      className="rounded-xl border border-gray-200 bg-white shadow-xs overflow-hidden"
    >
      {/* Header & Prompt */}
      <div className="border-b border-gray-100 bg-gray-50/70 px-4 py-3 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <span className="font-semibold text-gray-800">
              {t('freeStudio.roundLabel', '第 {{num}} 轮', { num: turnIndex + 1 })}
            </span>
            <span
              className={`rounded px-1.5 py-0.5 font-medium ${
                turn.mode === 'edit'
                  ? 'bg-violet-100 text-violet-800'
                  : 'bg-indigo-100 text-indigo-800'
              }`}
            >
              {turn.mode === 'edit'
                ? t('freeStudio.modeEdit', '图生图')
                : t('freeStudio.modeGenerate', '文生图')}
            </span>
            {statusBadge(turn.status)}
            <span className="rounded bg-white px-1.5 py-0.5 border border-gray-200 text-gray-700">
              {modelLabel}
            </span>
            <span className="rounded bg-white px-1.5 py-0.5 border border-gray-200 text-gray-700 font-mono">
              {turn.output_size === 'rec' ? '官方推荐' : turn.output_size.toUpperCase()} · {aspectDisplay} · {turn.count} 张
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {!turn.prompt_deleted && (
              <button
                type="button"
                onClick={() => onReuseConfig(turn)}
                className="rounded-md border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
              >
                {t('freeStudio.reuseConfig', '复用这条提示词配置')}
              </button>
            )}
            {!turn.prompt_deleted && (
              <button
                type="button"
                onClick={() => onRegenerateTurn(turn.id)}
                className="rounded-md border border-gray-300 bg-white px-2.5 py-1 text-[11px] font-medium text-gray-700 hover:bg-gray-100"
              >
                {t('freeStudio.regenerateTurn', '整轮重新生成')}
              </button>
            )}
            {successList.length > 0 && (
              <a
                href={`/api/free-studio/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turn.id)}/download.zip`}
                download
                className="rounded-md border border-gray-300 bg-white px-2.5 py-1 text-[11px] font-medium text-gray-700 hover:bg-gray-100"
              >
                {t('freeStudio.downloadZip', '打包 ZIP')}
              </a>
            )}
            {isBusy && (
              <button
                type="button"
                onClick={() => onCancelTurn(turn.id)}
                className="rounded-md border border-amber-300 bg-amber-50 px-2.5 py-1 text-[11px] font-medium text-amber-800 hover:bg-amber-100"
              >
                {t('freeStudio.cancelTurn', '停止')}
              </button>
            )}
            <button
              type="button"
              onClick={() => onDeleteTurn(turn.id)}
              className="rounded-md px-2 py-1 text-[11px] text-rose-600 hover:bg-rose-50"
            >
              {t('freeStudio.deleteTurn', '删除本轮')}
            </button>
          </div>
        </div>

        {!turn.prompt_deleted && (
          <p className="whitespace-pre-wrap text-sm leading-relaxed text-gray-900">
            {turn.prompt}
          </p>
        )}

        {turn.references.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <span className="text-[11px] text-gray-500">
              {t('freeStudio.turnRefs', '参考图：')}
            </span>
            {turn.references.map((ref, idx) => (
              <button
                key={`${ref.ref_id}-${idx}`}
                type="button"
                onClick={() =>
                  onPreviewImages(
                    [{ url: ref.url, title: `${getReferenceUsageShortLabel(ref.usage)} · ${ref.name}` }],
                    0,
                  )
                }
                className="inline-flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-1.5 py-1 text-[11px] text-gray-700 hover:border-indigo-300"
              >
                <img
                  src={ref.url}
                  alt={ref.name}
                  className="size-6 rounded object-cover"
                />
                <span className="rounded bg-indigo-50 px-1 text-[10px] font-medium text-indigo-700">
                  {getReferenceUsageShortLabel(ref.usage)}
                </span>
                <span className="max-w-[96px] truncate">{ref.name}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Results grid */}
      {!turn.results_deleted && (
        <div className="p-4">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
            {turn.images.map(img => {
              if (img.status === 'success' && img.image_url) {
                const lightIdx = Math.max(
                  0,
                  successList.findIndex(item => item.id === img.id),
                )
                return (
                  <div
                    key={img.id}
                    data-testid={`turn-image-${img.id}`}
                    className="flex flex-col overflow-hidden rounded-lg border border-gray-200 bg-white"
                  >
                    <button
                      type="button"
                      onClick={() => onPreviewImages(successList, lightIdx)}
                      className="group relative aspect-square w-full overflow-hidden bg-gray-100"
                    >
                      <img
                        src={img.image_url}
                        alt={`结果 ${img.index + 1}`}
                        className="h-full w-full object-cover transition group-hover:scale-[1.02]"
                      />
                    </button>
                    <div className="flex flex-col gap-1.5 p-2">
                      <div className="flex items-center justify-between text-[11px] text-gray-500">
                        <span>#{img.index + 1}</span>
                        <span className="font-mono">
                          {img.width}×{img.height}
                          {img.size_bytes ? ` · ${formatBytes(img.size_bytes)}` : ''}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        <button
                          type="button"
                          onClick={() => onRetryImage(turn.id, img.id)}
                          className="flex-1 rounded border border-gray-300 bg-white px-2 py-1 text-[11px] font-medium text-gray-700 hover:bg-gray-50"
                        >
                          {t('freeStudio.regenerateSingle', '单张重新生成')}
                        </button>
                        <button
                          type="button"
                          onClick={() => onUseImageAsReference(turn.id, img.id)}
                          className="rounded border border-indigo-200 bg-indigo-50 px-2 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100"
                          title={t('freeStudio.useAsRef', '以此图作参考')}
                        >
                          {t('freeStudio.asRef', '作参考')}
                        </button>
                        {img.download_url && (
                          <a
                            href={img.download_url}
                            download
                            className="rounded border border-gray-300 bg-white px-2 py-1 text-[11px] text-gray-600 hover:bg-gray-50"
                          >
                            {t('freeStudio.download', '下载')}
                          </a>
                        )}
                      </div>
                    </div>
                  </div>
                )
              }

              if (img.status === 'error' || img.status === 'canceled') {
                return (
                  <div
                    key={img.id}
                    data-testid={`turn-image-${img.id}`}
                    className="flex aspect-square flex-col items-center justify-center gap-2 rounded-lg border border-rose-200 bg-rose-50/60 p-3 text-center"
                  >
                    <span className="text-xs font-medium text-rose-800">
                      #{img.index + 1} {img.status === 'canceled' ? '已取消' : '生成失败'}
                    </span>
                    <p className="line-clamp-3 text-[11px] text-rose-700">
                      {img.error || '未知错误'}
                    </p>
                    <button
                      type="button"
                      onClick={() => onRetryImage(turn.id, img.id)}
                      className="rounded-md bg-gray-900 px-3 py-1 text-[11px] font-medium text-white hover:bg-gray-800"
                    >
                      {t('freeStudio.retrySingle', '单张重试')}
                    </button>
                  </div>
                )
              }

              return (
                <div
                  key={img.id}
                  data-testid={`turn-image-${img.id}`}
                  className="flex aspect-square flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-sky-200 bg-sky-50/40 p-3 text-center"
                >
                  <span className="inline-block size-5 animate-spin rounded-full border-2 border-sky-600 border-t-transparent" />
                  <span className="text-xs font-medium text-sky-800">
                    #{img.index + 1}{' '}
                    {turn.status === 'queued'
                      ? t('freeStudio.queued', '排队中…')
                      : t('freeStudio.generatingImg', '正在生成…')}
                  </span>
                </div>
              )
            })}
          </div>
        </div>
      )}
    </article>
  )
}
