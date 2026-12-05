import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { StrategyScriptPanel } from '../components/videoStudio/StrategyScriptPanel'
import {
  scriptToolsApi,
  type ScriptChecksResponse,
} from '../components/videoStudio/scriptToolsApi'
import { makeCatalog, makeProject } from './videoStudioFixtures'

afterEach(() => {
  vi.restoreAllMocks()
})

function buildSampleProject() {
  return makeProject({
    assets: [
      {
        asset_id: 'asset_a1',
        filename: 'asset_a1.png',
        rel_path: 'assets/asset_a1.png',
        preview_url: '/a.png',
        source_type: 'upload',
        source_name: 'candle.png',
        width: 800,
        height: 800,
        format: 'png',
        size_bytes: 12000,
        sha256: 'abc',
        created_at: '2026-12-03T10:00:00Z',
      },
    ],
    script: {
      model_used: 'auto/gemini-4-hydrogen',
      prompt_mode: 'taobao_storyboard',
      has_spoken_line: true,
      summary: '轻奢香薰蜡烛居家氛围展示',
      voiceover_script: '回家总觉得少了点氛围？点亮这杯大豆香薰蜡烛。',
      strategy: {
        id: 'combo_06',
        num: 6,
        hook: '缺失钩子',
        pain: '缺失感型',
        solution: '完成收尾型',
        formula: 'Before→过程→After',
        script_pattern: '原貌 → 点亮 → 氛围升级',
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
          shot_id: 'S1',
          shot_index: 1,
          start_sec: 0,
          end_sec: 2.5,
          duration_sec: 2.5,
          camera_move: '特写推近',
          visual_prompt: 'Soy candle unlit on marble tray',
          spoken_line: '回家总觉得少了点氛围？',
          subtitle_text: '居家缺失仪式感',
          image_asset_id: 'asset_a1',
        },
        {
          shot_id: 'S2',
          shot_index: 2,
          start_sec: 2.5,
          end_sec: 6,
          duration_sec: 3.5,
          camera_move: '缓慢环绕',
          visual_prompt: 'Lit soy candle glowing warmly in living room',
          spoken_line: '点亮这杯大豆香薰蜡烛。',
          subtitle_text: '天然大豆蜡 · 持久留香',
          image_asset_id: 'asset_a1',
        },
      ],
      input_hash: 'h1',
      generated_at: '2026-12-03T10:01:00Z',
      updated_at: '2026-12-03T10:01:00Z',
    },
  })
}

describe('StrategyScriptPanel C3 9-point checks & C4 Markdown export', () => {
  it('runs 9-point heuristic checks by default (model review off) and repairs failed items', async () => {
    const project = buildSampleProject()
    const failReport: ScriptChecksResponse = {
      project_id: project.id,
      repaired: false,
      repair_rounds_used: 0,
      issues: [],
      report: {
        ok: false,
        passed_count: 8,
        total_count: 9,
        model_review_used: false,
        summary: '九项自检通过 8/9 项，未通过：产品迁移',
        checks: {
          shotCount: true,
          marketingStructure: true,
          productMigration: false,
          noFabricatedProductInfo: true,
          spokenWindowFit: true,
          visualCompatibility: true,
          naturalSpokenStyle: true,
          voiceContinuity: true,
          shotContinuity: true,
        },
        items: [
          { key: 'shotCount', label: '镜头数量一致', passed: true, reason: '共 2 个镜头', source: 'heuristic', path: '$.shots', rule: 'nine_check:shotCount' },
          { key: 'marketingStructure', label: '营销结构不变', passed: true, reason: '营销结构完整', source: 'heuristic', path: '$.summary', rule: 'nine_check:marketingStructure' },
          { key: 'productMigration', label: '完成产品迁移', passed: false, reason: '缺少卖点「天然大豆蜡」', source: 'heuristic', path: '$.voiceover_script', rule: 'nine_check:productMigration' },
          { key: 'noFabricatedProductInfo', label: '无虚构产品信息', passed: true, reason: '无违禁与虚构信息', source: 'heuristic', path: '$', rule: 'nine_check:noFabricatedProductInfo' },
          { key: 'spokenWindowFit', label: '口播窗口适配', passed: true, reason: '口播适配窗口', source: 'heuristic', path: '$.shots', rule: 'nine_check:spokenWindowFit' },
          { key: 'visualCompatibility', label: '符合当前画面', passed: true, reason: '画面自洽', source: 'heuristic', path: '$.shots', rule: 'nine_check:visualCompatibility' },
          { key: 'naturalSpokenStyle', label: '真人口播风格', passed: true, reason: '口播句式自然', source: 'heuristic', path: '$.voiceover_script', rule: 'nine_check:naturalSpokenStyle' },
          { key: 'voiceContinuity', label: '声音连续', passed: true, reason: '声轨连续一致', source: 'heuristic', path: '$.voiceover_script', rule: 'nine_check:voiceContinuity' },
          { key: 'shotContinuity', label: '镜头间连贯', passed: true, reason: '时间轴连续', source: 'heuristic', path: '$.shots', rule: 'nine_check:shotContinuity' },
        ],
      },
    }
    const repairedProject = buildSampleProject()
    repairedProject.script.voiceover_script = '点亮这款天然大豆蜡香薰蜡烛，持久留香。'

    const checkSpy = vi
      .spyOn(scriptToolsApi, 'runChecks')
      .mockResolvedValueOnce(failReport)
      .mockResolvedValueOnce({
        project_id: project.id,
        repaired: true,
        repair_rounds_used: 1,
        issues: [],
        project: repairedProject,
        report: {
          ...failReport.report,
          ok: true,
          passed_count: 9,
          model_review_used: true,
          summary: '九项自检全部通过（含模型主观复核）',
          checks: { ...failReport.report.checks, productMigration: true },
          items: failReport.report.items.map(it =>
            it.key === 'productMigration'
              ? { ...it, passed: true, reason: '已完成产品迁移' }
              : it.key === 'naturalSpokenStyle'
                ? { ...it, source: 'model', reason: '模型复核：自然真实' }
                : it,
          ),
        },
      })

    render(
      <StrategyScriptPanel
        project={project}
        catalog={makeCatalog()}
        busy={false}
        onRecommendStrategies={async () => []}
        onGenerateScript={async () => undefined}
        onSaveScript={async () => undefined}
        onConfirmScript={async () => undefined}
      />,
    )

    const toggle = screen.getByTestId('vs-model-review-toggle') as HTMLInputElement
    expect(toggle.checked).toBe(false)

    fireEvent.click(screen.getByTestId('vs-run-nine-checks-btn'))
    await waitFor(() =>
      expect(checkSpy).toHaveBeenCalledWith(
        project.id,
        expect.objectContaining({
          enable_model_review: false,
          auto_repair: false,
        }),
      ),
    )

    expect(await screen.findByTestId('vs-nine-checks-summary')).toHaveTextContent('8/9 通过')
    expect(screen.getByTestId('vs-check-item-productMigration')).toHaveTextContent('缺少卖点「天然大豆蜡」')

    // Enable optional model review and trigger repair
    fireEvent.click(toggle)
    expect(toggle.checked).toBe(true)

    fireEvent.click(screen.getByTestId('vs-repair-nine-checks-btn'))
    await waitFor(() =>
      expect(checkSpy).toHaveBeenLastCalledWith(
        project.id,
        expect.objectContaining({
          enable_model_review: true,
          auto_repair: true,
        }),
      ),
    )
    expect(await screen.findByTestId('vs-nine-checks-summary')).toHaveTextContent('9/9 通过')
    expect(screen.getByTestId('vs-voiceover-textarea')).toHaveValue(
      '点亮这款天然大豆蜡香薰蜡烛，持久留香。',
    )
  })

  it('copies and downloads 19-col visual + 15-col audio dual-table Markdown via Blob', async () => {
    const project = buildSampleProject()
    const dualMd =
      '# 产品迁移后镜头画面表\n\n| 镜头编号 | 开始时间 |\n| --- | --- |\n| S1 | 00:00.000 |\n\n---\n\n# 产品迁移后语音对白表\n\n| 镜头编号 | 改写后英文口播 |\n| --- | --- |\n| S1 | 无 |\n'

    const exportSpy = vi.spyOn(scriptToolsApi, 'exportMarkdown').mockResolvedValue({
      project_id: project.id,
      filename: `${project.id}-storyboard-script.md`,
      markdown: dualMd,
      shot_columns: [],
      audio_columns: [],
      shot_rows: [],
      audio_rows: [],
    })

    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    })

    const createdUrls: string[] = []
    const revokedUrls: string[] = []
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      const u = 'blob:mock-md-url'
      createdUrls.push(u)
      return u
    })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(u => {
      revokedUrls.push(u)
    })
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => undefined)

    render(
      <StrategyScriptPanel
        project={project}
        catalog={makeCatalog()}
        busy={false}
        onRecommendStrategies={async () => []}
        onGenerateScript={async () => undefined}
        onSaveScript={async () => undefined}
        onConfirmScript={async () => undefined}
      />,
    )

    fireEvent.click(screen.getByTestId('vs-copy-markdown-btn'))
    await waitFor(() => expect(exportSpy).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(dualMd))
    expect(await screen.findByTestId('vs-checks-status')).toHaveTextContent('已复制')

    fireEvent.click(screen.getByTestId('vs-download-markdown-btn'))
    await waitFor(() => expect(createdUrls).toEqual(['blob:mock-md-url']))
    expect(clickSpy).toHaveBeenCalledTimes(1)
    expect(revokedUrls).toEqual(['blob:mock-md-url'])

    // Unsaved local edit falls back to full 19+15 dual-table generator with edited text
    fireEvent.change(screen.getByTestId('vs-voiceover-textarea'), {
      target: { value: '现场手改后的香薰蜡烛口播文案。' },
    })
    fireEvent.click(screen.getByTestId('vs-preview-markdown-btn'))
    const preview = await screen.findByTestId('vs-markdown-preview')
    expect(preview).toHaveTextContent('# 产品迁移后镜头画面表')
    expect(preview).toHaveTextContent('# 产品迁移后语音对白表')
    expect(preview).toHaveTextContent('镜头编号 | 开始时间 | 结束时间 | 持续时间')
    expect(preview).toHaveTextContent('镜头编号 | 改写后英文口播 | 中文翻译 | 声音类型')
  })
})
