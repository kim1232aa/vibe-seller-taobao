import { ModalShell } from '../ui/ModalShell'
import type { FreeStudioCapabilities } from './types'

export interface CanvasCapabilitiesModalProps {
  capabilities: FreeStudioCapabilities
  onClose: () => void
}

export function CanvasCapabilitiesModal({
  capabilities,
  onClose,
}: CanvasCapabilitiesModalProps) {
  return (
    <ModalShell>
      <div data-testid="canvas-capabilities-modal" className="w-full max-w-2xl p-5 space-y-3">
        <div className="flex items-center justify-between border-b border-gray-200 pb-2.5">
          <div>
            <h2 className="text-sm font-bold text-gray-900">自由生图画布 · 能力边界说明</h2>
            <p className="text-[11px] text-gray-500">
              严格区分当前可落地能力与未接入外部模型能力，不伪造未具备功能。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded border border-gray-300 px-2.5 py-1 text-xs text-gray-600 hover:bg-gray-50"
          >
            关闭
          </button>
        </div>

        <div className="max-h-[60vh] overflow-y-auto space-y-2 text-xs">
          {capabilities.operations.map(op => (
            <div
              key={op.id}
              className={`rounded-lg border p-2.5 ${
                op.available
                  ? op.kind === 'local_pillow'
                    ? 'border-sky-200 bg-sky-50/40'
                    : 'border-emerald-200 bg-emerald-50/40'
                  : 'border-gray-200 bg-gray-50'
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-gray-900">{op.label}</span>
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                    op.available
                      ? 'bg-emerald-100 text-emerald-800'
                      : op.status === 'needs_config'
                        ? 'bg-amber-100 text-amber-800'
                        : 'bg-gray-200 text-gray-700'
                  }`}
                >
                  {op.available
                    ? op.kind === 'local_pillow'
                      ? '本地离线可用'
                      : '已授权网关可用'
                    : op.status === 'needs_config'
                      ? '需配置网关'
                      : '当前未具备'}
                </span>
              </div>
              {op.note && <p className="mt-1 text-[11px] text-gray-600">{op.note}</p>}
            </div>
          ))}
        </div>
      </div>
    </ModalShell>
  )
}
