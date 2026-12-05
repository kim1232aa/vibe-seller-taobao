import { describe, expect, it } from 'vitest'
import { checkImageModelAspect } from '../constants/modelImageSizes'

describe('workbench image canvas preflight', () => {
  it.each([
    ['example:doubao-seedream-5-0-lite-260128', '3:4', 1728, 2304],
    ['doubao_seedream_4_5', '9:16', 1440, 2560],
    ['doubao-seedream-5-0-lite-3k', '3:4', 2592, 3456],
    ['doubao-seedream-4-5-4k', '16:9', 5404, 3040],
    ['external:qwen/qwen-image-2.0-pro-2026-06-22', '3:4', 1728, 2368],
    ['seedream-5-pro', '16:9', 2560, 1440],
    ['doubao-seedream-4-0-250828', '1:1', 2048, 2048],
  ] as const)('%s retains the legal %s canvas from its own profile', (model, aspect, width, height) => {
    expect(checkImageModelAspect(model, aspect)).toMatchObject({ state: 'supported', size: { aspect, width, height } })
  })
  it('never clamps a fixed product canvas to a different shape', () => {
    expect(checkImageModelAspect('doubao_seedream_4_0', '3:4').state).toBe('unsupported')
    expect(checkImageModelAspect('doubao_seedream_5_pro', '9:16').state).toBe('unsupported')
    expect(checkImageModelAspect('qwen-image-2.0', '27:16').state).toBe('unsupported')
    expect(checkImageModelAspect('doubao-seedream-4-0-8k', '1:1').state).toBe('unsupportedTier')
    expect(checkImageModelAspect('example:doubao_seedance_2_fast', '3:4').state).toBe('video')
  })
  it.each(['example/custom-image', 'qwen-image-edit', 'seedream-6', '', 'toString'])('does not pretend %s is Seedream Lite', model => {
    expect(checkImageModelAspect(model, '27:16').state).toBe('unknown')
  })
})
