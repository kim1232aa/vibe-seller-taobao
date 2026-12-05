import { useTranslation } from 'react-i18next'
import { ModalShell } from '../ui/ModalShell'
import { getReferenceUsageShortLabel } from './referenceControl'
import type { CanvasNodePreview } from './types'

export interface ConfirmGenerateModalProps {
  preview: CanvasNodePreview
  nodeTitle: string
  modelLabel: string
  fake: boolean
  submitting: boolean
  onCancel: () => void
  onConfirm: () => void
}

export function ConfirmGenerateModal({
  preview,
  nodeTitle,
  modelLabel,
  fake,
  submitting,
  onCancel,
  onConfirm,
}: ConfirmGenerateModalProps) {
  const { t } = useTranslation()

  return (
    <ModalShell>
      <div
        data-testid="canvas-confirm-generate-modal"
        className="w-full max-w-xl p-5 space-y-4"
      >
        <div className="flex items-start justify-between gap-2">
          <div>
            <h2 className="text-sm font-bold text-gray-900">
              {t('freeStudio.canvasConfirmTitle', '确认画布节点出图参数')}
            </h2>
            <p className="mt-0.5 text-xs text-gray-500">
              {t('freeStudio.canvasConfirmSub', '节点「{{title}}」将经已授权网关执行生成', {
                title: nodeTitle,
              })}
            </p>
          </div>
          {fake && (
            <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800">
              VISION_FAKE 离线模式
            </span>
          )}
        </div>

        <div className="grid grid-cols-2 gap-2 rounded-lg border border-gray-200 bg-gray-50 p-3 text-xs sm:grid-cols-4">
          <div>
            <div className="text-[11px] text-gray-500">模式</div>
            <div className="font-semibold text-gray-900">
              {preview.mode === 'edit' ? '图生图 / 关联参考' : '纯文生图'}
            </div>
          </div>
          <div>
            <div className="text-[11px] text-gray-500">模型 / 网关</div>
            <div className="truncate font-semibold text-gray-900" title={modelLabel}>
              {modelLabel || preview.model || '未选择'}
            </div>
          </div>
          <div>
            <div className="text-[11px] text-gray-500">清晰度 · 比例</div>
            <div className="font-mono font-semibold text-gray-900">
              {preview.output_size.toUpperCase()} · {preview.aspect_ratio || '自动'}
            </div>
          </div>
          <div>
            <div className="text-[11px] text-gray-500">出图张数</div>
            <div className="font-semibold text-gray-900">{preview.count} 张</div>
          </div>
        </div>

        {preview.references.length > 0 && (
          <div className="space-y-1.5">
            <div className="text-xs font-semibold text-gray-700">
              关联参考输入（{preview.references.length} 项）
            </div>
            <div className="flex flex-wrap gap-2">
              {preview.references.map(ref => (
                <div
                  key={ref.ref_id}
                  className="flex items-center gap-1.5 rounded-lg border border-gray-200 bg-white p-1.5 text-[11px]"
                >
                  <img
                    src={ref.url}
                    alt={ref.name}
                    className="size-8 rounded object-cover bg-gray-100"
                  />
                  <div>
                    <span className="rounded bg-indigo-50 px-1 py-0.5 text-[10px] font-medium text-indigo-700">
                      {getReferenceUsageShortLabel(ref.usage)}
                    </span>
                    <div className="max-w-[90px] truncate text-gray-700">{ref.name}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        <div className="space-y-1">
          <div className="text-xs font-semibold text-gray-700">最终下发提示词预览</div>
          <pre className="max-h-44 overflow-y-auto whitespace-pre-wrap rounded-lg border border-gray-200 bg-gray-900 p-3 text-[11px] leading-relaxed text-gray-100">
            {preview.effective_prompt}
          </pre>
        </div>

        {!preview.gateway_ready && (
          <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800">
            {preview.gateway_reason || '未配置可用生图网关，无法下发出图'}
          </div>
        )}

        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            disabled={submitting}
            onClick={onCancel}
            className="rounded-lg border border-gray-300 bg-white px-3.5 py-1.5 text-xs text-gray-700 hover:bg-gray-50"
          >
            {t('freeStudio.cancel', '取消')}
          </button>
          <button
            type="button"
            disabled={submitting || !preview.gateway_ready}
            onClick={onConfirm}
            className="rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:cursor-not-allowed disabled:bg-gray-300"
          >
            {submitting
              ? t('freeStudio.submitting', '提交中…')
              : fake
                ? '确认生成（离线模拟）'
                : '确认参数并生图'}
          </button>
        </div>
      </div>
    </ModalShell>
  )
}
