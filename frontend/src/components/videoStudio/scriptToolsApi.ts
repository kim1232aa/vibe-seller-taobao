import { api } from '../../api'
import type { StoryboardShot, VideoProject } from '../../videoStudioTypes'

export const STAGE2_CHECK_KEYS = [
  'shotCount',
  'marketingStructure',
  'productMigration',
  'noFabricatedProductInfo',
  'spokenWindowFit',
  'visualCompatibility',
  'naturalSpokenStyle',
  'voiceContinuity',
  'shotContinuity',
] as const

export type Stage2CheckKey = (typeof STAGE2_CHECK_KEYS)[number]

export const STAGE2_CHECK_LABELS: Record<Stage2CheckKey, string> = {
  shotCount: '镜头数量一致',
  marketingStructure: '营销结构不变',
  productMigration: '完成产品迁移',
  noFabricatedProductInfo: '无虚构产品信息',
  spokenWindowFit: '口播窗口适配',
  visualCompatibility: '符合当前画面',
  naturalSpokenStyle: '真人口播风格',
  voiceContinuity: '声音连续',
  shotContinuity: '镜头间连贯',
}

export function normalizeStage2Checks(
  checks: Record<string, boolean | undefined> = {},
): Record<Stage2CheckKey, boolean> {
  return {
    shotCount: Boolean(checks.shotCount ?? checks.guCount),
    marketingStructure: Boolean(checks.marketingStructure),
    productMigration: Boolean(checks.productMigration),
    noFabricatedProductInfo: Boolean(checks.noFabricatedProductInfo),
    spokenWindowFit: Boolean(checks.spokenWindowFit),
    visualCompatibility: Boolean(checks.visualCompatibility),
    naturalSpokenStyle: Boolean(checks.naturalSpokenStyle),
    voiceContinuity: Boolean(checks.voiceContinuity),
    shotContinuity: Boolean(checks.shotContinuity ?? checks.crossGuContinuity),
  }
}

export interface ScriptNineCheckItem {
  key: Stage2CheckKey
  label: string
  passed: boolean
  reason: string
  source: 'heuristic' | 'model' | string
  path: string
  rule: string
}

export interface ScriptNineChecksReport {
  ok: boolean
  checks: Record<Stage2CheckKey, boolean>
  items: ScriptNineCheckItem[]
  passed_count: number
  total_count: number
  model_review_used: boolean
  model_review_error?: string | null
  summary: string
}

export interface ScriptChecksResponse {
  project_id: string
  report: ScriptNineChecksReport
  issues: Array<{
    code: string
    path: string
    message: string
    expected?: string | null
    actual?: string | null
    rule?: string | null
  }>
  repaired: boolean
  repair_rounds_used: number
  project?: VideoProject | null
}

export interface ScriptExportPayload {
  project_id: string
  filename: string
  markdown: string
  shot_columns: string[]
  audio_columns: string[]
  shot_rows: Array<Record<string, string>>
  audio_rows: Array<Record<string, string>>
}

export const VISUAL_COLUMNS_19 = [
  '镜头编号',
  '开始时间',
  '结束时间',
  '持续时间',
  '来源镜头',
  '原镜头功能',
  '改写后镜头功能',
  '场景与环境',
  '人物',
  '改写后动作',
  '产品状态',
  '情绪变化',
  '景别与角度',
  '运镜',
  '画面构图',
  '光线与色彩',
  '转场方式',
  '前后衔接',
  '改写说明',
] as const

export const AUDIO_COLUMNS_15 = [
  '镜头编号',
  '改写后英文口播',
  '中文翻译',
  '声音类型',
  '谁说话',
  '声音身份',
  '画内画外',
  '是否需要口型',
  '是否口型同步',
  '声音营销功能',
  '情绪',
  '强度',
  '语速',
  '停顿和重音',
  '声音连续关系',
] as const

const ROOT = '/api/video-studio'

export const scriptToolsApi = {
  runChecks: (
    projectId: string,
    body: {
      enable_model_review?: boolean
      model?: string
      auto_repair?: boolean
      repair_max_rounds?: number
      expected_shot_count?: number
      summary?: string
      voiceover_script?: string
      shots?: StoryboardShot[]
    },
  ): Promise<ScriptChecksResponse> =>
    api.post(`${ROOT}/projects/${encodeURIComponent(projectId)}/script/checks`, body),

  exportMarkdown: (projectId: string): Promise<ScriptExportPayload> =>
    api.get(`${ROOT}/projects/${encodeURIComponent(projectId)}/script/export`),
}

export function downloadText(
  filename: string,
  content: string,
  type = 'text/markdown;charset=utf-8',
): void {
  const blob = new Blob([content], { type })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

function cellValue(val: unknown): string {
  const text = String(val ?? '').trim()
  return text || '无'
}

function markdownCell(val: unknown): string {
  return cellValue(val)
    .replaceAll('\\', '\\\\')
    .replaceAll('|', '\\|')
    .replace(/\r\n|\r|\n/g, '<br>')
}

function formatMmSsMs(secInput: number): string {
  const safe = Number.isFinite(secInput) && secInput >= 0 ? secInput : 0
  const totalMs = Math.round(safe * 1000)
  const mins = Math.floor(totalMs / 60000)
  const rem = totalMs % 60000
  const secs = Math.floor(rem / 1000)
  const ms = rem % 1000
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}.${String(ms).padStart(3, '0')}`
}

export function buildDualTrackMarkdown(
  project: VideoProject,
  draft: { summary: string; voiceover_script: string; shots: StoryboardShot[] },
): string {
  const hasSpoken =
    (project.has_spoken_line ?? true) && (project.script.has_spoken_line ?? true)
  const effectiveShots: StoryboardShot[] =
    draft.shots.length > 0
      ? draft.shots
      : [
          {
            shot_id: 'S1',
            shot_index: 1,
            start_sec: 0,
            end_sec: 3,
            duration_sec: 3,
            camera_move: '固定机位',
            visual_prompt: draft.summary.trim() || '商品展示画面',
            spoken_line: draft.voiceover_script.trim(),
            subtitle_text: draft.summary.trim(),
            image_asset_id: project.assets[0]?.asset_id ?? null,
          },
        ]

  let cursor = 0
  const shotRows: Array<Record<string, string>> = []
  const audioRows: Array<Record<string, string>> = []
  const total = effectiveShots.length

  effectiveShots.forEach((sh, idx) => {
    const dur = Math.max(0.5, Number(sh.duration_sec || 3))
    let start = Number(sh.start_sec)
    let end = Number(sh.end_sec)
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || (idx > 0 && start < cursor - 1e-6)) {
      start = cursor
      end = start + dur
    }
    cursor = end

    const shotId = (sh.shot_id || '').trim() || `S${sh.shot_index || idx + 1}`
    const nextShot = effectiveShots[idx + 1]
    const nextId = nextShot
      ? (nextShot.shot_id || '').trim() || `S${nextShot.shot_index || idx + 2}`
      : ''
    const defaultFunc =
      idx === 0 ? '开场吸引' : idx === total - 1 ? '收尾促单' : '卖点演示'
    const shotFunc = sh.subtitle_text?.trim() || defaultFunc

    shotRows.push({
      镜头编号: shotId,
      开始时间: formatMmSsMs(start),
      结束时间: formatMmSsMs(end),
      持续时间: formatMmSsMs(end - start),
      来源镜头: shotId,
      原镜头功能:
        idx === 0 && project.script.strategy?.hook
          ? project.script.strategy.hook
          : defaultFunc,
      改写后镜头功能: shotFunc,
      场景与环境: project.script.preset?.style || project.style || '商品展示场景',
      人物: hasSpoken ? '出镜手部/人物' : '无',
      改写后动作: cellValue(sh.visual_prompt),
      产品状态: sh.image_asset_id
        ? `关联素材 ${sh.image_asset_id}`
        : '目标商品主图展示',
      情绪变化:
        idx === 0 && project.script.strategy?.pain
          ? project.script.strategy.pain
          : '自然推进',
      景别与角度: cellValue(sh.camera_move),
      运镜: cellValue(sh.camera_move || '固定机位'),
      画面构图: '无',
      光线与色彩: '无',
      转场方式: idx + 1 < total ? '硬切' : '结束',
      前后衔接: nextId ? `衔接 ${nextId}` : '全片收尾',
      改写说明: cellValue(sh.subtitle_text || draft.summary),
    })

    const rawLine = hasSpoken
      ? (sh.spoken_line || '').trim() || (total === 1 ? draft.voiceover_script.trim() : '')
      : ''
    const isCjk = /[\u4e00-\u9fff]/.test(rawLine)
    const voEn = rawLine && !isCjk ? rawLine : '无'
    const voZh = rawLine && isCjk ? rawLine : '无'
    const voiced = voEn !== '无' || voZh !== '无'

    audioRows.push({
      镜头编号: shotId,
      改写后英文口播: voEn,
      中文翻译: voZh,
      声音类型: voiced ? '配音口播' : '无台词仅环境声',
      谁说话: voiced ? '旁白' : '无',
      声音身份: voiced ? 'Voice_A' : '无',
      画内画外: voiced ? '画外' : '无',
      是否需要口型: '否',
      是否口型同步: '否',
      声音营销功能: voiced ? shotFunc : '无',
      情绪: voiced ? '自然' : '无',
      强度: voiced ? '6' : '无',
      语速: voiced ? '中' : '无',
      停顿和重音: '无',
      声音连续关系: voiced ? (idx === 0 ? '起句引入' : '承接上句') : '无',
    })
  })

  const lines = [
    '# 产品迁移后镜头画面表',
    '',
    `| ${VISUAL_COLUMNS_19.map(markdownCell).join(' | ')} |`,
    `| ${VISUAL_COLUMNS_19.map(() => '---').join(' | ')} |`,
  ]
  for (const row of shotRows) {
    lines.push(`| ${VISUAL_COLUMNS_19.map(c => markdownCell(row[c])).join(' | ')} |`)
  }
  lines.push(
    '',
    '---',
    '',
    '# 产品迁移后语音对白表',
    '',
    `| ${AUDIO_COLUMNS_15.map(markdownCell).join(' | ')} |`,
    `| ${AUDIO_COLUMNS_15.map(() => '---').join(' | ')} |`,
  )
  for (const row of audioRows) {
    lines.push(`| ${AUDIO_COLUMNS_15.map(c => markdownCell(row[c])).join(' | ')} |`)
  }
  return `${lines.join('\n')}\n`
}
