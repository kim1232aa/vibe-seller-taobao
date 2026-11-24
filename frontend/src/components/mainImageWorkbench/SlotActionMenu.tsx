import { useTranslation } from 'react-i18next'
import type { ResolvedSlot } from './statusConfig'

export interface SlotActionMenuProps {
  slot: ResolvedSlot
  hasImage: boolean
  isDone: boolean
  busy: boolean
  isSlotBusy: boolean
  canUpload: boolean
  canGenerate: boolean
  canWithdraw: boolean
  canApprove: boolean
  canReject: boolean
  onUploadLocal: () => void
  onGenerateFromSource: () => void
  onViewLarge: () => void
  onReplaceImage: () => void
  onWithdraw: () => void
  onApprove: () => void
  onReject: () => void
  onRedoSlot: () => void
}

export function SlotActionMenu({
  slot,
  hasImage,
  isDone,
  busy,
  isSlotBusy,
  canUpload,
  canGenerate,
  canWithdraw,
  canApprove,
  canReject,
  onUploadLocal,
  onGenerateFromSource,
  onViewLarge,
  onReplaceImage,
  onWithdraw,
  onApprove,
  onReject,
  onRedoSlot,
}: SlotActionMenuProps) {
  const { t } = useTranslation()
  const alignRight = slot.slotIndex >= 4

  return (
    <div
      role="menu"
      data-testid={`slot-menu-${slot.slotIndex}`}
      className={`absolute top-full mt-1 z-30 min-w-[144px] rounded-lg bg-white border border-gray-200 shadow-lg py-1 text-left ${
        alignRight ? 'right-0' : 'left-0'
      }`}
    >
      {!hasImage ? (
        <>
          <button
            type="button"
            role="menuitem"
            data-testid={`slot-menu-upload-${slot.slotIndex}`}
            disabled={busy || isSlotBusy || !canUpload}
            onClick={onUploadLocal}
            className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50 disabled:cursor-not-allowed text-left block whitespace-nowrap"
          >
            {t('mainImageWorkbench.slotUpload.uploadLocalImage', '上传本地图片')}
          </button>
          <button
            type="button"
            role="menuitem"
            data-testid={`slot-menu-generate-${slot.slotIndex}`}
            disabled={busy || isSlotBusy || !slot.sourceUrl || !canGenerate}
            title={
              !slot.sourceUrl
                ? t('mainImageWorkbench.slotUpload.generateNoSourceHint', {
                    index: slot.slotIndex,
                    defaultValue: `第 ${slot.slotIndex} 格暂无 1:1 原图`,
                  })
                : undefined
            }
            onClick={onGenerateFromSource}
            className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed text-left block whitespace-nowrap"
          >
            {t('mainImageWorkbench.slotUpload.generateFromSource', {
              index: slot.slotIndex,
              defaultValue: `用第 ${slot.slotIndex} 张原图生成`,
            })}
          </button>
        </>
      ) : (
        <>
          <button
            type="button"
            role="menuitem"
            data-testid={`slot-action-lightbox-${slot.slotIndex}`}
            onClick={onViewLarge}
            className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 text-left block whitespace-nowrap"
          >
            {t('mainImageWorkbench.slotUpload.viewLarge', '看大图')}
          </button>
          <button
            type="button"
            role="menuitem"
            data-testid={`slot-action-replace-${slot.slotIndex}`}
            disabled={busy || isSlotBusy || !canUpload}
            onClick={onReplaceImage}
            className="w-full px-2.5 py-1.5 text-[11px] text-gray-800 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50 text-left block whitespace-nowrap"
          >
            {t('mainImageWorkbench.slotUpload.replaceImage', '换一张')}
          </button>
          {canWithdraw && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-withdraw-${slot.slotIndex}`}
              disabled={busy || isSlotBusy}
              onClick={onWithdraw}
              className="w-full px-2.5 py-1.5 text-[11px] text-rose-700 hover:bg-rose-50 disabled:opacity-50 text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.slotUpload.withdrawSlot', '撤掉这一格')}
            </button>
          )}
          {slot.state === 'candidate' && slot.candidate && !isDone && (
            <div className="my-1 border-t border-gray-100" />
          )}
          {canApprove && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-approve-${slot.slotIndex}`}
              disabled={busy || isSlotBusy}
              onClick={onApprove}
              className="w-full px-2.5 py-1.5 text-[11px] font-medium text-emerald-700 hover:bg-emerald-50 disabled:opacity-50 text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.slotUpload.confirmThisSlot', '确认这张')}
            </button>
          )}
          {canReject && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-reject-${slot.slotIndex}`}
              disabled={busy || isSlotBusy}
              onClick={onReject}
              className="w-full px-2.5 py-1.5 text-[11px] text-rose-700 hover:bg-rose-50 disabled:opacity-50 text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.slotUpload.rejectAndRedo', '退回重做')}
            </button>
          )}
          {slot.state === 'candidate' && canGenerate && !isDone && (
            <button
              type="button"
              role="menuitem"
              data-testid={`slot-action-retry-${slot.slotIndex}`}
              disabled={busy || isSlotBusy || !slot.sourceUrl}
              onClick={onRedoSlot}
              className="w-full px-2.5 py-1.5 text-[11px] text-amber-800 hover:bg-amber-50 disabled:opacity-40 text-left block whitespace-nowrap"
            >
              {t('mainImageWorkbench.slotUpload.redoThisSlot', '重做这一格')}
            </button>
          )}
        </>
      )}
    </div>
  )
}
