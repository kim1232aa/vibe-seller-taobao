import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { videoStudioApi } from '../videoStudioApi'
import { VideoStudioWorkbench } from '../views/VideoStudioWorkbench'
import { makeCatalog, makeProject } from './videoStudioFixtures'

afterEach(() => vi.restoreAllMocks())

describe('VideoStudioWorkbench second-batch capabilities', () => {
  it('renders clear slideshow-vs-I2V distinction and drives character board, nine-grid & stage6 export', async () => {
    const base = makeProject({
      assets: [
        {
          asset_id: 'asset_a1',
          filename: 'asset_a1.png',
          rel_path: 'assets/asset_a1.png',
          preview_url: '/a.png',
          source_type: 'upload',
          source_name: 'widget-006.png',
          width: 800,
          height: 800,
          format: 'png',
          size_bytes: 10000,
          sha256: 'abc',
          created_at: '',
        },
      ],
      script: {
        model_used: 'auto/gemini-4-hydrogen',
        prompt_mode: 'taobao_storyboard',
        has_spoken_line: true,
        summary: '便携桌面收纳盒',
        voiceover_script: '桌面不再杂乱，三秒整洁。',
        strategy: null,
        preset: null,
        creative_prompt_key: 'taobao_storyboard_adapter',
        shots: [
          {
            shot_id: 'S1',
            shot_index: 1,
            start_sec: 0,
            end_sec: 3,
            duration_sec: 3,
            camera_move: '特写',
            visual_prompt: 'Hand opening organizer lid',
            spoken_line: '桌面不再杂乱，三秒整洁。',
            subtitle_text: '三秒整洁',
            image_asset_id: 'asset_a1',
          },
        ],
        input_hash: 'h1',
        generated_at: null,
        updated_at: null,
      },
    })

    const withDiscovered = makeProject({
      ...base,
      characters: {
        discovery_notes: '已归并 1 名虚拟展示达人',
        discovery_model: null,
        discovered_at: '2026-12-03T10:01:00Z',
        characters: [
          {
            char_id: 'char_1',
            name: '角色1·主出镜达人',
            gender: 'female',
            ethnicity: 'asian',
            age_range: '25-32岁',
            role_type: '主出镜达人',
            description: '虚拟合成成年女性，日常浅色上衣。',
            prompt_preview: '9:16 竖版双层红色菱形网格',
            source_origin: 'none',
            sheet_rel_path: null,
            sheet_url: null,
            sheet_download_url: null,
            model_used: null,
            width: 0,
            height: 0,
            size_bytes: 0,
            enabled: true,
            updated_at: '',
          },
        ],
      },
      updated_at: '2026-12-03T10:01:00Z',
    })

    const withCharSheet = makeProject({
      ...withDiscovered,
      characters: {
        ...withDiscovered.characters!,
        characters: [
          {
            ...withDiscovered.characters!.characters[0],
            source_origin: 'synthetic_ai',
            sheet_rel_path: 'characters/char_1_sheet.png',
            sheet_url: '/api/video-studio/projects/vs_demo123456/characters/char_1/image',
            sheet_download_url: '/api/video-studio/projects/vs_demo123456/characters/char_1/image?attachment=1',
            model_used: 'gptfree-pool/gpt-image-2.6',
            width: 540,
            height: 960,
            size_bytes: 20480,
          },
        ],
      },
      updated_at: '2026-12-03T10:02:00Z',
    })

    const withGridPrompt = makeProject({
      ...withCharSheet,
      grid: {
        requirements: '保持材质一致',
        prompt: '3x3 九宫格：第 1 格 手部打开盒盖',
        aspect_ratio: '3:4',
        model_used: null,
        generation_mode: 'none',
        image_rel_path: null,
        image_url: null,
        download_url: null,
        width: 0,
        height: 0,
        size_bytes: 0,
        shot_count: 1,
        source_asset_ids: ['asset_a1'],
        include_characters: true,
        updated_at: '2026-12-03T10:03:00Z',
        generated_at: null,
      },
      updated_at: '2026-12-03T10:03:00Z',
    })

    const withGridImage = makeProject({
      ...withGridPrompt,
      grid: {
        ...withGridPrompt.grid!,
        generation_mode: 'local_collage',
        model_used: 'local_pillow_3x3',
        image_rel_path: 'stage4/grid/grid-frame.png',
        image_url: '/api/video-studio/projects/vs_demo123456/stage4/grid/image',
        download_url: '/api/video-studio/projects/vs_demo123456/stage4/grid/image?attachment=1',
        width: 720,
        height: 960,
        size_bytes: 32768,
        generated_at: '2026-12-03T10:04:00Z',
      },
      updated_at: '2026-12-03T10:04:00Z',
    })

    const withStage6 = makeProject({
      ...withGridImage,
      stage6_template: {
        target_model: 'seedance-2.5',
        render_mode_note: '本机 Stage 7 默认产出 FFmpeg 图片轮播式短视频；本模板用于交付剪辑师或外部 I2V 工具。',
        constraints: ['UGC 真实感来自看镜头说话', '禁止烧录字幕'],
        ten_section_prompt: '[1. Project & Format Lock]\n...',
        shot_prompts: [
          {
            shot_id: 'S1',
            shot_index: 1,
            start_sec: 0,
            end_sec: 3,
            duration_sec: 3,
            prompt_en: '[seedance-2.5] 3:4 medium shot opening organizer',
            ref_order: '#01(九宫格) + #02(商品图)',
            lip_sync: '口型同步配音',
          },
        ],
        checklist_columns: ['镜头编号', '开始时间', '禁止项与品控校对'],
        checklist_rows: [
          { 镜头编号: 'S1', 开始时间: '00:00.000', 禁止项与品控校对: '禁止烧录字幕' },
        ],
        checklist_markdown: '| 镜头编号 |\n| --- |\n| S1 |\n',
        reference_order: [
          {
            order: 1,
            group: 'grid',
            group_label: '九宫格综合参考帧',
            label: '3×3 参考帧',
            rel_path: 'stage4/grid/grid-frame.png',
            archive_path: '01_grid_reference/01_grid-frame.png',
            exists: true,
          },
        ],
        markdown_rel_path: 'stage6/stage6-editor-template.md',
        markdown_download_url: '/api/video-studio/projects/vs_demo123456/stage6/export?format=markdown',
        pack_zip_rel_path: 'stage6/stage6-editor-pack.zip',
        pack_zip_download_url: '/api/video-studio/projects/vs_demo123456/stage6/pack',
        pack_zip_size_bytes: 40960,
        model_used: null,
        generated_at: '2026-12-03T10:05:00Z',
        updated_at: '2026-12-03T10:05:00Z',
      },
      updated_at: '2026-12-03T10:05:00Z',
    })

    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([base])
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue(null)
    vi.spyOn(videoStudioApi, 'getWritebackStatus').mockRejectedValue(new Error('skip'))

    const discSpy = vi
      .spyOn(videoStudioApi, 'discoverCharacters')
      .mockResolvedValue(withDiscovered)
    const autoCharSpy = vi
      .spyOn(videoStudioApi, 'autoCompleteCharacterSheet')
      .mockResolvedValue(withCharSheet)
    const buildGridSpy = vi
      .spyOn(videoStudioApi, 'buildGridPrompt')
      .mockResolvedValue(withGridPrompt)
    const saveGridSpy = vi
      .spyOn(videoStudioApi, 'saveGridPrompt')
      .mockResolvedValue(withGridPrompt)
    const genGridSpy = vi
      .spyOn(videoStudioApi, 'generateGridImage')
      .mockResolvedValue(withGridImage)
    const genS6Spy = vi
      .spyOn(videoStudioApi, 'generateStage6Template')
      .mockResolvedValue(withStage6)
    const exportS6Spy = vi
      .spyOn(videoStudioApi, 'exportStage6Markdown')
      .mockResolvedValue({
        project_id: base.id,
        filename: `${base.id}-stage6-editor-template.md`,
        markdown: '# Stage 6 剪辑师模板\n',
        template: withStage6.stage6_template!,
      })

    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })

    render(<VideoStudioWorkbench />)

    expect(await screen.findByTestId('vs-render-mode-banner')).toHaveTextContent(
      '图片轮播式短视频',
    )
    expect(screen.getByTestId('vs-render-mode-distinction')).toHaveTextContent(
      '非云端 AI 图生视频',
    )
    expect(screen.getByTestId('vs-character-compliance-note')).toHaveTextContent(
      '自有授权角色参考或 AI 合成虚拟角色资料板',
    )

    // Character discovery & 9:16 synthetic sheet
    fireEvent.click(screen.getByTestId('vs-discover-chars-local-btn'))
    await waitFor(() => expect(discSpy).toHaveBeenCalledWith(base.id, { use_ai: false }))
    expect(await screen.findByTestId('vs-char-card-char_1')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('vs-char-autocomplete-btn-char_1'))
    await waitFor(() => expect(autoCharSpy).toHaveBeenCalledTimes(1))

    // Nine-grid prompt build, edit save & local collage generation
    fireEvent.click(screen.getByTestId('vs-grid-build-prompt-btn'))
    await waitFor(() => expect(buildGridSpy).toHaveBeenCalledTimes(1))

    fireEvent.change(screen.getByTestId('vs-grid-requirements-input'), {
      target: { value: '保持纯白背景与产品颜色一致' },
    })
    fireEvent.click(screen.getByTestId('vs-grid-save-prompt-btn'))
    await waitFor(() =>
      expect(saveGridSpy).toHaveBeenCalledWith(
        base.id,
        expect.objectContaining({ requirements: '保持纯白背景与产品颜色一致' }),
      ),
    )

    fireEvent.click(screen.getByTestId('vs-grid-gen-local-btn'))
    await waitFor(() =>
      expect(genGridSpy).toHaveBeenCalledWith(
        base.id,
        expect.objectContaining({ mode: 'local_collage' }),
      ),
    )
    expect(await screen.findByTestId('vs-grid-preview-img')).toBeInTheDocument()

    // Stage 6 template generation, copy & 20-col checklist preview
    fireEvent.click(screen.getByTestId('vs-stage6-generate-btn'))
    await waitFor(() => expect(genS6Spy).toHaveBeenCalledTimes(1))
    expect(await screen.findByTestId('vs-stage6-download-zip-btn')).toHaveAttribute(
      'href',
      '/api/video-studio/projects/vs_demo123456/stage6/pack',
    )

    fireEvent.click(screen.getByTestId('vs-stage6-tab-checklist'))
    expect(screen.getByText('禁止项与品控校对')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('vs-stage6-copy-btn'))
    await waitFor(() => expect(exportS6Spy).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith('# Stage 6 剪辑师模板\n'),
    )
  })

  it('supports batch reuse-last-assets lock badge, stop-after-stage6, character uploads & retry-failed', async () => {
    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue({
      ...makeCatalog(),
      batch_max_concurrency: 5,
    })
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([])
    vi.spyOn(videoStudioApi, 'getBatchCurrent').mockResolvedValue({
      id: 'batch_99887766',
      status: 'failed',
      output_dir: '/tmp/out',
      model: 'seedance-2.5',
      stop_requested: false,
      ratio: '3:4',
      duration: '10',
      concurrency: 2,
      stop_after_stage6: true,
      created_at: '2026-12-03T10:00:00Z',
      updated_at: '2026-12-03T10:01:00Z',
      current: -1,
      items: [
        {
          url: 'https://item.taobao.com/item.htm?id=100000000001',
          project_id: 'vs_ok00000001',
          status: 'done',
          step: 'stage6',
          label: '阶段 6 · 出片模板',
          note: '已止步阶段 6',
          file: '/tmp/out/vs_ok00000001_stage6_pack.zip',
        },
        {
          url: 'https://item.taobao.com/item.htm?id=100000000002',
          project_id: 'vs_fail000002',
          status: 'failed',
          step: 'stage3',
          label: '阶段 3 · 改写',
          note: '网关超时',
          file: '',
        },
      ],
    })

    const lastSpy = vi.spyOn(videoStudioApi, 'getBatchLastAssets').mockResolvedValue({
      available: true,
      source_job_id: 'batch_99887766',
      images: [
        {
          file: 'batch_p1.png',
          original_name: 'widget-006.png',
          mime_type: 'image/png',
          size_bytes: 1200,
        },
      ],
      female_characters: [
        {
          file: 'batch_f1.png',
          original_name: 'female_ref.png',
          mime_type: 'image/png',
          size_bytes: 900,
        },
      ],
      male_characters: [],
      missing_files: [],
      output_dir: '/tmp/out',
      model: 'seedance-2.5',
      ratio: '3:4',
      duration: '10',
      concurrency: 2,
      product_name: 'acme 测试款',
      selling_points: ['轻便'],
      pain_points: [],
      style: '现代极简商业风',
      strategy_id: 'auto',
      preset_slot_id: 'main_01',
      prompt_mode: 'taobao_storyboard',
      has_spoken_line: true,
      script_model: null,
      voice: 'zh-CN-XiaoxiaoNeural',
      rate: '+0%',
      resolution: '720p',
      fps: 30,
      include_audio: true,
      export_draft: true,
      stop_after_stage6: true,
      reference_video_path: '',
    })

    const retrySpy = vi.spyOn(videoStudioApi, 'retryBatchFailed').mockResolvedValue({
      id: 'batch_99887766',
      status: 'running',
      output_dir: '/tmp/out',
      model: 'seedance-2.5',
      stop_requested: false,
      ratio: '3:4',
      duration: '10',
      concurrency: 2,
      stop_after_stage6: true,
      created_at: '2026-12-03T10:00:00Z',
      updated_at: '2026-12-03T10:02:00Z',
      current: 1,
      items: [],
    })

    render(<VideoStudioWorkbench />)
    fireEvent.click(await screen.findByTestId('vs-batch-toggle-btn'))

    // Multi-tab creation + reuse last assets lock badge
    fireEvent.click(screen.getByTestId('vs-batch-add-tab-btn'))
    expect(screen.getByText('配单 #2')).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('vs-batch-reuse-last-btn'))
    await waitFor(() => expect(lastSpy).toHaveBeenCalledTimes(1))
    expect(
      await screen.findByTestId('vs-batch-assets-locked-badge'),
    ).toHaveTextContent('1 商品图 · 1 女角 · 0 男角')

    // Concurrency selector honors catalog.batch_max_concurrency (5)
    expect(screen.getByTestId('vs-batch-concurrency-select')).toHaveTextContent(
      '5 并发',
    )

    // Retry all failed
    fireEvent.click(screen.getByTestId('vs-batch-retry-failed-btn'))
    await waitFor(() => expect(retrySpy).toHaveBeenCalledWith(undefined))
  })
})
