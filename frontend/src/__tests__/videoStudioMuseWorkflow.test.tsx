import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MuseThreeSegmentPanel } from '../components/videoStudio/MuseThreeSegmentPanel'
import { SynthesisDraftPanel } from '../components/videoStudio/SynthesisDraftPanel'
import i18n from '../i18n'
import { videoStudioApi } from '../videoStudioApi'
import type { MuseWorkflowState } from '../videoStudioTypes'
import { makeProject } from './videoStudioFixtures'

const GID = 'vgrp_' + 'a'.repeat(32)

function makeMuseState(overrides: Partial<MuseWorkflowState> = {}): MuseWorkflowState {
  const baseSegments: MuseWorkflowState['segments'] = {
    '1': {
      segmentIndex: 1,
      timeRange: '0-10s',
      status: 'idle',
      jobId: null,
      taskId: null,
      prompt: 'Shot 1-3 prompt',
      spokenText: '第一段口播',
      storyboardFiles: ['stage4/muse/01.png', 'stage4/muse/02.png', 'stage4/muse/03.png'],
      characterImageIds: ['char_1'],
      productImageIds: ['asset_a1'],
      customImageFiles: [],
      styleTailFile: null,
      videoFile: null,
      srtFile: null,
      actualDurationSec: null,
      hasAudio: null,
      whisperStatus: null,
      transcript: null,
      error: null,
      errorCode: null,
      updatedAt: null,
    },
    '2': {
      segmentIndex: 2,
      timeRange: '10-20s',
      status: 'idle',
      jobId: null,
      taskId: null,
      prompt: 'Shot 4-6 prompt',
      spokenText: '第二段口播',
      storyboardFiles: ['stage4/muse/04.png', 'stage4/muse/05.png', 'stage4/muse/06.png'],
      characterImageIds: ['char_1'],
      productImageIds: ['asset_a1'],
      customImageFiles: [],
      styleTailFile: 'stage4/muse/03.png',
      videoFile: null,
      srtFile: null,
      actualDurationSec: null,
      hasAudio: null,
      whisperStatus: null,
      transcript: null,
      error: null,
      errorCode: null,
      updatedAt: null,
    },
    '3': {
      segmentIndex: 3,
      timeRange: '20-30s',
      status: 'idle',
      jobId: null,
      taskId: null,
      prompt: 'Shot 7-9 prompt',
      spokenText: '第三段口播',
      storyboardFiles: ['stage4/muse/07.png', 'stage4/muse/08.png', 'stage4/muse/09.png'],
      characterImageIds: ['char_1'],
      productImageIds: ['asset_a1'],
      customImageFiles: [],
      styleTailFile: 'stage4/muse/06.png',
      videoFile: null,
      srtFile: null,
      actualDurationSec: null,
      hasAudio: null,
      whisperStatus: null,
      transcript: null,
      error: null,
      errorCode: null,
      updatedAt: null,
    },
  }
  return {
    projectId: 'vs_demo123456',
    runId: null,
    status: 'idle',
    ratio: '9:16',
    runRatio: null,
    resolution: '1080p',
    segments: baseSegments,
    manualSegments: {},
    group: null,
    merge: {
      status: 'idle',
      videoFile: null,
      srtFile: null,
      qualityReportFile: null,
      totalDuration: null,
      width: null,
      height: null,
      error: null,
      errorCode: null,
    },
    fallback: null,
    error: null,
    errorCode: null,
    updatedAt: null,
    ...overrides,
  }
}

function makeDoneSegments(): MuseWorkflowState['segments'] {
  const base = makeMuseState().segments
  return {
    '1': {
      ...base['1'],
      status: 'done',
      videoFile: `stage7/muse-groups/${GID}/seg1.mp4`,
      srtFile: `stage7/muse-groups/${GID}/seg1.srt`,
      actualDurationSec: 10.0,
      hasAudio: true,
      whisperStatus: 'ok',
      updatedAt: '2026-12-04T10:01:00Z',
    },
    '2': {
      ...base['2'],
      status: 'done',
      videoFile: `stage7/muse-groups/${GID}/seg2.mp4`,
      srtFile: `stage7/muse-groups/${GID}/seg2.srt`,
      actualDurationSec: 10.0,
      hasAudio: true,
      whisperStatus: 'ok',
      updatedAt: '2026-12-04T10:02:00Z',
    },
    '3': {
      ...base['3'],
      status: 'done',
      videoFile: `stage7/muse-groups/${GID}/seg3.mp4`,
      srtFile: `stage7/muse-groups/${GID}/seg3.srt`,
      actualDurationSec: 10.0,
      hasAudio: true,
      whisperStatus: 'ok',
      updatedAt: '2026-12-04T10:03:00Z',
    },
  }
}

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('MuseThreeSegmentPanel & SynthesisDraftPanel Muse workflow', () => {
  it('saves ratio config via PUT /config and displays fixed read-only 3x10s spec in zh & en', async () => {
    const prevLang = i18n.language
    await act(async () => {
      await i18n.changeLanguage('zh')
    })
    try {
      const initial = makeMuseState({ status: 'idle', ratio: '9:16', resolution: '1080p' })
      const updated = makeMuseState({ status: 'idle', ratio: '16:9', resolution: '1080p' })
      const getSpy = vi.spyOn(videoStudioApi, 'getMuseState').mockResolvedValue(initial)
      const cfgSpy = vi.spyOn(videoStudioApi, 'updateMuseConfig').mockResolvedValue(updated)
      const noop = vi.fn().mockResolvedValue(undefined)

      const { rerender, unmount } = render(
        <SynthesisDraftPanel
          project={makeProject()}
          catalog={null}
          busy={false}
          onGenerateTts={noop}
          onComposeVideo={noop}
          onProbeVideo={noop}
          onCreateDraft={noop}
          onConfirmOutput={noop}
        />,
      )

      await waitFor(() => expect(getSpy).toHaveBeenCalledWith('vs_demo123456'))
      await waitFor(() =>
        expect(screen.getByTestId('vs-muse-ratio-select')).toHaveValue('9:16'),
      )
      expect(screen.getByTestId('vs-muse-fixed-specs')).toHaveTextContent('3 段 × 10 秒/段')
      expect(screen.getByTestId('vs-muse-fixed-specs')).toHaveTextContent('1080p')

      expect(screen.getAllByRole('button', { name: '从项目选参考图' })).toHaveLength(3)
      const genBtn = screen.getByTestId('vs-muse-generate-all-btn')
      const saveBtn = screen.getByTestId('vs-muse-save-config-btn')
      expect(genBtn.tagName).toBe('BUTTON')
      expect(saveBtn.tagName).toBe('BUTTON')
      expect(genBtn.tabIndex).toBeGreaterThanOrEqual(0)

      fireEvent.change(screen.getByTestId('vs-muse-ratio-select'), {
        target: { value: '16:9' },
      })
      fireEvent.click(saveBtn)
      await waitFor(() =>
        expect(cfgSpy).toHaveBeenCalledWith('vs_demo123456', { ratio: '16:9' }),
      )
      await waitFor(() => expect(saveBtn).toBeEnabled())
      expect(screen.getByTestId('vs-muse-ratio-select')).toHaveValue('16:9')

      await act(async () => {
        await i18n.changeLanguage('en')
      })
      rerender(
        <SynthesisDraftPanel
          project={makeProject()}
          catalog={null}
          busy={false}
          onGenerateTts={noop}
          onComposeVideo={noop}
          onProbeVideo={noop}
          onCreateDraft={noop}
          onConfirmOutput={noop}
        />,
      )
      expect(screen.getByTestId('vs-muse-fixed-specs')).toHaveTextContent(
        'Fixed spec: 3 segments × 10s each',
      )
      expect(screen.getByTestId('vs-muse-generate-all-btn')).toHaveTextContent(
        'Generate 3 segments',
      )
      unmount()
    } finally {
      await act(async () => {
        await i18n.changeLanguage(prevLang)
      })
    }
  })

  it('saves the second segment references without replacing the first or third', async () => {
    await i18n.changeLanguage('zh')
    const state = makeMuseState()
    vi.spyOn(videoStudioApi, 'getMuseState').mockResolvedValue(state)
    vi.spyOn(videoStudioApi, 'museReferences').mockResolvedValue([
      { kind: 'productImageIds', value: 'asset_alt', label: '另一件商品图', url: '' },
    ])
    const save = vi.spyOn(videoStudioApi, 'updateMuseSegmentImages').mockResolvedValue(state)
    render(<MuseThreeSegmentPanel projectId={state.projectId} busy={false} />)
    await screen.findByText('第二段口播')
    fireEvent.click(screen.getAllByRole('button', { name: '从项目选参考图' })[1])
    fireEvent.click(await screen.findByLabelText('另一件商品图'))
    fireEvent.click(screen.getByRole('button', { name: '保存本段参考图' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith(state.projectId, 2, {
      storyboardFiles: state.segments[2].storyboardFiles, characterImageIds: ['char_1'], productImageIds: ['asset_a1', 'asset_alt'], customImageFiles: [],
    }))
  })

  it('triggers generate-all with fresh flag, polls submitting -> active -> paused -> completed, then synthesizes & shows merged video + subtitles', async () => {
    const prevLang = i18n.language
    await act(async () => {
      await i18n.changeLanguage('zh')
    })
    try {
      const initial = makeMuseState({ status: 'stage6_required' })
      const submittingState = makeMuseState({
        status: 'generating',
        runId: GID,
        group: { id: null, status: 'submitting', createdAt: null, updatedAt: null },
        segments: {
          ...initial.segments,
          '1': { ...initial.segments['1'], status: 'running' },
        },
      })
      const activeState = makeMuseState({
        status: 'generating',
        runId: GID,
        group: { id: GID, status: 'active', createdAt: null, updatedAt: null },
        segments: {
          '1': { ...makeDoneSegments()['1'] },
          '2': { ...initial.segments['2'], status: 'running' },
          '3': { ...initial.segments['3'], status: 'idle' },
        },
      })
      const pausedErrorState = makeMuseState({
        status: 'error',
        runId: GID,
        error: 'Muse 视频组已暂停',
        errorCode: 'MUSE_GROUP_PAUSED',
        group: { id: GID, status: 'paused', createdAt: null, updatedAt: null },
        segments: {
          '1': { ...makeDoneSegments()['1'] },
          '2': {
            ...initial.segments['2'],
            status: 'error',
            error: 'Muse 第 2 段生成失败',
            errorCode: 'MUSE_GROUP_SEGMENT_FAILED',
          },
          '3': { ...initial.segments['3'], status: 'idle' },
        },
      })
      const completedState = makeMuseState({
        status: 'done',
        runId: GID,
        group: { id: GID, status: 'completed', createdAt: null, updatedAt: null },
        segments: makeDoneSegments(),
      })
      const mergedState = makeMuseState({
        ...completedState,
        updatedAt: '2026-12-04T10:05:00Z',
        merge: {
          status: 'done',
          videoFile: `stage7/muse-groups/${GID}/merged-video.mp4`,
          srtFile: `stage7/muse-groups/${GID}/merged-subtitles.srt`,
          qualityReportFile: `stage7/muse-groups/${GID}/quality-report.json`,
          totalDuration: 30.0,
          width: 1080,
          height: 1920,
          error: null,
          errorCode: null,
        },
      })

      const getSpy = vi
        .spyOn(videoStudioApi, 'getMuseState')
        .mockResolvedValueOnce(initial)
        .mockResolvedValueOnce(activeState)
        .mockResolvedValueOnce(pausedErrorState)
        .mockResolvedValueOnce(completedState)

      const genAllSpy = vi
        .spyOn(videoStudioApi, 'generateMuseAll')
        .mockResolvedValueOnce(submittingState)
        .mockResolvedValueOnce(submittingState)

      const synthSpy = vi
        .spyOn(videoStudioApi, 'synthesizeMuse')
        .mockResolvedValueOnce(mergedState)

      const subSpy = vi
        .spyOn(videoStudioApi, 'getMuseSubtitles')
        .mockResolvedValueOnce({
          content: '1\n00:00:00,000 --> 00:00:10,000\n第一段口播\n',
        })

      const reportSpy = vi
        .spyOn(videoStudioApi, 'getMuseQualityReport')
        .mockResolvedValueOnce({
          duration: 30.0,
          width: 1080,
          height: 1920,
          fps: 30,
          aspect: '9:16',
          vcodec: 'h264',
          acodec: 'aac',
          has_audio: true,
          size_bytes: 1024000,
          requested_resolution: '1080p',
          expected_duration: 30,
          segments: [],
          warnings: ['第 2 段已统一到成片尺寸'],
        })

      const onNotice = vi.fn()

      const { unmount } = render(
        <MuseThreeSegmentPanel
          projectId="vs_demo123456"
          busy={false}
          pollIntervalMs={10}
          onNotice={onNotice}
        />,
      )

      await waitFor(() => expect(getSpy).toHaveBeenCalledTimes(1))
      expect(await screen.findByTestId('vs-muse-stage6-required-hint')).toBeInTheDocument()
      expect(screen.getByTestId('vs-muse-synthesize-btn')).toBeDisabled()

      // 1. Trigger generate-all with fresh=false
      fireEvent.click(screen.getByTestId('vs-muse-generate-all-btn'))
      await waitFor(() =>
        expect(genAllSpy).toHaveBeenNthCalledWith(1, 'vs_demo123456', { fresh: false }),
      )
      await waitFor(() =>
        expect(screen.getByTestId('vs-muse-group-status')).toHaveTextContent('submitting'),
      )

      // Poll -> active -> paused error
      await waitFor(() =>
        expect(screen.getByTestId('vs-muse-paused-hint')).toBeInTheDocument(),
      )
      expect(screen.getByTestId('vs-muse-error-banner')).toHaveTextContent(
        '[MUSE_GROUP_PAUSED] Muse 视频组已暂停',
      )
      expect(screen.getByTestId('vs-muse-seg-error-2')).toHaveTextContent(
        '[MUSE_GROUP_SEGMENT_FAILED] Muse 第 2 段生成失败',
      )
      expect(screen.getByTestId('vs-muse-progress-text')).toHaveTextContent('已完成 1/3 段')
      expect(screen.getByTestId('vs-muse-synthesize-btn')).toBeDisabled()

      // 2. Toggle fresh=true and regenerate all -> completed
      fireEvent.click(screen.getByTestId('vs-muse-fresh-checkbox'))
      fireEvent.click(screen.getByTestId('vs-muse-generate-all-btn'))
      await waitFor(() =>
        expect(genAllSpy).toHaveBeenNthCalledWith(2, 'vs_demo123456', { fresh: true }),
      )
      await waitFor(() =>
        expect(screen.getByTestId('vs-muse-group-status')).toHaveTextContent('completed'),
      )
      expect(screen.getByTestId('vs-muse-progress-text')).toHaveTextContent('已完成 3/3 段')
      await waitFor(() => expect(screen.getByTestId('vs-muse-synthesize-btn')).toBeEnabled())

      // 3. Synthesize -> merged video + subtitles + quality report
      fireEvent.click(screen.getByTestId('vs-muse-synthesize-btn'))
      await waitFor(() => expect(synthSpy).toHaveBeenCalledWith('vs_demo123456'))
      await waitFor(() => expect(subSpy).toHaveBeenCalledWith('vs_demo123456'))
      await waitFor(() => expect(reportSpy).toHaveBeenCalledWith('vs_demo123456'))

      const mergedVideo = await screen.findByTestId('vs-muse-merged-video')
      expect(mergedVideo).toHaveAttribute(
        'src',
        '/api/projects/vs_demo123456/stage7/muse/merged-video',
      )
      await waitFor(() =>
        expect(screen.getByTestId('vs-muse-subtitles-content')).toHaveTextContent('第一段口播'),
      )
      await waitFor(() =>
        expect(screen.getByTestId('vs-muse-quality-warnings')).toHaveTextContent(
          '第 2 段已统一到成片尺寸',
        ),
      )
      unmount()
    } finally {
      await act(async () => {
        await i18n.changeLanguage(prevLang)
      })
    }
  })

  it('supports single-segment regeneration via POST /segments/{index}/generate and shows preserved-segments hint on synthesis failure', async () => {
    const prevLang = i18n.language
    await act(async () => {
      await i18n.changeLanguage('zh')
    })
    try {
      const doneState = makeMuseState({
        status: 'done',
        runId: GID,
        group: { id: GID, status: 'completed', createdAt: null, updatedAt: null },
        segments: makeDoneSegments(),
      })
      const seg2Regening = makeMuseState({
        ...doneState,
        status: 'generating',
        manualSegments: {
          '2': {
            ...doneState.segments['2'],
            status: 'running',
            videoFile: null,
          },
        },
      })
      const seg2ManualDone = makeMuseState({
        ...doneState,
        status: 'done',
        manualSegments: {
          '2': {
            ...doneState.segments['2'],
            status: 'done',
            videoFile: 'stage7/muse-seg2.mp4',
            updatedAt: '2026-12-04T10:10:00Z',
          },
        },
      })
      const mergeErrorState = makeMuseState({
        ...seg2ManualDone,
        merge: {
          status: 'error',
          videoFile: null,
          srtFile: null,
          qualityReportFile: null,
          totalDuration: null,
          width: null,
          height: null,
          error: 'Muse 视频合成失败，请检查片段和 ffmpeg / ffprobe',
          errorCode: 'MUSE_SYNTHESIS_FAILED',
        },
      })

      const getSpy = vi
        .spyOn(videoStudioApi, 'getMuseState')
        .mockResolvedValueOnce(doneState)
        .mockResolvedValueOnce(seg2ManualDone)
        .mockResolvedValueOnce(mergeErrorState)
      const segSpy = vi
        .spyOn(videoStudioApi, 'generateMuseSegment')
        .mockResolvedValueOnce(seg2Regening)
      const synthErr = Object.assign(new Error('Request failed (500)'), {
        detail: {
          code: 'MUSE_SYNTHESIS_FAILED',
          message: 'Muse 视频合成失败，请检查片段和 ffmpeg / ffprobe',
        },
        status: 500,
      })
      const synthSpy = vi.spyOn(videoStudioApi, 'synthesizeMuse').mockRejectedValueOnce(synthErr)

      const { unmount } = render(
        <MuseThreeSegmentPanel
          projectId="vs_demo123456"
          busy={false}
          pollIntervalMs={10}
        />,
      )

      await waitFor(() => expect(getSpy).toHaveBeenCalledTimes(1))
      expect(await screen.findByTestId('vs-muse-seg-video-1')).toHaveAttribute(
        'src',
        '/api/projects/vs_demo123456/stage7/muse/segments/1/video',
      )

      // Regenerate segment 2
      fireEvent.click(screen.getByTestId('vs-muse-regen-seg-2'))
      await waitFor(() => expect(segSpy).toHaveBeenCalledWith('vs_demo123456', 2))

      const manualVideo = await screen.findByTestId('vs-muse-manual-video-2')
      expect(manualVideo).toHaveAttribute(
        'src',
        '/api/projects/vs_demo123456/stage7/muse/segments/2/video?manual=true',
      )
      await waitFor(() => expect(screen.getByTestId('vs-muse-synthesize-btn')).toBeEnabled())

      // Synthesis fails -> error + preserved 3 segments reminder + all 3 segment videos still rendered
      fireEvent.click(screen.getByTestId('vs-muse-synthesize-btn'))
      await waitFor(() => expect(synthSpy).toHaveBeenCalledWith('vs_demo123456'))
      await waitFor(() => expect(getSpy).toHaveBeenCalledTimes(3))
      await waitFor(() => expect(screen.getByTestId('vs-muse-synthesize-btn')).toBeEnabled())

      const errBox = await screen.findByTestId('vs-muse-merge-error')
      expect(errBox).toHaveTextContent('MUSE_SYNTHESIS_FAILED')
      expect(screen.getByTestId('vs-muse-preserved-segments-hint')).toHaveTextContent(
        '三个分段视频文件已完整保留',
      )
      expect(screen.getByTestId('vs-muse-seg-video-1')).toBeInTheDocument()
      expect(screen.getByTestId('vs-muse-seg-video-2')).toBeInTheDocument()
      expect(screen.getByTestId('vs-muse-seg-video-3')).toBeInTheDocument()
      unmount()
    } finally {
      await act(async () => {
        await i18n.changeLanguage(prevLang)
      })
    }
  })

  it('sends exact HTTP routes and payloads through videoStudioApi', async () => {
    const mockState = makeMuseState()
    const fetchMock = vi.fn().mockImplementation(async () =>
      new Response(JSON.stringify(mockState), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)

    await videoStudioApi.getMuseState('proj 1')
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/projects/proj%201/stage7/muse',
      expect.objectContaining({ credentials: 'include' }),
    )

    await videoStudioApi.updateMuseConfig('proj 1', { ratio: '16:9' })
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/projects/proj%201/stage7/muse/config',
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({ ratio: '16:9' }),
      }),
    )

    await videoStudioApi.generateMuseAll('proj 1', { fresh: true })
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/projects/proj%201/stage7/muse/generate-all',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ fresh: true }),
      }),
    )

    await videoStudioApi.generateMuseSegment('proj 1', 3)
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/projects/proj%201/stage7/muse/segments/3/generate',
      expect.objectContaining({
        method: 'POST',
        body: undefined,
      }),
    )

    await videoStudioApi.synthesizeMuse('proj 1')
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/projects/proj%201/stage7/muse/synthesize',
      expect.objectContaining({
        method: 'POST',
        body: undefined,
      }),
    )

    const imgFile = new File(['pngbytes'], 'ref.png', { type: 'image/png' })
    await videoStudioApi.uploadMuseSegmentImage('proj 1', 1, imgFile)
    const [, uploadInit] = fetchMock.mock.calls[fetchMock.mock.calls.length - 1]
    expect(fetchMock.mock.calls[fetchMock.mock.calls.length - 1][0]).toBe(
      '/api/projects/proj%201/stage7/muse/segments/1/images/upload',
    )
    expect(uploadInit.method).toBe('POST')
    expect(uploadInit.body).toBeInstanceOf(FormData)
    expect((uploadInit.body as FormData).get('image')).toBe(imgFile)

    vi.unstubAllGlobals()
  })
})
