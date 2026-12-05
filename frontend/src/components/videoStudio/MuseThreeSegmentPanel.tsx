import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatVideoStudioError, videoStudioApi } from '../../videoStudioApi'
import type {
  AspectRatio,
  MuseGroupStatus,
  MuseQualityReport,
  MuseRatio,
  MuseSegmentState,
  MuseWorkflowState,
  MuseWorkflowStatus,
} from '../../videoStudioTypes'
import { MuseMergedOutputBox } from './MuseMergedOutputBox'
import { MuseSegmentCard } from './MuseSegmentCard'

const SEGMENT_INDICES = [1, 2, 3] as const
const DEFAULT_POLL_INTERVAL_MS = 3000

export interface MuseThreeSegmentPanelProps {
  projectId: string
  projectUpdatedAt?: string
  projectAspectRatio?: AspectRatio
  projectResolution?: string
  busy: boolean
  pollIntervalMs?: number
  onMerged?: () => Promise<void>
  onDraft?: () => Promise<void>
  draftUrl?: string | null
  onNotice?: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

function defaultMuseRatio(aspect?: AspectRatio): MuseRatio {
  return aspect === '1:1' ? '1:1' : '9:16'
}

function getSegment(
  segments: Record<string, MuseSegmentState> | undefined,
  index: 1 | 2 | 3,
): MuseSegmentState | undefined {
  if (!segments) return undefined
  return (
    segments[String(index)] ??
    (segments as unknown as Record<number, MuseSegmentState>)[index]
  )
}

function workflowStatusBadgeClass(status: MuseWorkflowStatus): string {
  switch (status) {
    case 'done':
      return 'bg-emerald-100 text-emerald-800'
    case 'generating':
      return 'bg-indigo-100 text-indigo-800'
    case 'error':
      return 'bg-rose-100 text-rose-800'
    case 'stage6_required':
      return 'bg-amber-100 text-amber-800'
    default:
      return 'bg-gray-100 text-gray-700'
  }
}

function groupStatusBadgeClass(status: MuseGroupStatus): string {
  switch (status) {
    case 'completed':
      return 'bg-emerald-100 text-emerald-800'
    case 'submitting':
    case 'queued':
    case 'processing':
    case 'active':
      return 'bg-indigo-100 text-indigo-800'
    case 'paused':
      return 'bg-amber-100 text-amber-900'
    case 'error':
      return 'bg-rose-100 text-rose-800'
    default:
      return 'bg-gray-100 text-gray-700'
  }
}

export function MuseThreeSegmentPanel({
  projectId,
  projectUpdatedAt,
  projectAspectRatio,
  projectResolution = '1080p',
  busy,
  pollIntervalMs = DEFAULT_POLL_INTERVAL_MS,
  onMerged, onDraft, draftUrl,
  onNotice,
}: MuseThreeSegmentPanelProps) {
  const { t } = useTranslation()
  const [museState, setMuseState] = useState<MuseWorkflowState | null>(null)
  const [ratio, setRatio] = useState<MuseRatio>(() => defaultMuseRatio(projectAspectRatio))
  const [fresh, setFresh] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [savingConfig, setSavingConfig] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [synthesizing, setSynthesizing] = useState(false)
  const [uploadingSeg, setUploadingSeg] = useState<1 | 2 | 3 | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [synthError, setSynthError] = useState<string | null>(null)
  const [subtitlesText, setSubtitlesText] = useState<string | null>(null)
  const [subtitlesLoading, setSubtitlesLoading] = useState(false)
  const [subtitlesError, setSubtitlesError] = useState<string | null>(null)
  const [qualityReport, setQualityReport] = useState<MuseQualityReport | null>(null)

  const epochRef = useRef(0)
  const timerRef = useRef<number | null>(null)
  const ratioDirtyRef = useRef(false)
  const wasGeneratingRef = useRef(false)
  const loadedMergeKeyRef = useRef<string | null>(null)
  const prevProjectIdRef = useRef<string | null>(null)
  const onNoticeRef = useRef(onNotice)
  onNoticeRef.current = onNotice
  const tRef = useRef(t)
  tRef.current = t

  const clearPollTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [])

  const loadMergedExtras = useCallback(
    async (epoch: number) => {
      setSubtitlesLoading(true)
      setSubtitlesError(null)
      try {
        const res = await videoStudioApi.getMuseSubtitles(projectId)
        if (epoch !== epochRef.current) return
        setSubtitlesText(res.content ?? '')
      } catch (err) {
        if (epoch !== epochRef.current) return
        setSubtitlesError(formatVideoStudioError(err))
      } finally {
        if (epoch === epochRef.current) {
          setSubtitlesLoading(false)
        }
      }

      try {
        const report = await videoStudioApi.getMuseQualityReport(projectId)
        if (epoch !== epochRef.current) return
        setQualityReport(report)
      } catch {
        // Quality report is optional supplemental metadata.
      }
    },
    [projectId],
  )

  const applyWorkflowState = useCallback(
    (next: MuseWorkflowState, epoch: number, announceCompletion: boolean) => {
      if (epoch !== epochRef.current) return
      setMuseState(next)
      if (!ratioDirtyRef.current) {
        setRatio(next.ratio)
      }

      if (next.merge.status === 'done') {
        const mergeKey = `${next.projectId}:${next.merge.videoFile ?? ''}:${next.updatedAt ?? ''}`
        if (loadedMergeKeyRef.current !== mergeKey) {
          loadedMergeKeyRef.current = mergeKey
          void loadMergedExtras(epoch)
        }
      }

      if (announceCompletion && wasGeneratingRef.current && next.status !== 'generating') {
        wasGeneratingRef.current = false
        if (next.status === 'done') {
          onNoticeRef.current?.({
            type: 'success',
            text: tRef.current('videoStudio.muse.generateDoneNotice'),
          })
        } else if (next.status === 'error') {
          const errText = next.errorCode
            ? `[${next.errorCode}] ${next.error || ''}`
            : next.error || tRef.current('videoStudio.muse.workflowStatus.error')
          onNoticeRef.current?.({ type: 'error', text: errText })
        }
      }
    },
    [loadMergedExtras],
  )

  const schedulePoll = useCallback(
    (epoch: number) => {
      clearPollTimer()
      timerRef.current = window.setTimeout(() => {
        void (async () => {
          if (epoch !== epochRef.current) return
          try {
            const next = await videoStudioApi.getMuseState(projectId)
            if (epoch !== epochRef.current) return
            applyWorkflowState(next, epoch, true)
            if (next.status === 'generating') {
              wasGeneratingRef.current = true
              schedulePoll(epoch)
            }
          } catch (err) {
            if (epoch !== epochRef.current) return
            const msg = formatVideoStudioError(err)
            setActionError(msg)
            wasGeneratingRef.current = false
            onNoticeRef.current?.({ type: 'error', text: msg })
          }
        })()
      }, pollIntervalMs)
    },
    [applyWorkflowState, clearPollTimer, pollIntervalMs, projectId],
  )

  const fetchState = useCallback(
    async (explicit: boolean) => {
      const epoch = epochRef.current
      if (explicit) {
        setRefreshing(true)
        setActionError(null)
      }
      try {
        const next = await videoStudioApi.getMuseState(projectId)
        if (epoch !== epochRef.current) return
        applyWorkflowState(next, epoch, explicit)
        if (next.status === 'generating') {
          wasGeneratingRef.current = true
          schedulePoll(epoch)
        }
      } catch (err) {
        if (epoch !== epochRef.current) return
        if (explicit) {
          const msg = formatVideoStudioError(err)
          setActionError(msg)
          onNoticeRef.current?.({ type: 'error', text: msg })
        }
      } finally {
        if (explicit && epoch === epochRef.current) {
          setRefreshing(false)
        }
      }
    },
    [applyWorkflowState, projectId, schedulePoll],
  )

  useEffect(() => {
    epochRef.current += 1
    const epoch = epochRef.current
    clearPollTimer()

    if (prevProjectIdRef.current !== projectId) {
      prevProjectIdRef.current = projectId
      ratioDirtyRef.current = false
      wasGeneratingRef.current = false
      loadedMergeKeyRef.current = null
      setMuseState(null)
      setRatio(defaultMuseRatio(projectAspectRatio))
      setActionError(null)
      setSynthError(null)
      setSubtitlesText(null)
      setSubtitlesError(null)
      setQualityReport(null)
    }

    void fetchState(false)

    return () => {
      if (epochRef.current === epoch) {
        epochRef.current += 1
      }
      clearPollTimer()
    }
  }, [clearPollTimer, fetchState, projectAspectRatio, projectId, projectUpdatedAt])

  const isGenerating = museState?.status === 'generating'
  const disabled = busy || submitting || isGenerating || synthesizing || savingConfig

  const handleSaveConfig = async () => {
    const epoch = epochRef.current
    setSavingConfig(true)
    setActionError(null)
    try {
      const next = await videoStudioApi.updateMuseConfig(projectId, { ratio })
      if (epoch !== epochRef.current) return
      ratioDirtyRef.current = false
      applyWorkflowState(next, epoch, false)
      onNoticeRef.current?.({
        type: 'success',
        text: t('videoStudio.muse.configSaved', { ratio: next.ratio }),
      })
    } catch (err) {
      if (epoch !== epochRef.current) return
      const msg = formatVideoStudioError(err)
      setActionError(msg)
      onNoticeRef.current?.({ type: 'error', text: msg })
    } finally {
      if (epoch === epochRef.current) {
        setSavingConfig(false)
      }
    }
  }

  const handleGenerateAll = async () => {
    const epoch = epochRef.current
    clearPollTimer()
    setSubmitting(true)
    setActionError(null)
    setSynthError(null)
    try {
      const next = await videoStudioApi.generateMuseAll(projectId, { fresh })
      if (epoch !== epochRef.current) return
      applyWorkflowState(next, epoch, false)
      if (next.status === 'generating') {
        wasGeneratingRef.current = true
        onNoticeRef.current?.({
          type: 'info',
          text: t('videoStudio.muse.generateSubmitted'),
        })
        schedulePoll(epoch)
      } else if (next.status === 'done') {
        onNoticeRef.current?.({
          type: 'success',
          text: t('videoStudio.muse.generateDoneNotice'),
        })
      }
    } catch (err) {
      if (epoch !== epochRef.current) return
      const msg = formatVideoStudioError(err)
      setActionError(msg)
      onNoticeRef.current?.({ type: 'error', text: msg })
    } finally {
      if (epoch === epochRef.current) {
        setSubmitting(false)
      }
    }
  }

  const handleGenerateSegment = async (index: 1 | 2 | 3) => {
    const epoch = epochRef.current
    clearPollTimer()
    setSubmitting(true)
    setActionError(null)
    setSynthError(null)
    try {
      const next = await videoStudioApi.generateMuseSegment(projectId, index)
      if (epoch !== epochRef.current) return
      applyWorkflowState(next, epoch, false)
      if (next.status === 'generating') {
        wasGeneratingRef.current = true
        onNoticeRef.current?.({
          type: 'info',
          text: t('videoStudio.muse.regenSubmitted', { index }),
        })
        schedulePoll(epoch)
      }
    } catch (err) {
      if (epoch !== epochRef.current) return
      const msg = formatVideoStudioError(err)
      setActionError(msg)
      onNoticeRef.current?.({ type: 'error', text: msg })
    } finally {
      if (epoch === epochRef.current) {
        setSubmitting(false)
      }
    }
  }

  const handleSynthesize = async () => {
    const epoch = epochRef.current
    setSynthesizing(true)
    setSynthError(null)
    setActionError(null)
    try {
      const next = await videoStudioApi.synthesizeMuse(projectId)
      if (epoch !== epochRef.current) return
      loadedMergeKeyRef.current = null
      applyWorkflowState(next, epoch, false)
      if (next.merge.status === 'done') {
        onNoticeRef.current?.({
          type: 'success',
          text: t('videoStudio.muse.synthesizeSuccess'),
        })
        await onMerged?.()
      }
    } catch (err) {
      if (epoch !== epochRef.current) return
      const msg = formatVideoStudioError(err)
      setSynthError(msg)
      onNoticeRef.current?.({ type: 'error', text: msg })
      try {
        const refreshed = await videoStudioApi.getMuseState(projectId)
        if (epoch === epochRef.current) {
          applyWorkflowState(refreshed, epoch, false)
        }
      } catch {
        // Keep primary synthesis error visible.
      }
    } finally {
      if (epoch === epochRef.current) {
        setSynthesizing(false)
      }
    }
  }

  const handleUploadSegmentImage = async (index: 1 | 2 | 3, file: File | undefined) => {
    if (!file) return
    const epoch = epochRef.current
    setUploadingSeg(index)
    setActionError(null)
    try {
      const next = await videoStudioApi.uploadMuseSegmentImage(projectId, index, file)
      if (epoch !== epochRef.current) return
      applyWorkflowState(next, epoch, false)
      onNoticeRef.current?.({
        type: 'success',
        text: t('videoStudio.muse.uploadRefSuccess', { index }),
      })
    } catch (err) {
      if (epoch !== epochRef.current) return
      const msg = formatVideoStudioError(err)
      setActionError(msg)
      onNoticeRef.current?.({ type: 'error', text: msg })
    } finally {
      if (epoch === epochRef.current) {
        setUploadingSeg(null)
      }
    }
  }

  const handleCopySubtitles = async () => {
    if (!subtitlesText) return
    try {
      await navigator.clipboard?.writeText(subtitlesText)
      onNoticeRef.current?.({
        type: 'success',
        text: t('videoStudio.muse.subtitlesCopied'),
      })
    } catch (err) {
      onNoticeRef.current?.({ type: 'error', text: formatVideoStudioError(err) })
    }
  }

  const doneCount = SEGMENT_INDICES.filter(
    idx => getSegment(museState?.segments, idx)?.status === 'done',
  ).length
  const runningCount = SEGMENT_INDICES.filter(
    idx => getSegment(museState?.segments, idx)?.status === 'running',
  ).length
  const errorCount = SEGMENT_INDICES.filter(
    idx => getSegment(museState?.segments, idx)?.status === 'error',
  ).length

  const allSegmentsReady = SEGMENT_INDICES.every(idx => {
    const seg = getSegment(museState?.segments, idx)
    return seg?.status === 'done' && Boolean(seg.videoFile)
  })
  const hasAnySegmentFile = SEGMENT_INDICES.some(idx =>
    Boolean(getSegment(museState?.segments, idx)?.videoFile),
  )
  const groupCompleted = !museState?.group || museState.group.status === 'completed'
  const canSynthesize = !disabled && allSegmentsReady && groupCompleted

  const workflowStatus: MuseWorkflowStatus = museState?.status ?? 'idle'
  const progressPercent = Math.round((doneCount / SEGMENT_INDICES.length) * 100)
  const hasMergeFailure = Boolean(synthError || museState?.merge.status === 'error')
  const mergeFailureText =
    synthError ||
    (museState?.merge.errorCode
      ? `[${museState.merge.errorCode}] ${museState.merge.error || ''}`
      : museState?.merge.error || '')

  const focusBtnClass =
    'focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-1'

  return (
    <div
      data-testid="vs-muse-workflow-panel"
      className="p-3 rounded-lg bg-violet-50/50 border border-violet-200 space-y-3"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h4 className="text-xs font-semibold text-gray-900">
            {t('videoStudio.muse.title')}
          </h4>
          <p className="text-[11px] text-gray-600 mt-0.5">
            {t('videoStudio.muse.subtitle')}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span
            data-testid="vs-muse-workflow-status"
            data-status={workflowStatus}
            className={`px-2 py-0.5 rounded font-medium ${workflowStatusBadgeClass(workflowStatus)}`}
          >
            {t(`videoStudio.muse.workflowStatus.${workflowStatus}`)}
          </span>
          {museState?.group && (
            <span
              data-testid="vs-muse-group-status"
              data-status={museState.group.status}
              className={`px-2 py-0.5 rounded font-medium ${groupStatusBadgeClass(museState.group.status)}`}
            >
              {t('videoStudio.muse.groupLabel')}:{' '}
              {museState.group.id || t('videoStudio.muse.groupUnassigned')} ·{' '}
              {t(`videoStudio.muse.groupStatus.${museState.group.status}`)}
            </span>
          )}
        </div>
      </div>

      {/* Config + fixed read-only specs + primary actions */}
      <div className="p-2.5 bg-white rounded-md border border-violet-200/80 space-y-2 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-1.5">
              <span className="text-gray-600">{t('videoStudio.muse.ratioLabel')}:</span>
              <select
                aria-label={t('videoStudio.muse.ratioLabel')}
                data-testid="vs-muse-ratio-select"
                value={ratio}
                disabled={disabled}
                onChange={e => {
                  ratioDirtyRef.current = true
                  setRatio(e.target.value as MuseRatio)
                }}
                className={`px-2 py-1 border border-gray-300 rounded bg-white ${focusBtnClass}`}
              >
                <option value="9:16">{t('videoStudio.muse.ratio916')}</option>
                <option value="16:9">{t('videoStudio.muse.ratio169')}</option>
                <option value="1:1">{t('videoStudio.muse.ratio11')}</option>
              </select>
            </label>
            <button
              type="button"
              data-testid="vs-muse-save-config-btn"
              disabled={disabled}
              onClick={() => void handleSaveConfig()}
              className={`px-2.5 py-1 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50 ${focusBtnClass}`}
            >
              {savingConfig
                ? t('videoStudio.muse.savingConfig')
                : t('videoStudio.muse.saveConfigBtn')}
            </button>
          </div>

          <span
            data-testid="vs-muse-fixed-specs"
            className="px-2 py-0.5 rounded bg-gray-100 text-gray-700 text-[11px]"
          >
            {t('videoStudio.muse.fixedSpec', {
              resolution: museState?.resolution || projectResolution,
            })}
          </span>
        </div>

        {museState?.runRatio && museState.runRatio !== museState.ratio && (
          <div className="text-[11px] text-amber-800">
            {t('videoStudio.muse.runRatioMismatch', {
              runRatio: museState.runRatio,
              ratio: museState.ratio,
            })}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-gray-100">
          <label className="inline-flex items-center gap-1.5 text-[11px] text-gray-700 cursor-pointer">
            <input
              type="checkbox"
              data-testid="vs-muse-fresh-checkbox"
              checked={fresh}
              disabled={disabled}
              onChange={e => setFresh(e.target.checked)}
              className={focusBtnClass}
            />
            <span>{t('videoStudio.muse.freshLabel')}</span>
          </label>

          <button
            type="button"
            data-testid="vs-muse-generate-all-btn"
            disabled={disabled}
            onClick={() => void handleGenerateAll()}
            className={`px-3 py-1.5 text-xs font-medium bg-violet-600 text-white rounded-lg hover:bg-violet-700 disabled:opacity-50 ${focusBtnClass}`}
          >
            {isGenerating || submitting
              ? t('videoStudio.muse.generatingAll')
              : t('videoStudio.muse.generateAllBtn')}
          </button>

          <button
            type="button"
            data-testid="vs-muse-refresh-btn"
            disabled={refreshing}
            onClick={() => void fetchState(true)}
            className={`px-2.5 py-1.5 text-xs border border-gray-300 rounded-lg bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50 ${focusBtnClass}`}
          >
            {refreshing
              ? t('videoStudio.muse.refreshing')
              : t('videoStudio.muse.refreshBtn')}
          </button>

          <button
            type="button"
            data-testid="vs-muse-synthesize-btn"
            disabled={!canSynthesize}
            onClick={() => void handleSynthesize()}
            className={`ml-auto px-3.5 py-1.5 text-xs font-medium bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 disabled:opacity-50 ${focusBtnClass}`}
          >
            {synthesizing
              ? t('videoStudio.muse.synthesizing')
              : t('videoStudio.muse.synthesizeBtn')}
          </button>
        </div>
      </div>

      {/* Overall progress bar */}
      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-gray-700">
          <span data-testid="vs-muse-progress-text">
            {t('videoStudio.muse.progressSummary', {
              done: doneCount,
              running: runningCount,
              error: errorCount,
            })}
          </span>
          <span>{progressPercent}%</span>
        </div>
        <div
          role="progressbar"
          aria-valuenow={doneCount}
          aria-valuemin={0}
          aria-valuemax={3}
          aria-label={t('videoStudio.muse.progressSummary', {
            done: doneCount,
            running: runningCount,
            error: errorCount,
          })}
          className="w-full h-2 rounded-full bg-violet-100 overflow-hidden"
        >
          <div
            className="h-full bg-violet-600 transition-all duration-300"
            style={{ width: `${progressPercent}%` }}
          />
        </div>
      </div>

      {workflowStatus === 'stage6_required' && (
        <div
          data-testid="vs-muse-stage6-required-hint"
          className="p-2.5 rounded-md bg-amber-50 border border-amber-200 text-[11px] text-amber-900"
        >
          {t('videoStudio.muse.stage6RequiredHint')}
        </div>
      )}

      {museState?.group?.status === 'paused' && (
        <div
          data-testid="vs-muse-paused-hint"
          className="p-2.5 rounded-md bg-amber-50 border border-amber-200 text-[11px] text-amber-900"
        >
          {t('videoStudio.muse.pausedHint')}
        </div>
      )}

      {(actionError || museState?.error || museState?.fallback) && (
        <div
          data-testid="vs-muse-error-banner"
          className="p-2.5 rounded-md bg-rose-50 border border-rose-200 text-[11px] text-rose-900 space-y-1"
        >
          {actionError && <div>{actionError}</div>}
          {museState?.error && (
            <div>
              {museState.errorCode ? `[${museState.errorCode}] ` : ''}
              {museState.error}
            </div>
          )}
          {museState?.fallback && (
            <div>
              [{museState.fallback.code}] {museState.fallback.message}
            </div>
          )}
        </div>
      )}

      {/* 3 segment cards (fixed 1, 2, 3) */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
        {SEGMENT_INDICES.map(index => (
          <MuseSegmentCard
            key={index}
            projectId={projectId}
            index={index}
            segment={getSegment(museState?.segments, index)}
            manualSegment={getSegment(museState?.manualSegments, index)}
            disabled={disabled}
            uploading={uploadingSeg === index}
            focusBtnClass={focusBtnClass}
            onSaved={updated => applyWorkflowState(updated, epochRef.current, false)}
            onRegenerate={segIdx => void handleGenerateSegment(segIdx)}
            onUploadRef={(segIdx, file) => void handleUploadSegmentImage(segIdx, file)}
          />
        ))}
      </div>

      {/* Synthesis error with preserved 3-segment reminder */}
      {hasMergeFailure && (
        <div
          data-testid="vs-muse-merge-error"
          className="p-2.5 rounded-md bg-rose-50 border border-rose-200 text-[11px] text-rose-900 space-y-1"
        >
          <div className="font-semibold">
            {t('videoStudio.muse.mergeErrorTitle')}
            {mergeFailureText ? `: ${mergeFailureText}` : ''}
          </div>
          {hasAnySegmentFile && (
            <div
              data-testid="vs-muse-preserved-segments-hint"
              className="text-amber-900 bg-amber-50 border border-amber-200 rounded px-2 py-1"
            >
              {t('videoStudio.muse.preservedSegmentsHint')}
            </div>
          )}
        </div>
      )}

      {/* Merged video & subtitles */}
      {museState?.merge.status === 'done' && (
        <MuseMergedOutputBox
          projectId={projectId}
          merge={museState.merge}
          updatedAt={museState.updatedAt}
          qualityReport={qualityReport}
          busy={busy}
          draftUrl={draftUrl}
          onDraft={onDraft}
          onOpenFolder={async () => { try { await videoStudioApi.openDraftFolder(projectId) } catch (err) { setActionError(formatVideoStudioError(err)) } }}
          subtitlesText={subtitlesText}
          subtitlesLoading={subtitlesLoading}
          subtitlesError={subtitlesError}
          focusBtnClass={focusBtnClass}
          onRefreshSubtitles={() => void loadMergedExtras(epochRef.current)}
          onCopySubtitles={() => void handleCopySubtitles()}
        />
      )}
    </div>
  )
}
