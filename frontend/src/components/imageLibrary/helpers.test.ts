import { beforeEach, describe, expect, it } from 'vitest'
import { consumeRedrawHandoff, IMAGE_LIBRARY_REDRAW_KEY } from './helpers'

beforeEach(() => {
  const stored = new Map<string, string>()
  Object.defineProperty(window, 'sessionStorage', { configurable: true, value: {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => { stored.set(key, value) },
    removeItem: (key: string) => { stored.delete(key) },
  } })
})

const handoff = {
  version: 1, target: 'main34', image_id: 'main34:cm', candidate_id: 'cm', store_id: 's1',
  item_id: '100000000001', task_id: null, slot_index: 2, material_type: null,
  prompt: 'acme', custom_prompt: '', model: 'acme/model', target_aspect: '3:4',
  reference_image_url: '/api/image-library/images/main34%3Acm/file',
  reference_images: ['https://example.com/a.png'], prompt_origin: 'recorded',
}

describe('重画一次性交接', () => {
  it('自由生图交接保留会话轮次，仍拒绝路径片段', () => {
    const free = { ...handoff, target: 'free_studio', image_id: 'free_studio:img-acme',
      session_id: 'fs-acme', turn_id: 'trn-acme',
      reference_image_url: '/api/image-library/images/free_studio%3Aimg-acme/file' }
    window.sessionStorage.setItem(IMAGE_LIBRARY_REDRAW_KEY, JSON.stringify(free))
    expect(consumeRedrawHandoff()).toEqual(free)
    window.sessionStorage.setItem(IMAGE_LIBRARY_REDRAW_KEY, JSON.stringify({ ...free, turn_id: '../secret' }))
    expect(consumeRedrawHandoff()).toBeNull()
  })
  it('只消费一次，并拒绝不完整或危险的缓存数据', () => {
    window.sessionStorage.setItem(IMAGE_LIBRARY_REDRAW_KEY, JSON.stringify(handoff))
    expect(consumeRedrawHandoff()).toEqual(handoff)
    expect(consumeRedrawHandoff()).toBeNull()
    for (const data of [
      { version: 1, target: 'main34', reference_image_url: handoff.reference_image_url },
      { ...handoff, reference_images: 'bad' },
      { ...handoff, prompt_origin: 'invented' },
      { ...handoff, reference_image_url: '/api/image-library/images/../../secrets' },
      { ...handoff, reference_image_url: 'https://example.com/a.png' },
    ]) {
      window.sessionStorage.setItem(IMAGE_LIBRARY_REDRAW_KEY, JSON.stringify(data))
      expect(consumeRedrawHandoff()).toBeNull()
      expect(window.sessionStorage.getItem(IMAGE_LIBRARY_REDRAW_KEY)).toBeNull()
    }
  })
})
