import { describe, expect, it } from 'vitest'
import {
  buildGraphFromSessionOrDraft,
  centerOnNodeViewport,
  clampViewport,
  computeEdgeGeometry,
  createNodeTemplate,
  findMentionQuery,
  fitNodesToViewport,
  insertMentionToken,
  NODE_KIND_META,
  resolveNodeDisplayImage,
} from '../components/freeStudio/canvasHelpers'
import { DEFAULT_REFERENCE_STRENGTHS } from '../components/freeStudio/referenceControl'
import type {
  CanvasNode,
  FreeStudioSessionDetail,
  ReferenceAsset,
} from '../components/freeStudio/types'

function ref(overrides: Partial<ReferenceAsset> = {}): ReferenceAsset {
  return {
    ref_id: 'ref_1',
    name: 'model.png',
    usage: 'person',
    width: 600,
    height: 800,
    size_bytes: 1234,
    url: '/api/free-studio/references/ref_1/file',
    ...overrides,
  }
}

describe('canvasHelpers', () => {
  it('creates typed node templates with kind-specific default usage', () => {
    const character = createNodeTemplate('character')
    expect(character.kind).toBe('character')
    expect(character.usage).toBe('person')
    expect(character.title).toBe(NODE_KIND_META.character.defaultTitle)
    expect(character.count).toBe(1)
    expect(character.reference_strengths).toEqual(DEFAULT_REFERENCE_STRENGTHS)

    expect(createNodeTemplate('scene').usage).toBe('composition')
    expect(createNodeTemplate('prop').usage).toBe('product')
    expect(createNodeTemplate('image').usage).toBe('general')
  })

  it('clamps viewport zoom into the supported range', () => {
    expect(clampViewport({ x: 10, y: -5, zoom: 0.01 }).zoom).toBe(0.25)
    expect(clampViewport({ x: 10, y: -5, zoom: 9 }).zoom).toBe(2)
    expect(clampViewport({ x: 12.3456, y: 0, zoom: 1 }).x).toBe(12.35)
  })

  it('fits nodes into a viewport and centers a node', () => {
    const nodes = [
      createNodeTemplate('reference', { x: 0, y: 0 }),
      createNodeTemplate('image', { x: 800, y: 400 }),
    ]
    const fitted = fitNodesToViewport(nodes, 1000, 700)
    expect(fitted.zoom).toBeGreaterThan(0)
    expect(fitted.zoom).toBeLessThanOrEqual(1.2)

    const centered = centerOnNodeViewport(nodes[1], 1000, 700, 0.8)
    expect(centered.zoom).toBe(0.8)
    expect(Number.isFinite(centered.x)).toBe(true)
  })

  it('ignores empty input when fitting', () => {
    expect(fitNodesToViewport([], 0, 0)).toEqual({ x: 40, y: 40, zoom: 1 })
  })

  it('computes bezier edge geometry between two nodes', () => {
    const src = createNodeTemplate('reference', { x: 0, y: 0, width: 300 })
    const tgt = createNodeTemplate('image', { x: 500, y: 0 })
    const geo = computeEdgeGeometry(src, tgt)
    expect(geo.path.startsWith('M 300 110')).toBe(true)
    expect(geo.midX).toBe(400)
    expect(geo.midY).toBe(110)
  })

  it('parses and inserts @mention tokens', () => {
    const found = findMentionQuery('画面搭配 @主模', 9)
    expect(found).not.toBeNull()
    expect(found!.query).toBe('主模')

    expect(findMentionQuery('没有提及的资源', 7)).toBeNull()

    const inserted = insertMentionToken('画面搭配 @主模 与背景', 5, 9, '主模特')
    expect(inserted.nextText).toBe('画面搭配 @主模特 与背景')
    expect(inserted.nextCursor).toBe('画面搭配 @主模特 '.length)
  })

  it('builds an initial graph from a library draft and existing turns', () => {
    const session: FreeStudioSessionDetail = {
      id: 'fs_1',
      title: '连衣裙灵感',
      created_at: '2026-12-03T00:00:00Z',
      updated_at: '2026-12-03T00:00:00Z',
      turns: [
        {
          id: 'trn_1',
          prompt: '同款模特穿风衣',
          effective_prompt: '',
          model: 'gptfree-pool/gpt-image-2.6',
          provider: 'magpie',
          mode: 'edit',
          output_size: '2k',
          aspect_ratio: '3:4',
          resolved_aspect_ratio: '3:4',
          target_pixels: null,
          count: 1,
          references: [ref()],
          reference_strengths: { ...DEFAULT_REFERENCE_STRENGTHS },
          images: [
            {
              id: 'img_1',
              index: 0,
              status: 'success',
              image_url: '/api/free-studio/images/fs_1/trn_1/img_1',
              download_url: null,
              width: 768,
              height: 1024,
              size_bytes: 4096,
              error: null,
            },
          ],
          status: 'success',
          error: null,
          prompt_deleted: false,
          results_deleted: false,
          reply_context: null,
          created_at: '2026-12-03T00:00:00Z',
          updated_at: '2026-12-03T00:00:00Z',
        },
      ],
    }

    const graph = buildGraphFromSessionOrDraft({
      session,
      draft: {
        reference: ref({ ref_id: 'ref_draft', usage: 'product', name: 'dress.png' }),
        prompt: '换成咖啡馆背景',
        model: 'gptfree-pool/gpt-image-2.6',
        aspect: '3:4',
        outputSize: '2k',
      },
      defaultModel: 'gptfree-pool/gpt-image-2.6',
    })

    const kinds = graph.nodes.map(n => n.kind)
    expect(kinds.filter(k => k === 'reference').length).toBe(2)
    expect(kinds.filter(k => k === 'image').length).toBe(2)
    expect(graph.edges.length).toBe(2)
    const imageNode = graph.nodes.find(n => n.kind === 'image')!
    expect(imageNode.prompt).toBe('换成咖啡馆背景')
  })

  it('resolves the display image from a linked turn then a ref', () => {
    const node: CanvasNode = createNodeTemplate('image', {
      turn_id: 'trn_1',
      image_id: 'img_1',
      image_url: 'fallback.png',
    })
    expect(resolveNodeDisplayImage(node, null)).toBe('fallback.png')

    const withRef = createNodeTemplate('reference', { ref_id: 'ref_9' })
    expect(resolveNodeDisplayImage(withRef, null)).toBe(
      '/api/free-studio/references/ref_9/file',
    )
  })
})
