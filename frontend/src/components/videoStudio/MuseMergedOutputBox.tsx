import { useTranslation } from 'react-i18next'
import { videoStudioApi } from '../../videoStudioApi'
import type { MuseMergeState, MuseQualityReport } from '../../videoStudioTypes'

export interface MuseMergedOutputBoxProps {
  projectId: string
  merge: MuseMergeState
  updatedAt: string | null
  qualityReport: MuseQualityReport | null
  subtitlesText: string | null
  subtitlesLoading: boolean
  subtitlesError: string | null
  focusBtnClass: string
  busy: boolean
  draftUrl?: string | null
  onDraft?: () => Promise<void>
  onOpenFolder: () => Promise<void>
  onRefreshSubtitles: () => void
  onCopySubtitles: () => void
}

export function MuseMergedOutputBox({
  projectId,
  merge,
  updatedAt,
  qualityReport,
  subtitlesText,
  subtitlesLoading,
  subtitlesError,
  focusBtnClass,
  onRefreshSubtitles,
  busy, draftUrl, onDraft, onOpenFolder,
  onCopySubtitles,
}: MuseMergedOutputBoxProps) {
  const { t } = useTranslation()
  const mergedUrl = videoStudioApi.getMuseMergedVideoUrl(projectId)

  return (
    <div
      data-testid="vs-muse-merged-result"
      className="p-3 bg-white rounded-md border border-emerald-200 space-y-2.5 text-[11px]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-semibold text-emerald-900">
          ✓ {t('videoStudio.muse.mergedTitle')}
        </span>
        <a
          href={mergedUrl}
          download
          data-testid="vs-muse-merged-download"
          className="px-2.5 py-1 bg-emerald-50 text-emerald-800 border border-emerald-200 rounded hover:bg-emerald-100 font-medium"
        >
          {t('videoStudio.muse.downloadMerged')}
        </a>
      </div>

      <div className="flex flex-wrap gap-3">
        {onDraft && <button type="button" disabled={busy} onClick={() => void onDraft()} className={focusBtnClass}>{t('videoStudio.muse.draftAction')}</button>}
        {draftUrl && <><a href={draftUrl} download>{t('videoStudio.muse.draftDownload')}</a><button type="button" onClick={() => void onOpenFolder()}>{t('videoStudio.muse.draftFolder')}</button></>}
      </div>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 items-start">
        <video
          key={`${merge.videoFile ?? ''}-${updatedAt ?? ''}`}
          controls
          src={mergedUrl}
          data-testid="vs-muse-merged-video"
          className="w-full max-h-64 rounded border border-gray-200 bg-black"
        />
        <div className="space-y-2">
          <div className="flex flex-wrap gap-2 text-gray-700">
            {merge.totalDuration !== null && (
              <span className="px-2 py-0.5 rounded bg-gray-100">
                {t('videoStudio.muse.mergedDuration', { duration: merge.totalDuration })}
              </span>
            )}
            {merge.width !== null && merge.height !== null && (
              <span className="px-2 py-0.5 rounded bg-gray-100">
                {t('videoStudio.muse.mergedDimensions', {
                  width: merge.width,
                  height: merge.height,
                })}
              </span>
            )}
            {qualityReport && (
              <span className="px-2 py-0.5 rounded bg-gray-100">
                {t('videoStudio.muse.qualitySpecs', {
                  fps: qualityReport.fps ?? '—',
                  vcodec: qualityReport.vcodec || '—',
                  acodec: qualityReport.acodec || '—',
                })}
              </span>
            )}
          </div>

          {qualityReport && qualityReport.warnings.length > 0 && (
            <div
              data-testid="vs-muse-quality-warnings"
              className="p-2 rounded bg-amber-50 border border-amber-200 text-amber-900 space-y-0.5"
            >
              <div className="font-medium">{t('videoStudio.muse.qualityWarningsTitle')}</div>
              <ul className="list-disc list-inside">
                {qualityReport.warnings.map(warn => (
                  <li key={warn}>{warn}</li>
                ))}
              </ul>
            </div>
          )}

          <div
            data-testid="vs-muse-subtitles-box"
            className="p-2 rounded bg-gray-50 border border-gray-200 space-y-1.5"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-gray-800">
                {t('videoStudio.muse.subtitlesTitle')}
              </span>
              <div className="flex items-center gap-1.5">
                {subtitlesText && subtitlesText.trim() && (
                  <button
                    type="button"
                    data-testid="vs-muse-copy-subtitles-btn"
                    onClick={onCopySubtitles}
                    className={`px-2 py-0.5 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-100 ${focusBtnClass}`}
                  >
                    {t('videoStudio.muse.copySubtitlesBtn')}
                  </button>
                )}
                <button
                  type="button"
                  data-testid="vs-muse-refresh-subtitles-btn"
                  disabled={subtitlesLoading}
                  onClick={onRefreshSubtitles}
                  className={`px-2 py-0.5 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-100 disabled:opacity-50 ${focusBtnClass}`}
                >
                  {t('videoStudio.muse.refreshSubtitlesBtn')}
                </button>
              </div>
            </div>

            {subtitlesLoading && (
              <div className="text-gray-500">{t('videoStudio.muse.loadingSubtitles')}</div>
            )}
            {subtitlesError && <div className="text-rose-700">{subtitlesError}</div>}
            {!subtitlesLoading &&
              !subtitlesError &&
              subtitlesText !== null &&
              (subtitlesText.trim() ? (
                <pre
                  data-testid="vs-muse-subtitles-content"
                  className="max-h-40 overflow-y-auto whitespace-pre-wrap font-mono text-[11px] text-gray-800 bg-white p-2 rounded border border-gray-200"
                >
                  {subtitlesText}
                </pre>
              ) : (
                <div className="text-gray-500">{t('videoStudio.muse.subtitlesEmpty')}</div>
              ))}
          </div>
        </div>
      </div>
    </div>
  )
}
