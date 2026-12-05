import type { MaterialPreset } from '../../materialCenterApi'

export type PresetKindFilter = 'all' | 'main' | 'detail' | 'sku'

export interface TemplateVariableHint {
  name: string
  i18nKey: string
  defaultLabel: string
}

export const TEMPLATE_VARIABLE_HINTS: TemplateVariableHint[] = [
  { name: '{prod_name}', i18nKey: 'materialPreset.var.prodName', defaultLabel: '商品名称' },
  { name: '{style}', i18nKey: 'materialPreset.var.style', defaultLabel: '视觉风格' },
  { name: '{selling_str}', i18nKey: 'materialPreset.var.sellingStr', defaultLabel: '核心卖点' },
  { name: '{pain_test}', i18nKey: 'materialPreset.var.painTest', defaultLabel: '实测动作' },
  { name: '{layers}', i18nKey: 'materialPreset.var.layers', defaultLabel: '结构材质' },
  { name: '{props_str}', i18nKey: 'materialPreset.var.propsStr', defaultLabel: '参照道具' },
  { name: '{primary_scene}', i18nKey: 'materialPreset.var.primaryScene', defaultLabel: '主场景' },
  { name: '{scenes_str}', i18nKey: 'materialPreset.var.scenesStr', defaultLabel: '延展场景' },
]

export interface FindReplaceTarget {
  preset: MaterialPreset
  currentTemplate: string
  nextTemplate: string
  occurrences: number
}

export function resolveDraftTemplate(
  preset: MaterialPreset,
  drafts: Record<string, string>,
): string {
  return drafts[preset.slot_id] ?? preset.template
}

export function summarizePresetTemplate(template: string, maxLength = 88): string {
  const normalized = template.replace(/\s+/g, ' ').trim()
  if (!normalized) return ''
  if (normalized.length <= maxLength) return normalized
  return `${normalized.slice(0, maxLength)}…`
}

export function countPresetsByKind(presets: MaterialPreset[]) {
  let main = 0
  let detail = 0
  let sku = 0
  for (const preset of presets) {
    if (preset.kind === 'main') main += 1
    else if (preset.kind === 'detail') detail += 1
    else if (preset.kind === 'sku') sku += 1
  }
  return { all: presets.length, main, detail, sku }
}

export function filterPresets(
  presets: MaterialPreset[],
  drafts: Record<string, string>,
  kind: PresetKindFilter,
  keyword: string,
): MaterialPreset[] {
  const q = keyword.trim().toLowerCase()
  return presets.filter(preset => {
    if (kind !== 'all' && preset.kind !== kind) return false
    if (!q) return true
    const currentTemplate = resolveDraftTemplate(preset, drafts).toLowerCase()
    return (
      preset.slot_id.toLowerCase().includes(q)
      || preset.title.toLowerCase().includes(q)
      || (preset.desc || '').toLowerCase().includes(q)
      || currentTemplate.includes(q)
    )
  })
}

export function computeFindReplaceTargets(
  presets: MaterialPreset[],
  drafts: Record<string, string>,
  findText: string,
  replaceText: string,
): FindReplaceTarget[] {
  if (!findText || findText === replaceText) return []
  const targets: FindReplaceTarget[] = []
  for (const preset of presets) {
    const currentTemplate = resolveDraftTemplate(preset, drafts)
    if (!currentTemplate.includes(findText)) continue
    const parts = currentTemplate.split(findText)
    const occurrences = parts.length - 1
    const nextTemplate = parts.join(replaceText)
    targets.push({
      preset,
      currentTemplate,
      nextTemplate,
      occurrences,
    })
  }
  return targets
}
