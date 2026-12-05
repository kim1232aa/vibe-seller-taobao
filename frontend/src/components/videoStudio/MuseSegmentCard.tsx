import { useRef, useState } from 'react'
import { MuseReferencePicker } from './MuseReferencePicker'
import { useTranslation } from 'react-i18next'
import { videoStudioApi } from '../../videoStudioApi'
import type { MuseSegmentState, MuseSegmentStatus, MuseWorkflowState } from '../../videoStudioTypes'

function segmentStatusBadgeClass(status: MuseSegmentStatus): string {
  switch (status) {
    case 'done':
      return 'bg-emerald-100 text-emerald-800'
    case 'running':
      return 'bg-indigo-100 text-indigo-800'
    case 'error':
      return 'bg-rose-100 text-rose-800'
    default:
      return 'bg-gray-100 text-gray-700'
  }
}

export interface MuseSegmentCardProps {
  projectId: string
  index: 1 | 2 | 3
  segment: MuseSegmentState | undefined
  manualSegment: MuseSegmentState | undefined
  disabled: boolean
  uploading: boolean
  focusBtnClass: string
  onSaved: (state: MuseWorkflowState) => void
  onRegenerate: (index: 1 | 2 | 3) => void
  onUploadRef: (index: 1 | 2 | 3, file: File | undefined) => void
}

export function MuseSegmentCard({
  projectId,
  index,
  segment,
  manualSegment,
  disabled,
  uploading,
  focusBtnClass,
  onSaved,
  onRegenerate,
  onUploadRef,
}: MuseSegmentCardProps) {
  const { t } = useTranslation()
  const refInputRef = useRef<HTMLInputElement | null>(null)
  const [picking, setPicking] = useState(false)
  const segStatus: MuseSegmentStatus = segment?.status ?? 'idle'
  const timeRange = segment?.timeRange || `${(index - 1) * 10}-${index * 10}s`
  const segVideoUrl = videoStudioApi.getMuseSegmentVideoUrl(projectId, index)
  const manualVideoUrl = videoStudioApi.getMuseSegmentVideoUrl(projectId, index, true)

  return (
    <div
      data-testid={`vs-muse-segment-${index}`}
      className="p-2.5 bg-white rounded-md border border-gray-200 flex flex-col gap-2 text-[11px]"
    >
      <div className="flex items-center justify-between gap-1.5">
        <span className="font-semibold text-gray-900">
          {t('videoStudio.muse.segmentTitle', { index })} · {timeRange}
        </span>
        <span
          data-testid={`vs-muse-seg-status-${index}`}
          data-status={segStatus}
          className={`px-1.5 py-0.5 rounded font-medium ${segmentStatusBadgeClass(segStatus)}`}
        >
          {t(`videoStudio.muse.segmentStatus.${segStatus}`)}
        </span>
      </div>

      {segment && (
        <div className="text-gray-600 space-y-0.5">
          <div>
            {t('videoStudio.muse.refsSummary', {
              storyboard: segment.storyboardFiles.length,
              character: segment.characterImageIds.length,
              product: segment.productImageIds.length,
              custom: segment.customImageFiles.length,
            })}
            {segment.styleTailFile ? ` · ${t('videoStudio.muse.tailRef')}` : ''}
          </div>
          {segment.spokenText && (
            <div className="line-clamp-2 text-gray-700">
              <span className="font-medium">{t('videoStudio.muse.spokenLabel')}</span>
              {segment.spokenText}
            </div>
          )}
          {segment.prompt && (
            <div className="line-clamp-2 text-gray-500">
              <span className="font-medium">{t('videoStudio.muse.promptLabel')}</span>
              {segment.prompt}
            </div>
          )}
        </div>
      )}

      {(segment?.error || segment?.errorCode) && (
        <div
          data-testid={`vs-muse-seg-error-${index}`}
          className="p-1.5 rounded bg-rose-50 border border-rose-200 text-rose-800"
        >
          {segment.errorCode ? `[${segment.errorCode}] ` : ''}
          {segment.error}
        </div>
      )}

      {segStatus === 'done' && segment?.videoFile && (
        <div className="space-y-1">
          <video
            key={`${segment.videoFile}-${segment.updatedAt ?? ''}`}
            controls
            src={segVideoUrl}
            data-testid={`vs-muse-seg-video-${index}`}
            className="w-full max-h-36 rounded border border-gray-200 bg-black"
          />
          <div className="flex flex-wrap items-center justify-between gap-1 text-gray-600">
            <span>
              {segment.actualDurationSec !== null
                ? t('videoStudio.muse.durationMeta', { sec: segment.actualDurationSec })
                : ''}
              {segment.hasAudio !== null
                ? ` · ${
                    segment.hasAudio
                      ? t('videoStudio.muse.audioYes')
                      : t('videoStudio.muse.audioNo')
                  }`
                : ''}
              {segment.whisperStatus
                ? ` · ${t('videoStudio.muse.whisperLabel', { status: segment.whisperStatus })}`
                : ''}
            </span>
            <a href={segVideoUrl} download className="text-indigo-600 hover:underline">
              {t('videoStudio.muse.downloadSegment')}
            </a>
          </div>
        </div>
      )}

      {manualSegment &&
        (manualSegment.status !== 'idle' ||
          manualSegment.videoFile ||
          manualSegment.error) && (
          <div
            data-testid={`vs-muse-manual-seg-${index}`}
            className="p-1.5 rounded bg-indigo-50/70 border border-indigo-200 space-y-1"
          >
            <div className="flex items-center justify-between gap-1">
              <span className="font-medium text-indigo-900">
                {t('videoStudio.muse.manualClipTitle')}
              </span>
              <span
                className={`px-1.5 py-0.5 rounded ${segmentStatusBadgeClass(manualSegment.status)}`}
              >
                {t(`videoStudio.muse.segmentStatus.${manualSegment.status}`)}
              </span>
            </div>
            {manualSegment.error && (
              <div className="text-rose-700">
                {manualSegment.errorCode ? `[${manualSegment.errorCode}] ` : ''}
                {manualSegment.error}
              </div>
            )}
            {manualSegment.status === 'done' && manualSegment.videoFile && (
              <div className="space-y-1">
                <video
                  key={`${manualSegment.videoFile}-${manualSegment.updatedAt ?? ''}`}
                  controls
                  src={manualVideoUrl}
                  data-testid={`vs-muse-manual-video-${index}`}
                  className="w-full max-h-28 rounded border border-indigo-200 bg-black"
                />
                <a
                  href={manualVideoUrl}
                  download
                  className="inline-block text-indigo-700 hover:underline"
                >
                  {t('videoStudio.muse.downloadManualSegment')}
                </a>
              </div>
            )}
          </div>
        )}

      {picking && <MuseReferencePicker projectId={projectId} index={index} segment={segment} onSaved={onSaved} onClose={() => setPicking(false)} />}
      <div className="mt-auto pt-1 flex flex-wrap items-center gap-1.5 border-t border-gray-100">
        <button type="button" aria-expanded={picking} disabled={disabled} onClick={() => setPicking(!picking)} className={`px-2 py-1 rounded border border-gray-300 ${focusBtnClass}`}>{t('videoStudio.muse.chooseRefs')}</button>
        <button
          type="button"
          data-testid={`vs-muse-regen-seg-${index}`}
          disabled={disabled}
          onClick={() => onRegenerate(index)}
          className={`px-2 py-1 border border-violet-300 rounded bg-violet-50 text-violet-800 hover:bg-violet-100 disabled:opacity-50 ${focusBtnClass}`}
        >
          {t('videoStudio.muse.regenSegmentBtn', { index })}
        </button>
        <input
          ref={refInputRef}
          type="file"
          accept="image/png,image/jpeg,image/webp"
          data-testid={`vs-muse-upload-ref-input-${index}`}
          onChange={e => {
            const f = e.target.files?.[0]
            e.target.value = ''
            onUploadRef(index, f)
          }}
          className="hidden"
        />
        <button
          type="button"
          data-testid={`vs-muse-upload-ref-${index}`}
          disabled={disabled || uploading}
          onClick={() => refInputRef.current?.click()}
          className={`px-2 py-1 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50 ${focusBtnClass}`}
        >
          {uploading ? t('videoStudio.muse.uploadingRef') : t('videoStudio.muse.uploadRefBtn')}
        </button>
      </div>
    </div>
  )
}
