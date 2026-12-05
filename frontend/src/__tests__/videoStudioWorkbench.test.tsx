import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SynthesisDraftPanel } from '../components/videoStudio/SynthesisDraftPanel'
import i18n from '../i18n'
import { videoStudioApi } from '../videoStudioApi'
import { VideoStudioWorkbench } from '../views/VideoStudioWorkbench'
import { makeCatalog, makeProject } from './videoStudioFixtures'

afterEach(() => vi.restoreAllMocks())

describe('VideoStudioWorkbench', () => {
  it('defaults to automatic synthesis and submits explicit silent or static modes', async () => {
    const previousLanguage = i18n.language
    await i18n.changeLanguage('en')
    try {
      const base = makeProject()
      const project = makeProject({
        ...base,
        store_id: 'store-example',
        item_id: 'widget-006',
        confirmations: {
          ...base.confirmations,
          images: { ...base.confirmations.images, confirmed: true },
          script: { ...base.confirmations.script, confirmed: true },
        },
      })
      const compose = vi.fn().mockResolvedValue(undefined)
      const noop = vi.fn().mockResolvedValue(undefined)
      const { unmount } = render(
        <SynthesisDraftPanel
          project={project}
          catalog={null}
          busy={false}
          onGenerateTts={noop}
          onComposeVideo={compose}
          onProbeVideo={noop}
          onCreateDraft={noop}
          onConfirmOutput={noop}
        />,
      )
      const mode = screen.getByRole('combobox', { name: 'Synthesis mode' })
      const submit = screen.getByTestId('vs-compose-video-btn')
      expect(mode).toHaveValue('auto')
      fireEvent.click(submit)
      expect(compose).toHaveBeenLastCalledWith({
        mode: 'auto', aspect_ratio: '3:4', resolution: '1080p', include_audio: true,
      })
      fireEvent.change(mode, { target: { value: 'carousel' } })
      fireEvent.click(submit)
      expect(compose).toHaveBeenLastCalledWith({
        mode: 'carousel', aspect_ratio: '3:4', resolution: '1080p', include_audio: false,
      })
      fireEvent.change(mode, { target: { value: 'static' } })
      fireEvent.click(submit)
      expect(compose).toHaveBeenLastCalledWith({
        mode: 'static', aspect_ratio: '3:4', resolution: '1080p', include_audio: true,
      })
      unmount()
    } finally {
      await i18n.changeLanguage(previousLanguage)
    }
  })

  it('runs end-to-end project creation, local asset import, script edit, TTS, compose, draft ZIP & separate confirmations', async () => {
    const baseProj = makeProject()
    const withAsset = makeProject({
      assets: [
        {
          asset_id: 'asset_a1',
          filename: 'asset_a1.png',
          rel_path: 'assets/asset_a1.png',
          preview_url: '/api/video-studio/projects/vs_demo123456/assets/asset_a1/file',
          source_type: 'local_path',
          source_name: 'candle.png',
          width: 800,
          height: 800,
          format: 'png',
          size_bytes: 12000,
          sha256: 'abc',
          created_at: '2026-12-02T10:01:00Z',
        },
      ],
      updated_at: '2026-12-02T10:01:00Z',
    })
    const imgConfirmed = makeProject({
      ...withAsset,
      status: 'images_confirmed',
      confirmations: {
        ...withAsset.confirmations,
        images: {
          confirmed: true,
          confirmed_at: '2026-12-02T10:02:00Z',
          note: null,
          asset_ids: ['asset_a1'],
        },
      },
      updated_at: '2026-12-02T10:02:00Z',
    })
    const withScript = makeProject({
      ...imgConfirmed,
      status: 'script_ready',
      script: {
        model_used: 'auto/gemini-4-hydrogen',
        prompt_mode: 'taobao_storyboard',
        summary: '香薰蜡烛氛围感主图',
        voiceover_script: '回家总觉得少点仪式感？点上这杯大豆香薰蜡烛就够了。',
        strategy: {
          id: 'combo_06',
          num: 6,
          hook: '缺失钩子',
          pain: '缺失感型',
          solution: '完成收尾型',
          formula: 'Before→过程→After',
          script_pattern: '',
        },
        preset: {
          slot_id: 'main_01',
          title: '主图01_营销爆款首图',
          style: '现代极简商业风',
          rendered_prompt: 'clean studio candle',
        },
        creative_prompt_key: 'taobao_storyboard_adapter',
        stage4_result: null,
        shots: [
          {
            shot_index: 1,
            duration_sec: 3,
            camera_move: '特写',
            visual_prompt: 'candle on marble',
            spoken_line: '回家总觉得少点仪式感？',
            subtitle_text: '居家仪式感',
            image_asset_id: 'asset_a1',
          },
        ],
        input_hash: 'h1',
        generated_at: '2026-12-02T10:03:00Z',
        updated_at: '2026-12-02T10:03:00Z',
      },
      updated_at: '2026-12-02T10:03:00Z',
    })
    const scriptConfirmed = makeProject({
      ...withScript,
      status: 'script_confirmed',
      confirmations: {
        ...withScript.confirmations,
        script: { confirmed: true, confirmed_at: '2026-12-02T10:04:00Z', note: null },
      },
      updated_at: '2026-12-02T10:04:00Z',
    })
    const withTts = makeProject({
      ...scriptConfirmed,
      status: 'tts_ready',
      tts: {
        voice: 'zh-CN-YunjianNeural',
        rate: '+0%',
        mp3_rel_path: 'audio/voiceover.mp3',
        srt_rel_path: 'audio/voiceover.srt',
        mp3_download_url: '/api/video-studio/projects/vs_demo123456/tts/download?kind=mp3',
        srt_download_url: '/api/video-studio/projects/vs_demo123456/tts/download?kind=srt',
        size_bytes: 24576,
        duration_sec: 3.2,
        srt_cues_count: 1,
        srt_preview: ['回家总觉得少点仪式感？'],
        input_hash: 'tts-h1',
        generated_at: '2026-12-02T10:05:00Z',
      },
      updated_at: '2026-12-02T10:05:00Z',
    })
    const withVideo = makeProject({
      ...withTts,
      status: 'video_ready',
      video: {
        rel_path: 'stage7/merged-video.mp4',
        video_url: '/api/video-studio/projects/vs_demo123456/video/download?attachment=0',
        download_url: '/api/video-studio/projects/vs_demo123456/video/download?attachment=1',
        aspect_ratio: '3:4',
        resolution: '1080p',
        include_audio: true,
        meta: {
          duration: 3.2,
          width: 1080,
          height: 1440,
          fps: 30,
          aspect: '3:4',
          vcodec: 'h264',
          acodec: 'aac',
          has_audio: true,
          size_bytes: 512000,
        },
        input_hash: 'vid-h1',
        composed_at: '2026-12-02T10:06:00Z',
      },
      updated_at: '2026-12-02T10:06:00Z',
    })
    const withDraft = makeProject({
      ...withVideo,
      status: 'draft_ready',
      draft: {
        draft_name: 'Taobao_Candle',
        draft_rel_dir: 'drafts/Taobao_Candle',
        zip_rel_path: 'drafts/Taobao_Candle.zip',
        zip_download_url: '/api/video-studio/projects/vs_demo123456/draft/download',
        zip_size_bytes: 61440,
        install_into_editor: false,
        copied_targets: [],
        skipped_targets: [],
        input_hash: 'draft-h1',
        created_at: '2026-12-02T10:07:00Z',
      },
      updated_at: '2026-12-02T10:07:00Z',
    })
    const completed = makeProject({
      ...withDraft,
      status: 'completed',
      confirmations: {
        ...withDraft.confirmations,
        output: {
          confirmed: true,
          confirmed_at: '2026-12-02T10:08:00Z',
          note: null,
          confirm_video: true,
          confirm_draft: true,
        },
      },
      updated_at: '2026-12-02T10:08:00Z',
    })

    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([])
    const createSpy = vi.spyOn(videoStudioApi, 'createProject').mockResolvedValue(baseProj)
    const localAssetSpy = vi.spyOn(videoStudioApi, 'addLocalAsset').mockResolvedValue(withAsset)
    const confirmImgSpy = vi.spyOn(videoStudioApi, 'confirmImages').mockResolvedValue(imgConfirmed)
    const genScriptSpy = vi.spyOn(videoStudioApi, 'generateScript').mockResolvedValue(withScript)
    const updateScriptSpy = vi.spyOn(videoStudioApi, 'updateScript').mockResolvedValue(withScript)
    const confirmScriptSpy = vi.spyOn(videoStudioApi, 'confirmScript').mockResolvedValue(scriptConfirmed)
    const ttsSpy = vi.spyOn(videoStudioApi, 'generateTts').mockResolvedValue(withTts)
    const composeSpy = vi.spyOn(videoStudioApi, 'composeVideo').mockResolvedValue(withVideo)
    const draftSpy = vi.spyOn(videoStudioApi, 'createDraft').mockResolvedValue(withDraft)
    const confirmOutSpy = vi.spyOn(videoStudioApi, 'confirmOutput').mockResolvedValue(completed)

    render(<VideoStudioWorkbench />)

    await screen.findByText('淘宝主图视频工作台')

    // 1. Create project
    fireEvent.change(screen.getByTestId('vs-new-project-title'), {
      target: { value: '轻奢香薰蜡烛' },
    })
    fireEvent.click(screen.getByTestId('vs-create-project-btn'))
    await waitFor(() => expect(createSpy).toHaveBeenCalled())
    await screen.findByTestId('vs-local-path-input')

    // 2. Import local safe asset + confirm images (Gate 1)
    fireEvent.change(screen.getByTestId('vs-local-path-input'), {
      target: { value: 'stores/tb/candle.png' },
    })
    fireEvent.click(screen.getByTestId('vs-add-local-asset-btn'))
    await waitFor(() =>
      expect(localAssetSpy).toHaveBeenCalledWith('vs_demo123456', 'stores/tb/candle.png'),
    )
    expect(screen.getByTestId('vs-compose-video-btn')).toBeDisabled()

    fireEvent.click(screen.getByTestId('vs-confirm-images-btn'))
    await waitFor(() => expect(confirmImgSpy).toHaveBeenCalled())

    // Prompt mode selector exposes the 4 real video/script modes and excludes retired image-sheet prompt
    const modeSelect = screen.getByTestId('vs-prompt-mode-select')
    expect(modeSelect).toHaveTextContent('淘宝分镜与口播适配')
    expect(modeSelect).toHaveTextContent('stage4_unified')
    expect(modeSelect).toHaveTextContent('muse_9image_reverse')
    expect(modeSelect).toHaveTextContent('muse_shot_locked_dialogue')
    expect(modeSelect).not.toHaveTextContent('character_asset_sheet')

    // 3. Generate storyboard script, edit, and confirm script (Gate 2)
    fireEvent.click(screen.getByTestId('vs-generate-script-btn'))
    await waitFor(() => expect(genScriptSpy).toHaveBeenCalled())
    await waitFor(() =>
      expect(screen.getByTestId('vs-voiceover-textarea')).toHaveValue(
        '回家总觉得少点仪式感？点上这杯大豆香薰蜡烛就够了。',
      ),
    )

    fireEvent.change(screen.getByTestId('vs-voiceover-textarea'), {
      target: { value: '编辑后的香薰蜡烛口播文案。' },
    })
    fireEvent.click(screen.getByTestId('vs-save-script-btn'))
    await waitFor(() => expect(updateScriptSpy).toHaveBeenCalled())

    expect(screen.getByTestId('vs-generate-tts-btn')).toBeDisabled()
    fireEvent.click(screen.getByTestId('vs-confirm-script-btn'))
    await waitFor(() => expect(confirmScriptSpy).toHaveBeenCalled())

    // 4. Select voice & generate TTS
    fireEvent.change(screen.getByTestId('vs-tts-voice-select'), {
      target: { value: 'zh-CN-YunjianNeural' },
    })
    fireEvent.click(screen.getByTestId('vs-generate-tts-btn'))
    await waitFor(() =>
      expect(ttsSpy).toHaveBeenCalledWith('vs_demo123456', {
        voice: 'zh-CN-YunjianNeural',
        rate: '+0%',
      }),
    )

    // 5. Compose video & verify ffprobe metadata display
    fireEvent.click(screen.getByTestId('vs-compose-video-btn'))
    await waitFor(() => expect(composeSpy).toHaveBeenCalled())
    expect(await screen.findByText(/1080×1440 \(3:4\)/)).toBeInTheDocument()

    // 6. JianYing draft checkbox defaults OFF; create draft ZIP and confirm output (Gate 3)
    const installCheckbox = screen.getByTestId('vs-install-editor-checkbox') as HTMLInputElement
    expect(installCheckbox.checked).toBe(false)
    fireEvent.change(screen.getByTestId('vs-draft-name-input'), {
      target: { value: 'Taobao_Candle' },
    })
    fireEvent.click(screen.getByTestId('vs-create-draft-btn'))
    await waitFor(() =>
      expect(draftSpy).toHaveBeenCalledWith('vs_demo123456', {
        draft_name: 'Taobao_Candle',
        export_zip: true,
        install_into_editor: false,
        allow_replace: false,
      }),
    )

    const zipLink = await screen.findByTestId('vs-download-draft-zip')
    expect(zipLink).toHaveAttribute(
      'href',
      '/api/video-studio/projects/vs_demo123456/draft/download',
    )

    fireEvent.click(screen.getByTestId('vs-confirm-output-btn'))
    await waitFor(() => expect(confirmOutSpy).toHaveBeenCalled())
    expect(await screen.findByTestId('vs-output-confirm-badge')).toHaveTextContent(
      '最终成片与草稿已确认',
    )
  })

  it('surfaces backend detail.message on gateway errors and supports recovery scan + claim', async () => {
    const interrupted = makeProject({
      status: 'paused_interrupted',
      recovery_info: {
        needs_recovery: true,
        recovered_at: '2026-12-02T10:00:00Z',
        claim_action: 'remote_check_required',
        detail: '存在未认领的远端任务，需先核查再继续',
      },
      assets: [
        {
          asset_id: 'asset_1',
          filename: 'a.png',
          rel_path: 'assets/a.png',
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
    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([interrupted])
    const err = Object.assign(new Error('Request failed (400)'), {
      detail: {
        code: 'MISSING_CREDENTIALS',
        message: '未配置 AI 网关 API Key 凭据，无法生成分镜与口播草稿（已阻断）',
      },
      status: 400,
    })
    vi.spyOn(videoStudioApi, 'generateScript').mockRejectedValue(err)
    const scanSpy = vi.spyOn(videoStudioApi, 'scanRecovery').mockResolvedValue({
      scanned_count: 1,
      recovered_count: 1,
      unfinished_projects: [interrupted],
      actions: [],
    })
    const claimSpy = vi.spyOn(videoStudioApi, 'claimProject').mockResolvedValue(
      makeProject({ ...interrupted, status: 'video_ready', recovery_info: { needs_recovery: false, recovered_at: '2026-12-02T10:09:00Z', claim_action: 'claimed_existing_video', detail: '已认领成片' } }),
    )

    render(<VideoStudioWorkbench />)

    await screen.findByTestId('vs-claim-recovery-btn')
    fireEvent.click(screen.getByTestId('vs-scan-recovery-btn'))
    await waitFor(() => expect(scanSpy).toHaveBeenCalled())

    fireEvent.click(screen.getByTestId('vs-claim-recovery-btn'))
    await waitFor(() => expect(claimSpy).toHaveBeenCalledWith('vs_demo123456'))

    fireEvent.click(screen.getByTestId('vs-generate-script-btn'))
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent(
        '未配置 AI 网关 API Key 凭据，无法生成分镜与口播草稿（已阻断）',
      )
    })
  })

  it('switches to stage4_unified mode and renders reverse_analysis + rewritten_prompt output', async () => {
    const baseProj = makeProject({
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
    const stage4Proj = makeProject({
      ...baseProj,
      prompt_mode: 'stage4_unified',
      creative_prompt_key: 'stage4_unified',
      status: 'script_ready',
      script: {
        model_used: 'auto/gemini-4-hydrogen',
        prompt_mode: 'stage4_unified',
        summary: '3:4 竖版中近景动态展示',
        voiceover_script: '',
        strategy: null,
        preset: null,
        creative_prompt_key: 'stage4_unified',
        stage4_result: {
          reverse_analysis: { structure: { shot_type: '中近景' }, content: { subject: '香薰' } },
          rewritten_prompt: {
            final_prompt_en: 'Vertical 3:4 medium shot in natural daylight.',
            final_prompt_zh: '3:4 竖版中近景自然光展示',
            negative_constraints: ['Avoid static standing'],
          },
        },
        shots: [
          {
            shot_index: 1,
            duration_sec: 3,
            camera_move: '固定机位',
            visual_prompt: 'Vertical 3:4 medium shot in natural daylight.',
            spoken_line: '',
            subtitle_text: '',
            image_asset_id: 'asset_a1',
          },
        ],
        input_hash: 's4',
        generated_at: '2026-12-02T10:03:00Z',
        updated_at: '2026-12-02T10:03:00Z',
      },
      updated_at: '2026-12-02T10:03:00Z',
    })

    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([baseProj])
    const genSpy = vi.spyOn(videoStudioApi, 'generateScript').mockResolvedValue(stage4Proj)

    render(<VideoStudioWorkbench />)

    const modeSelect = await screen.findByTestId('vs-prompt-mode-select')
    fireEvent.change(modeSelect, { target: { value: 'stage4_unified' } })
    fireEvent.click(screen.getByTestId('vs-generate-script-btn'))

    await waitFor(() =>
      expect(genSpy).toHaveBeenCalledWith(
        'vs_demo123456',
        expect.objectContaining({
          prompt_mode: 'stage4_unified',
          creative_prompt_key: 'stage4_unified',
        }),
      ),
    )
    const card = await screen.findByTestId('vs-stage4-result-card')
    expect(card).toHaveTextContent('Vertical 3:4 medium shot in natural daylight.')
    expect(card).toHaveTextContent('3:4 竖版中近景自然光展示')
  })

  it('displays persisted repair_attempts diagnostics and configurable repair_max_rounds', async () => {
    const baseProj = makeProject({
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
    const repairedProj = makeProject({
      ...baseProj,
      status: 'script_ready',
      script: {
        ...baseProj.script,
        model_used: 'auto/gemini-4-hydrogen',
        summary: '修复后分镜概述',
        voiceover_script: '修复后完整口播文案',
        repair_max_rounds: 3,
        repair_rounds_used: 1,
        repair_error_summary: '',
        repair_attempts: [
          {
            attempt: 1,
            round_index: 1,
            kind: 'generate',
            ok: false,
            is_refusal: false,
            issues: [
              {
                code: 'duplicate_id',
                path: '$.shots[1].shot_id',
                message: '重复的 shot_id',
              },
            ],
            duration_ms: 42,
            recorded_at: '2026-12-03T10:00:00Z',
          },
          {
            attempt: 2,
            round_index: 2,
            kind: 'repair',
            ok: true,
            is_refusal: false,
            issues: [],
            duration_ms: 35,
            recorded_at: '2026-12-03T10:00:01Z',
          },
        ],
        shots: [
          {
            shot_id: 'S1',
            shot_index: 1,
            start_sec: 0,
            end_sec: 3,
            duration_sec: 3,
            camera_move: '特写',
            visual_prompt: 'product',
            spoken_line: '修复后完整口播文案',
            subtitle_text: '修复后字幕',
            image_asset_id: 'asset_a1',
          },
        ],
      },
      updated_at: '2026-12-03T10:00:02Z',
    })

    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([baseProj])
    const genSpy = vi.spyOn(videoStudioApi, 'generateScript').mockResolvedValue(repairedProj)

    render(<VideoStudioWorkbench />)

    const roundsSelect = await screen.findByTestId('vs-repair-rounds-select')
    fireEvent.change(roundsSelect, { target: { value: '3' } })
    fireEvent.click(screen.getByTestId('vs-generate-script-btn'))

    await waitFor(() =>
      expect(genSpy).toHaveBeenCalledWith(
        'vs_demo123456',
        expect.objectContaining({ repair_max_rounds: 3 }),
      ),
    )

    const report = await screen.findByTestId('vs-repair-report')
    expect(report).toHaveTextContent('已修复 1/3 轮')
    expect(report).toHaveTextContent('duplicate_id@$.shots[1].shot_id')
    expect(report).toHaveTextContent('修复轮 2')
  })

})
