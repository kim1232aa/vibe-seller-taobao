/**
 * Reusable reference-image usage labels & similarity control prompt builder.
 * Mirrors `app/free_studio/reference_control.py` and `image/page.tsx:291-345`.
 * Pure functions only — safe for Free Studio, Main Image Workbench, and Buyer Show.
 */

export type ReferenceImageUsage =
  | 'general'
  | 'person'
  | 'style'
  | 'pose'
  | 'composition'
  | 'product'

export type ReferenceStrengths = {
  person: number
  style: number
  pose: number
  composition: number
  product: number
  general: number
}

export type ReferenceImageDescriptor = {
  name?: string
  usage?: ReferenceImageUsage | string
}

export const REFERENCE_USAGE_OPTIONS: ReadonlyArray<{
  value: ReferenceImageUsage
  label: string
  shortLabel: string
}> = [
  { value: 'general', label: '通用参考', shortLabel: '通用' },
  { value: 'person', label: '人物参考', shortLabel: '人物' },
  { value: 'style', label: '风格参考', shortLabel: '风格' },
  { value: 'pose', label: '姿势参考', shortLabel: '姿势' },
  { value: 'composition', label: '构图参考', shortLabel: '构图' },
  { value: 'product', label: '产品参考', shortLabel: '产品' },
]

export const REFERENCE_STRENGTH_OPTIONS: ReadonlyArray<{
  key: keyof ReferenceStrengths
  label: string
  usage: ReferenceImageUsage
}> = [
  { key: 'person', label: '人物相似度', usage: 'person' },
  { key: 'style', label: '风格相似度', usage: 'style' },
  { key: 'pose', label: '姿势相似度', usage: 'pose' },
  { key: 'composition', label: '构图相似度', usage: 'composition' },
  { key: 'product', label: '产品一致性', usage: 'product' },
  { key: 'general', label: '通用参考度', usage: 'general' },
]

export const DEFAULT_REFERENCE_STRENGTHS: ReferenceStrengths = {
  person: 82,
  style: 62,
  pose: 62,
  composition: 58,
  product: 88,
  general: 80,
}

export function normalizeReferenceUsage(value: unknown): ReferenceImageUsage {
  if (typeof value === 'string') {
    const cleaned = value.trim().toLowerCase()
    if (
      cleaned === 'general' ||
      cleaned === 'person' ||
      cleaned === 'style' ||
      cleaned === 'pose' ||
      cleaned === 'composition' ||
      cleaned === 'product'
    ) {
      return cleaned
    }
  }
  return 'general'
}

export function getReferenceUsageLabel(usage: ReferenceImageUsage | string | undefined): string {
  const norm = normalizeReferenceUsage(usage)
  return REFERENCE_USAGE_OPTIONS.find(opt => opt.value === norm)?.label ?? '通用参考'
}

export function getReferenceUsageShortLabel(usage: ReferenceImageUsage | string | undefined): string {
  const norm = normalizeReferenceUsage(usage)
  return REFERENCE_USAGE_OPTIONS.find(opt => opt.value === norm)?.shortLabel ?? '通用'
}

function clampStrength(value: unknown, fallback: number): number {
  if (typeof value === 'boolean' || value === null || value === undefined) {
    return fallback
  }
  const num = Number(value)
  if (!Number.isFinite(num)) {
    return fallback
  }
  return Math.max(0, Math.min(100, Math.round(num)))
}

export function normalizeReferenceStrengths(value: unknown): ReferenceStrengths {
  const source =
    value && typeof value === 'object' ? (value as Partial<Record<keyof ReferenceStrengths, unknown>>) : {}
  return {
    person: clampStrength(source.person, DEFAULT_REFERENCE_STRENGTHS.person),
    style: clampStrength(source.style, DEFAULT_REFERENCE_STRENGTHS.style),
    pose: clampStrength(source.pose, DEFAULT_REFERENCE_STRENGTHS.pose),
    composition: clampStrength(source.composition, DEFAULT_REFERENCE_STRENGTHS.composition),
    product: clampStrength(source.product, DEFAULT_REFERENCE_STRENGTHS.product),
    general: clampStrength(source.general, DEFAULT_REFERENCE_STRENGTHS.general),
  }
}

export function getReferenceStrengthTone(value: number): string {
  const score = clampStrength(value, 0)
  if (score >= 80) return '强一致，尽量贴近参考图'
  if (score >= 55) return '中等参考，保留主要特征'
  if (score >= 25) return '轻度参考，只取关键方向'
  return '弱参考，优先服从文字描述'
}

export function buildReferenceInstruction(
  images: ReadonlyArray<ReferenceImageDescriptor>,
  strengths?: Partial<ReferenceStrengths>,
): string {
  if (images.length === 0) {
    return ''
  }

  const norm = normalizeReferenceStrengths(strengths)
  const usageLines = images.map((image, index) => {
    const label = getReferenceUsageLabel(image.usage)
    const cleanName = (image.name || '').trim()
    const fileLabel = cleanName ? `（${cleanName}）` : ''
    return `${index + 1}. ${label}${fileLabel}`
  })

  return [
    '[参考图控制]',
    '用户上传了多张参考图，请按每张图片标注的用途分别参考，不要把不同用途混在一起。',
    '如果只有一张通用参考图，默认把它当作主图/原图来编辑：除非用户文字明确要求改变，否则必须保持原图的主体、场景、构图、透视、景别、日夜时间、光线方向、整体配色、材质质感、可见文字/标识和关键细节一致。',
    '当用户要求生成同款、扩展、主图或详情页时，优先复用参考图的真实外观和视觉身份；不要擅自把白天改成夜景、把浅色调改成暗色调、把品牌色改成其它色系，或额外添加与参考图冲突的戏剧化氛围。',
    ...usageLines,
    `[人物一致性] ${norm.person}/100，${getReferenceStrengthTone(norm.person)}。如有人物参考，请保持同一人物的脸型、五官比例、发型、发色、服装款式与整体气质一致；只在用户明确要求时调整表情、光线和姿态。`,
    `[风格相似度] ${norm.style}/100，${getReferenceStrengthTone(norm.style)}。如有风格参考，请借鉴画风、质感、配色、镜头语言和后期氛围；如果参考图本身是主图/原图，必须保留原本的色彩倾向、明暗关系和时间氛围。`,
    `[姿势相似度] ${norm.pose}/100，${getReferenceStrengthTone(norm.pose)}。如有姿势参考，请优先保持身体姿态、手势、视线方向和动作节奏。`,
    `[构图相似度] ${norm.composition}/100，${getReferenceStrengthTone(norm.composition)}。如有构图参考，请保持主体位置、景别、透视关系、留白和画面重心。`,
    `[产品一致性] ${norm.product}/100，${getReferenceStrengthTone(norm.product)}。如有产品参考，请保持产品外观、形状、结构、材质、颜色、标识、包装和关键细节不变；可以只更换背景、场景、灯光和拍摄角度。`,
    `[通用参考度] ${norm.general}/100，${getReferenceStrengthTone(norm.general)}。如有通用参考，请保留主体、场景、光线、配色与关键细节，按该相似度在忠实原图与响应文字描述之间取得平衡。`,
  ].join('\n')
}

export function injectReferenceInstruction(
  prompt: string,
  images: ReadonlyArray<ReferenceImageDescriptor>,
  strengths?: Partial<ReferenceStrengths>,
): string {
  const cleanPrompt = (prompt || '').trim()
  const instruction = buildReferenceInstruction(images, strengths)
  if (!instruction) return cleanPrompt
  if (!cleanPrompt) return instruction
  return `${instruction}\n\n${cleanPrompt}`
}
