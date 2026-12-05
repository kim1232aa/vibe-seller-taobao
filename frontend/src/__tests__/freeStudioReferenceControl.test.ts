import { describe, expect, it } from 'vitest'
import {
  buildReferenceInstruction,
  DEFAULT_REFERENCE_STRENGTHS,
  getReferenceStrengthTone,
  getReferenceUsageLabel,
  injectReferenceInstruction,
  normalizeReferenceStrengths,
  normalizeReferenceUsage,
} from '../components/freeStudio/referenceControl'
import {
  clampModelSizeSelection,
  getFreeStudioModelSizing,
} from '../components/freeStudio/sizeCapabilities'

describe('freeStudio referenceControl (G2)', () => {
  it('maps all 6 usage labels and normalizes invalid values', () => {
    expect(getReferenceUsageLabel('person')).toBe('人物参考')
    expect(getReferenceUsageLabel('style')).toBe('风格参考')
    expect(getReferenceUsageLabel('pose')).toBe('姿势参考')
    expect(getReferenceUsageLabel('composition')).toBe('构图参考')
    expect(getReferenceUsageLabel('product')).toBe('产品参考')
    expect(getReferenceUsageLabel('general')).toBe('通用参考')
    expect(normalizeReferenceUsage(' PRODUCT ')).toBe('product')
    expect(normalizeReferenceUsage('invalid')).toBe('general')
  })

  it('clamps 0-100 strengths and resolves strength tones', () => {
    expect(
      normalizeReferenceStrengths({
        person: 150,
        style: -5,
        pose: 54.6,
        composition: Number.NaN,
      }),
    ).toEqual({
      person: 100,
      style: 0,
      pose: 55,
      composition: DEFAULT_REFERENCE_STRENGTHS.composition,
      product: DEFAULT_REFERENCE_STRENGTHS.product,
      general: DEFAULT_REFERENCE_STRENGTHS.general,
    })

    expect(getReferenceStrengthTone(80)).toBe('强一致，尽量贴近参考图')
    expect(getReferenceStrengthTone(55)).toBe('中等参考，保留主要特征')
    expect(getReferenceStrengthTone(25)).toBe('轻度参考，只取关键方向')
    expect(getReferenceStrengthTone(24)).toBe('弱参考，优先服从文字描述')
  })

  it('builds structured Chinese instructions and injects into prompt', () => {
    expect(buildReferenceInstruction([])).toBe('')
    expect(injectReferenceInstruction('  海边阳光  ', [])).toBe('海边阳光')

    const text = buildReferenceInstruction(
      [
        { name: 'model.png', usage: 'person' },
        { name: 'bag.png', usage: 'product' },
      ],
      { person: 90, product: 85, style: 40, pose: 60, composition: 20, general: 70 },
    )
    expect(text).toContain('[参考图控制]')
    expect(text).toContain('1. 人物参考（model.png）')
    expect(text).toContain('2. 产品参考（bag.png）')
    expect(text).toContain('[人物一致性] 90/100，强一致，尽量贴近参考图')
    expect(text).toContain('[产品一致性] 85/100，强一致，尽量贴近参考图')
    expect(text).toContain('[风格相似度] 40/100，轻度参考，只取关键方向')
    expect(text).toContain('[构图相似度] 20/100，弱参考，优先服从文字描述')
    expect(text).toContain('[通用参考度] 70/100，中等参考，保留主要特征')

    const injected = injectReferenceInstruction('换成极简棚拍背景', [
      { name: 'bag.png', usage: 'product' },
    ])
    expect(injected.startsWith('[参考图控制]')).toBe(true)
    expect(injected.endsWith('换成极简棚拍背景')).toBe(true)
  })
})

describe('freeStudio sizeCapabilities (G1)', () => {
  it('filters legal tiers and aspects per modelImageSizes.ts', () => {
    const s45 = getFreeStudioModelSizing('doubao-seedream-4-5')
    expect(s45.isVideo).toBe(false)
    expect(s45.resolutions.find(r => r.value === '1k')?.enabled).toBe(false)
    expect(s45.resolutions.find(r => r.value === '2k')?.enabled).toBe(true)
    expect(s45.resolutions.find(r => r.value === '4k')?.enabled).toBe(true)

    const aspects2k = s45.getAspectOptions('2k')
    expect(aspects2k.find(a => a.value === '3:4')?.enabled).toBe(true)

    const aspects4k = s45.getAspectOptions('4k')
    expect(aspects4k.find(a => a.value === '3:4')?.enabled).toBe(false)
    expect(aspects4k.find(a => a.value === '16:9')?.enabled).toBe(true)
    expect(aspects4k.find(a => a.value === '16:9')?.dimensions).toBe('5404×3040')

    // Clamps illegal 4K + 3:4 back to legal default (1:1)
    expect(clampModelSizeSelection('doubao-seedream-4-5', '4k', '3:4')).toEqual({
      outputSize: '4k',
      aspectRatio: '1:1',
    })

    // Seedream 5 Pro: 1K only allows 1:1, 4K disabled
    const s5pro = getFreeStudioModelSizing('doubao-seedream-5-pro')
    expect(s5pro.resolutions.find(r => r.value === '4k')?.enabled).toBe(false)
    expect(
      s5pro
        .getAspectOptions('1k')
        .filter(a => a.enabled)
        .map(a => a.value),
    ).toEqual(['1:1'])

    // Seedream 5 Lite: 2K and 3K enabled, 1K/4K disabled
    const s5lite = getFreeStudioModelSizing('example:doubao-seedream-5-0-lite-260128')
    expect(s5lite.resolutions.filter(r => r.enabled).map(r => r.value)).toEqual(['2k', '3k'])

    // Qwen Image 2.0: official recommended ('rec') only
    const qwen = getFreeStudioModelSizing('qwen/qwen-image-2.0-pro')
    expect(qwen.resolutions.filter(r => r.enabled).map(r => r.value)).toEqual(['rec'])

    // Seedance video model is blocked
    const video = getFreeStudioModelSizing('doubao_seedance_2_fast')
    expect(video.isVideo).toBe(true)
    expect(video.resolutions.every(r => !r.enabled)).toBe(true)
  })
})
