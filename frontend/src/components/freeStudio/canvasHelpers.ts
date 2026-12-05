import type { ReferenceImageUsage } from './referenceControl'
import { DEFAULT_REFERENCE_STRENGTHS } from './referenceControl'
import type {
  CanvasEdge,
  CanvasNode,
  CanvasNodeKind,
  CanvasViewport,
  FreeStudioSessionDetail,
  ReferenceAsset,
} from './types'

export const NODE_KIND_META: Record<
  CanvasNodeKind,
  {
    label: string
    defaultTitle: string
    defaultUsage: ReferenceImageUsage
    accent: string
    badgeClass: string
    borderClass: string
    headerClass: string
  }
> = {
  reference: {
    label: '参考',
    defaultTitle: '参考图',
    defaultUsage: 'general',
    accent: '#0ea5e9',
    badgeClass: 'bg-sky-100 text-sky-800',
    borderClass: 'border-sky-300',
    headerClass: 'bg-sky-50/90',
  },
  character: {
    label: '角色',
    defaultTitle: '主角色',
    defaultUsage: 'person',
    accent: '#ec4899',
    badgeClass: 'bg-pink-100 text-pink-800',
    borderClass: 'border-pink-300',
    headerClass: 'bg-pink-50/90',
  },
  scene: {
    label: '场景',
    defaultTitle: '场景环境',
    defaultUsage: 'composition',
    accent: '#10b981',
    badgeClass: 'bg-emerald-100 text-emerald-800',
    borderClass: 'border-emerald-300',
    headerClass: 'bg-emerald-50/90',
  },
  prop: {
    label: '道具',
    defaultTitle: '道具商品',
    defaultUsage: 'product',
    accent: '#f59e0b',
    badgeClass: 'bg-amber-100 text-amber-800',
    borderClass: 'border-amber-300',
    headerClass: 'bg-amber-50/90',
  },
  image: {
    label: '生图',
    defaultTitle: '生成节点',
    defaultUsage: 'general',
    accent: '#6366f1',
    badgeClass: 'bg-indigo-100 text-indigo-800',
    borderClass: 'border-indigo-300',
    headerClass: 'bg-indigo-50/90',
  },
}

export function createCanvasId(prefix: string): string {
  return `${prefix}_${Math.random().toString(36).slice(2, 10)}`
}

export function createNodeTemplate(
  kind: CanvasNodeKind,
  opts: Partial<CanvasNode> = {},
): CanvasNode {
  const meta = NODE_KIND_META[kind]
  return {
    id: opts.id || createCanvasId('nd'),
    kind,
    title: opts.title ?? meta.defaultTitle,
    x: opts.x ?? 80,
    y: opts.y ?? 80,
    width: opts.width ?? 290,
    description: opts.description ?? '',
    prompt: opts.prompt ?? '',
    usage: opts.usage ?? meta.defaultUsage,
    ref_id: opts.ref_id ?? null,
    source_ref_id: opts.source_ref_id ?? null,
    width_px: opts.width_px ?? 0,
    height_px: opts.height_px ?? 0,
    model: opts.model ?? '',
    output_size: opts.output_size ?? '2k',
    aspect_ratio: opts.aspect_ratio ?? '',
    count: opts.count ?? 1,
    reference_strengths: opts.reference_strengths ?? { ...DEFAULT_REFERENCE_STRENGTHS },
    turn_id: opts.turn_id ?? null,
    image_id: opts.image_id ?? null,
    metadata: opts.metadata ?? {},
    image_url: opts.image_url ?? null,
    source_image_url: opts.source_image_url ?? null,
  }
}

export function clampViewport(vp: CanvasViewport): CanvasViewport {
  const zoom = Math.max(0.25, Math.min(2.0, Number(vp.zoom) || 1))
  return {
    x: Math.round((Number(vp.x) || 0) * 100) / 100,
    y: Math.round((Number(vp.y) || 0) * 100) / 100,
    zoom: Math.round(zoom * 1000) / 1000,
  }
}

export function fitNodesToViewport(
  nodes: ReadonlyArray<CanvasNode>,
  width: number,
  height: number,
): CanvasViewport {
  if (nodes.length === 0 || width <= 0 || height <= 0) {
    return { x: 40, y: 40, zoom: 1 }
  }
  const pad = 72
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const n of nodes) {
    const nw = n.width || 290
    const nh = 260
    minX = Math.min(minX, n.x)
    minY = Math.min(minY, n.y)
    maxX = Math.max(maxX, n.x + nw)
    maxY = Math.max(maxY, n.y + nh)
  }
  const spanW = Math.max(200, maxX - minX)
  const spanH = Math.max(200, maxY - minY)
  const zoom = Math.max(
    0.25,
    Math.min(1.2, Math.min((width - pad * 2) / spanW, (height - pad * 2) / spanH)),
  )
  const centerX = (minX + maxX) / 2
  const centerY = (minY + maxY) / 2
  return clampViewport({
    x: width / 2 - centerX * zoom,
    y: height / 2 - centerY * zoom,
    zoom,
  })
}

export function centerOnNodeViewport(
  node: CanvasNode,
  width: number,
  height: number,
  zoom: number,
): CanvasViewport {
  const nw = node.width || 290
  const nh = 240
  const safeZoom = Math.max(0.25, Math.min(2.0, zoom || 1))
  return clampViewport({
    x: width / 2 - (node.x + nw / 2) * safeZoom,
    y: height / 2 - (node.y + nh / 2) * safeZoom,
    zoom: safeZoom,
  })
}

export function computeEdgeGeometry(src: CanvasNode, tgt: CanvasNode) {
  const sx = src.x + (src.width || 290)
  const sy = src.y + 110
  const tx = tgt.x
  const ty = tgt.y + 110
  const dx = Math.max(60, Math.abs(tx - sx) * 0.48)
  const path = `M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`
  return {
    path,
    midX: (sx + tx) / 2,
    midY: (sy + ty) / 2,
    sx,
    sy,
    tx,
    ty,
  }
}

export function resolveNodeDisplayImage(
  node: CanvasNode,
  session: FreeStudioSessionDetail | null,
): string | null {
  if (node.turn_id && session) {
    const turn = session.turns.find(t => t.id === node.turn_id)
    if (turn && !turn.results_deleted) {
      const picked =
        (node.image_id && turn.images.find(im => im.id === node.image_id && im.image_url)) ||
        turn.images.find(im => im.status === 'success' && im.image_url)
      if (picked?.image_url) return picked.image_url
    }
  }
  if (node.image_url) return node.image_url
  if (node.ref_id) return `/api/free-studio/references/${encodeURIComponent(node.ref_id)}/file`
  return null
}

export function findMentionQuery(
  text: string,
  cursor: number,
): { start: number; query: string } | null {
  const before = text.slice(0, Math.max(0, cursor))
  const match = before.match(/(?:^|\s)@([^\s@]{0,32})$/)
  if (!match) return null
  const atIndex = before.lastIndexOf('@')
  if (atIndex < 0) return null
  return { start: atIndex, query: match[1] ?? '' }
}

export function insertMentionToken(
  text: string,
  start: number,
  cursor: number,
  title: string,
): { nextText: string; nextCursor: number } {
  const cleanTitle = title.trim().replace(/\s+/g, '_')
  const prefix = text.slice(0, start)
  const suffix = text.slice(cursor)
  const inserted = `@${cleanTitle} `
  return {
    nextText: `${prefix}${inserted}${suffix}`,
    nextCursor: prefix.length + inserted.length,
  }
}

export function buildGraphFromSessionOrDraft(opts: {
  session: FreeStudioSessionDetail | null
  draft?: {
    reference: ReferenceAsset
    prompt: string
    model: string
    aspect: string
    outputSize: string
  }
  defaultModel: string
}): { nodes: CanvasNode[]; edges: CanvasEdge[] } {
  const { session, draft, defaultModel } = opts
  const nodes: CanvasNode[] = []
  const edges: CanvasEdge[] = []

  if (draft) {
    const refNode = createNodeTemplate('reference', {
      id: createCanvasId('nd'),
      title: draft.reference.name || '图库原图',
      x: 60,
      y: 120,
      usage: draft.reference.usage || 'product',
      ref_id: draft.reference.ref_id,
      width_px: draft.reference.width,
      height_px: draft.reference.height,
      image_url: draft.reference.url,
    })
    const genNode = createNodeTemplate('image', {
      id: createCanvasId('nd'),
      title: '重画生成',
      x: 440,
      y: 100,
      prompt: draft.prompt || '',
      model: draft.model || defaultModel,
      aspect_ratio: draft.aspect || '',
      output_size: draft.outputSize || '2k',
      count: 1,
    })
    nodes.push(refNode, genNode)
    edges.push({
      id: createCanvasId('ed'),
      source: refNode.id,
      target: genNode.id,
      usage: 'auto',
      label: '图库导入',
    })
  }

  if (session && session.turns.length > 0) {
    const refNodeById = new Map<string, CanvasNode>()
    let refY = draft ? 420 : 60
    session.turns.forEach((turn, idx) => {
      if (turn.results_deleted) return
      const okImg = turn.images.find(im => im.status === 'success' && im.image_url) ?? turn.images[0]
      const turnNode = createNodeTemplate('image', {
        id: createCanvasId('nd'),
        title: `第${idx + 1}轮成图`,
        x: 440 + idx * 360,
        y: draft ? 420 : 120,
        prompt: turn.prompt,
        model: turn.model || defaultModel,
        output_size: turn.output_size || '2k',
        aspect_ratio: turn.aspect_ratio || turn.resolved_aspect_ratio || '',
        count: turn.count || 1,
        reference_strengths: turn.reference_strengths,
        turn_id: turn.id,
        image_id: okImg?.id ?? null,
        image_url: okImg?.image_url ?? null,
      })
      nodes.push(turnNode)
      for (const ref of turn.references) {
        let rNode = refNodeById.get(ref.ref_id)
        if (!rNode) {
          rNode = createNodeTemplate('reference', {
            id: createCanvasId('nd'),
            title: ref.name || '参考图',
            x: 60,
            y: refY,
            usage: ref.usage,
            ref_id: ref.ref_id,
            width_px: ref.width,
            height_px: ref.height,
            image_url: ref.url,
          })
          refNodeById.set(ref.ref_id, rNode)
          nodes.push(rNode)
          refY += 260
        }
        edges.push({
          id: createCanvasId('ed'),
          source: rNode.id,
          target: turnNode.id,
          usage: ref.usage,
          label: '',
        })
      }
    })
  }

  return { nodes, edges }
}
