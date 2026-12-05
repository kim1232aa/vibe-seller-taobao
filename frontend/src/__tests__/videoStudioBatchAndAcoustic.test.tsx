import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { videoStudioApi } from '../videoStudioApi'
import { VideoStudioWorkbench } from '../views/VideoStudioWorkbench'
import { makeCatalog, makeProject } from './videoStudioFixtures'

afterEach(() => vi.restoreAllMocks())

describe('VideoStudioWorkbench batch, acoustic & muse flows', () => {
  it('drives 10-step batch panel (upload images, start, stop, resume, project jump)', async () => {
    const prodA = makeProject({ id: 'vs_batch000001', title: '批量产物1' })
    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([prodA])
    vi.spyOn(videoStudioApi, 'getWritebackStatus').mockRejectedValue(new Error('skip'))
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue(null)

    const uploadBatchSpy = vi
      .spyOn(videoStudioApi, 'uploadBatchImages')
      .mockResolvedValue({
        images: [
          {
            file: 'batch_img_01.png',
            original_name: 'cup.png',
            mime_type: 'image/png',
            size_bytes: 1024,
          },
        ],
      })
    const startBatchSpy = vi
      .spyOn(videoStudioApi, 'startBatch')
      .mockResolvedValue({
        id: 'batch_11223344',
        status: 'running',
        output_dir: '/tmp/vs_out',
        model: 'taobao-main-video',
        stop_requested: false,
        ratio: '3:4',
        duration: '10',
        concurrency: 2,
        created_at: '2026-12-03T10:00:00Z',
        updated_at: '2026-12-03T10:00:00Z',
        current: 0,
        items: [
          {
            url: 'https://item.taobao.com/item.htm?id=100000000001',
            project_id: 'vs_batch000001',
            status: 'running',
            step: 'stage3',
            label: '阶段 3 · 改写',
            note: '正在生成脚本',
            file: '',
          },
        ],
      })
    const stopBatchSpy = vi.spyOn(videoStudioApi, 'stopBatch').mockResolvedValue({
      id: 'batch_11223344',
      status: 'stopped',
      output_dir: '/tmp/vs_out',
      model: 'taobao-main-video',
      stop_requested: true,
      ratio: '3:4',
      duration: '10',
      concurrency: 2,
      created_at: '2026-12-03T10:00:00Z',
      updated_at: '2026-12-03T10:01:00Z',
      current: -1,
      items: [
        {
          url: 'https://item.taobao.com/item.htm?id=100000000001',
          project_id: 'vs_batch000001',
          status: 'stopped',
          step: 'stage3',
          label: '阶段 3 · 改写',
          note: '已停止',
          file: '',
        },
      ],
    })
    const resumeBatchSpy = vi
      .spyOn(videoStudioApi, 'resumeBatch')
      .mockResolvedValue({
        id: 'batch_11223344',
        status: 'done',
        output_dir: '/tmp/vs_out',
        model: 'taobao-main-video',
        stop_requested: false,
        ratio: '3:4',
        duration: '10',
        concurrency: 2,
        created_at: '2026-12-03T10:00:00Z',
        updated_at: '2026-12-03T10:02:00Z',
        current: -1,
        items: [
          {
            url: 'https://item.taobao.com/item.htm?id=100000000001',
            project_id: 'vs_batch000001',
            status: 'done',
            step: 'save',
            label: '保存成片',
            note: '已保存 /tmp/vs_out/vs_batch000001.mp4',
            file: '/tmp/vs_out/vs_batch000001.mp4',
          },
        ],
      })

    render(<VideoStudioWorkbench />)
    fireEvent.click(await screen.findByTestId('vs-batch-toggle-btn'))

    const fileInput = screen.getByTestId('vs-batch-images-input')
    fireEvent.change(fileInput, {
      target: { files: [new File(['png'], 'cup.png', { type: 'image/png' })] },
    })
    await waitFor(() => expect(uploadBatchSpy).toHaveBeenCalledTimes(1))

    fireEvent.change(screen.getByTestId('vs-batch-links-input'), {
      target: { value: 'https://item.taobao.com/item.htm?id=100000000001' },
    })
    fireEvent.change(screen.getByTestId('vs-batch-output-dir-input'), {
      target: { value: '/tmp/vs_out' },
    })
    fireEvent.click(screen.getByTestId('vs-batch-start-btn'))

    await waitFor(() => expect(startBatchSpy).toHaveBeenCalledTimes(1))
    const queue = await screen.findByTestId('vs-batch-queue')
    expect(queue).toHaveTextContent('#vs_batch000001')

    fireEvent.click(screen.getByTestId('vs-batch-stop-btn'))
    await waitFor(() => expect(stopBatchSpy).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId('vs-batch-status-badge')).toHaveTextContent(
      '已暂停（可断点续跑）',
    )

    fireEvent.click(screen.getByTestId('vs-batch-resume-btn'))
    await waitFor(() => expect(resumeBatchSpy).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId('vs-batch-status-badge')).toHaveTextContent(
      '全部完成',
    )
  })

  it.each([true, false])('sends the selected reference workflow with the batch (rewrite=%s)', async rewrite => {
    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([])
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue(null)
    vi.spyOn(videoStudioApi, 'uploadBatchImages').mockResolvedValue({ images: [{
      file: 'widget.png', original_name: 'widget.png', mime_type: 'image/png', size_bytes: 32,
    }] })
    const start = vi.spyOn(videoStudioApi, 'startBatch').mockResolvedValue({
      id: 'batch_11223344', status: 'running', output_dir: '/tmp/video', model: 'taobao-main-video',
      stop_requested: false, ratio: '3:4', duration: '10', concurrency: 1,
      created_at: '', updated_at: '', current: 0, items: [],
    })
    render(<VideoStudioWorkbench />)
    fireEvent.click(await screen.findByTestId('vs-batch-toggle-btn'))
    fireEvent.change(screen.getByTestId('vs-batch-images-input'), {
      target: { files: [new File(['png'], 'widget.png', { type: 'image/png' })] },
    })
    fireEvent.change(screen.getByTestId('vs-batch-links-input'), { target: { value: 'https://item.taobao.com/item.htm?id=100000000001' } })
    fireEvent.change(screen.getByTestId('vs-batch-output-dir-input'), { target: { value: '/tmp/video' } })
    fireEvent.change(screen.getByLabelText('参考视频路径'), { target: { value: 'stores/acme/ref.mp4' } })
    const mode = screen.getByLabelText('参考视频用途')
    expect(mode).toHaveValue('rewrite')
    expect(screen.getByTestId('vs-batch-grid-cost-warning')).toBeInTheDocument()
    if (!rewrite) fireEvent.change(mode, { target: { value: 'acoustic' } })
    if (!rewrite) {
      expect(screen.queryByTestId('vs-batch-grid-cost-warning')).not.toBeInTheDocument()
    }
    await waitFor(() => expect(screen.getByTestId('vs-batch-start-btn')).toBeEnabled())
    fireEvent.click(screen.getByTestId('vs-batch-start-btn'))
    await waitFor(() => expect(start).toHaveBeenCalledWith(expect.objectContaining({
      reference_video_path: 'stores/acme/ref.mp4', reverse_reference: rewrite,
    })))
  })

  it('warns that the video model rejects the default 3:4 ratio and clears it for the local channel', async () => {
    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([])
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue(null)
    render(<VideoStudioWorkbench />)
    fireEvent.click(await screen.findByTestId('vs-batch-toggle-btn'))
    expect(screen.queryByTestId('vs-batch-ratio-warning')).not.toBeInTheDocument()
    fireEvent.change(screen.getByTestId('vs-batch-model-select'), {
      target: { value: 'seedance-2.5' },
    })
    expect(screen.getByTestId('vs-batch-ratio-warning')).toHaveTextContent('3:4')
    fireEvent.change(screen.getByTestId('vs-batch-ratio-select'), {
      target: { value: '9:16' },
    })
    expect(screen.queryByTestId('vs-batch-ratio-warning')).not.toBeInTheDocument()
  })

  it('wires probeMedia, acoustic analysis & Muse import consistently with Qianniu status', async () => {
    const groupId = 'vgrp_' + 'a'.repeat(32)
    const base = makeProject()
    const withMuse = makeProject({
      muse: {
        source: 'external_import',
        group: { id: groupId, status: 'completed' },
        merge: {
          status: 'done',
          videoFile: `stage7/muse-groups/${groupId}/merged-video.mp4`,
        },
      },
      writeback: {
        status: 'idle',
        step: '',
        store_id: null,
        item_id: null,
        video_rel_path: null,
        muse_group_id: groupId,
        video_id: null,
        video_url: null,
        audit_status: null,
        before_video_ids: [],
        observed_video_ids: [],
        readback_verified: false,
        human_required: false,
        punish_url: null,
        error_code: null,
        error_message: null,
        validation: null,
        started_at: null,
        completed_at: null,
        updated_at: null,
      },
      updated_at: '2026-12-03T10:10:00Z',
    })

    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([base])
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue(null)
    const wbStatusSpy = vi
      .spyOn(videoStudioApi, 'getWritebackStatus')
      .mockRejectedValue(new Error('not needed'))
    const probeSpy = vi.spyOn(videoStudioApi, 'probeMedia').mockResolvedValue({
      duration: 6.0,
      width: 1080,
      height: 1440,
      fps: 30,
      aspect: '3:4',
      vcodec: 'h264',
      acodec: 'aac',
      has_audio: true,
      size_bytes: 204800,
    })
    const acSpy = vi
      .spyOn(videoStudioApi, 'analyzeAcousticUpload')
      .mockResolvedValue({
        source_name: 'ref.mp4',
        duration_sec: 6.0,
        has_dialogue: false,
        dialogue_type: '单人口播解说',
        summary: '模式：单人口播解说；分句：1 句；声线：女声（均值 205 Hz）；语速节奏：中',
        sentences: [
          {
            sentence_id: 'S01',
            start_sec: '00:00.000',
            end_sec: '00:03.000',
            duration_sec: '3.000秒',
            f0_hz: 205.0,
            gender: '女声',
            speaker_source: '角色A（女性主角）',
            voice_id: 'Voice_A',
            speaking_style: '',
            audio_emotion: '强调',
            emotion_intensity: '7',
            speech_pace: '中',
            continuity: '新句开始',
            text: '三秒整洁桌面',
          },
        ],
      })
    const museImportSpy = vi
      .spyOn(videoStudioApi, 'importMuseGroup')
      .mockResolvedValue(withMuse)
    const draftSpy = vi
      .spyOn(videoStudioApi, 'createDraft')
      .mockResolvedValue(withMuse)

    render(<VideoStudioWorkbench />)

    await screen.findByTestId('vs-acoustic-panel')
    fireEvent.change(screen.getByTestId('vs-acoustic-path-input'), {
      target: { value: 'stores/tb/ref.mp4' },
    })
    fireEvent.click(screen.getByTestId('vs-probe-media-btn'))
    await waitFor(() => expect(probeSpy).toHaveBeenCalledWith('stores/tb/ref.mp4'))
    expect(await screen.findByTestId('vs-probed-media-card')).toHaveTextContent(
      '1080×1440 (3:4)',
    )

    fireEvent.change(screen.getByTestId('vs-acoustic-file-input'), {
      target: { files: [new File(['mp4'], 'ref.mp4', { type: 'video/mp4' })] },
    })
    await waitFor(() => expect(acSpy).toHaveBeenCalledTimes(1))
    expect(await screen.findByTestId('vs-acoustic-result')).toHaveTextContent(
      '单人口播解说',
    )
    fireEvent.click(screen.getByTestId('vs-acoustic-apply-btn'))

    // Muse upload + mode='muse' draft export
    fireEvent.change(screen.getByTestId('vs-muse-upload-video-input'), {
      target: {
        files: [new File(['mp4'], 'merged.mp4', { type: 'video/mp4' })],
      },
    })
    await waitFor(() => expect(museImportSpy).toHaveBeenCalledTimes(1))

    fireEvent.change(screen.getByTestId('vs-draft-mode-select'), {
      target: { value: 'muse' },
    })
    fireEvent.click(screen.getByTestId('vs-create-draft-btn'))
    await waitFor(() =>
      expect(draftSpy).toHaveBeenCalledWith('vs_demo123456', {
        draft_name: '',
        mode: 'muse',
        export_zip: true,
        install_into_editor: false,
        allow_replace: false,
      }),
    )

    // QianniuPublishPanel initial status check also passes museGroupId consistently
    await waitFor(() =>
      expect(wbStatusSpy).toHaveBeenCalledWith('vs_demo123456', groupId),
    )
  })

  it('toggles pure-action has_spoken_line=false and renders muse_9image_reverse output card', async () => {
    const withAsset = makeProject({
      assets: [
        {
          asset_id: 'asset_a1',
          filename: 'asset_a1.png',
          rel_path: 'assets/asset_a1.png',
          preview_url: '/a.png',
          source_type: 'upload',
          source_name: 'a.png',
          width: 400,
          height: 400,
          format: 'png',
          size_bytes: 5000,
          sha256: 'hash1',
          created_at: '',
        },
      ],
    })
    const museResultProj = makeProject({
      ...withAsset,
      prompt_mode: 'muse_9image_reverse',
      creative_prompt_key: 'muse_9image_reverse',
      has_spoken_line: false,
      script: {
        ...withAsset.script,
        prompt_mode: 'muse_9image_reverse',
        creative_prompt_key: 'muse_9image_reverse',
        has_spoken_line: false,
        summary: '纯动作视觉三段故事线',
        voiceover_script: '',
        muse_result: {
          storyline: '纯动作视觉三段故事线',
          voice_lock: '仅保留环境音效与物理操作声',
          image_analyses: [{ index: 1, description: '主体清晰' }],
          segments: [
            {
              segment_index: 1,
              visualAnchors: '桌面自然光开箱纯动作演示',
              shots: [],
            },
          ],
        },
        shots: [],
      },
      updated_at: '2026-12-03T11:00:00Z',
    })

    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([withAsset])
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue(null)
    vi.spyOn(videoStudioApi, 'getWritebackStatus').mockRejectedValue(new Error('skip'))
    const genSpy = vi
      .spyOn(videoStudioApi, 'generateScript')
      .mockResolvedValue(museResultProj)

    render(<VideoStudioWorkbench />)

    const spokenToggle = await screen.findByTestId('vs-has-spoken-line-toggle')
    fireEvent.click(spokenToggle)
    fireEvent.change(screen.getByTestId('vs-prompt-mode-select'), {
      target: { value: 'muse_9image_reverse' },
    })
    fireEvent.click(screen.getByTestId('vs-generate-script-btn'))

    await waitFor(() =>
      expect(genSpy).toHaveBeenCalledWith(
        'vs_demo123456',
        expect.objectContaining({
          prompt_mode: 'muse_9image_reverse',
          creative_prompt_key: 'muse_9image_reverse',
          has_spoken_line: false,
        }),
      ),
    )

    const museCard = await screen.findByTestId('vs-muse-script-card')
    expect(museCard).toHaveTextContent('纯动作视觉三段故事线')
    expect(museCard).toHaveTextContent('仅保留环境音效与物理操作声')
  })
})
