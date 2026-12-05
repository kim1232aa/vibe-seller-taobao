import type { MouseEvent } from 'react'
import { NODE_KIND_META, resolveNodeDisplayImage } from './canvasHelpers'
import { getReferenceUsageShortLabel } from './referenceControl'
import type { CanvasNode, FreeStudioSessionDetail, FreeStudioTurn } from './types'

export interface CanvasNodeCardProps {
  node: CanvasNode
  selected: boolean
  session: FreeStudioSessionDetail | null
  linkingFromId: string | null
  upstreamCount: number
  onSelect: (nodeId: string) => void
  onStartDrag: (e: MouseEvent, nodeId: string) => void
  onStartLink: (nodeId: string) => void
  onCompleteLink: (targetNodeId: string) => void
  onTriggerGenerate: (nodeId: string) => void
  onOpenEdit: (nodeId: string) => void
  onOpenCompare: (nodeId: string) => void
  onBranchDownstream: (nodeId: string) => void
  onDeleteNode: (nodeId: string) => void
  onSelectTurnImage: (nodeId: string, imageId: string) => void
}

function findNodeTurn(
  node: CanvasNode,
  session: FreeStudioSessionDetail | null,
): FreeStudioTurn | null {
  if (!node.turn_id || !session) return null
  return session.turns.find(t => t.id === node.turn_id) ?? null
}

export function CanvasNodeCard({
  node,
  selected,
  session,
  linkingFromId,
  upstreamCount,
  onSelect,
  onStartDrag,
  onStartLink,
  onCompleteLink,
  onTriggerGenerate,
  onOpenEdit,
  onOpenCompare,
  onBranchDownstream,
  onDeleteNode,
  onSelectTurnImage,
}: CanvasNodeCardProps) {
  const meta = NODE_KIND_META[node.kind]
  const turn = findNodeTurn(node, session)
  const displayUrl = resolveNodeDisplayImage(node, session)
  const isLinkingTarget = Boolean(linkingFromId && linkingFromId !== node.id && node.kind === 'image')
  const isBusy = turn && (turn.status === 'queued' || turn.status === 'generating')
  const okImages = turn && !turn.results_deleted
    ? turn.images.filter(im => im.status === 'success' && im.image_url)
    : []
  const hasMask = Boolean(node.metadata?.mask_ref_id)

  return (
    <div
      data-testid={`canvas-node-${node.id}`}
      style={{
        left: `${node.x}px`,
        top: `${node.y}px`,
        width: `${node.width || 290}px`,
      }}
      onMouseDown={e => {
        e.stopPropagation()
        onSelect(node.id)
      }}
      className={`absolute select-none rounded-xl border-2 bg-white shadow-md transition-shadow ${
        selected
          ? 'border-indigo-500 ring-2 ring-indigo-200 shadow-lg'
          : isLinkingTarget
            ? 'border-emerald-500 ring-2 ring-emerald-200'
            : `${meta.borderClass} hover:shadow-lg`
      }`}
    >
      {/* Input port (target for edges) */}
      {node.kind === 'image' && (
        <button
          type="button"
          title="连接输入端口"
          aria-label={`连接到 ${node.title}`}
          onClick={e => {
            e.stopPropagation()
            if (linkingFromId && linkingFromId !== node.id) {
              onCompleteLink(node.id)
            }
          }}
          className={`absolute -left-2.5 top-[98px] z-10 flex size-5 items-center justify-center rounded-full border-2 bg-white text-[10px] font-bold shadow ${
            isLinkingTarget
              ? 'border-emerald-500 text-emerald-600 scale-125 animate-pulse'
              : 'border-gray-400 text-gray-500 hover:border-indigo-500'
          }`}
        >
          ●
        </button>
      )}

      {/* Output port (source for edges) */}
      <button
        type="button"
        title="拖出或点击以连线到下游节点"
        aria-label={`从 ${node.title} 连线输出`}
        onClick={e => {
          e.stopPropagation()
          onStartLink(node.id)
        }}
        className={`absolute -right-2.5 top-[98px] z-10 flex size-5 items-center justify-center rounded-full border-2 bg-white text-[10px] font-bold shadow ${
          linkingFromId === node.id
            ? 'border-indigo-600 bg-indigo-600 text-white scale-125'
            : 'border-indigo-400 text-indigo-600 hover:scale-110'
        }`}
      >
        →
      </button>

      {/* Drag header */}
      <div
        onMouseDown={e => {
          e.stopPropagation()
          onSelect(node.id)
          onStartDrag(e, node.id)
        }}
        className={`flex cursor-move items-center justify-between gap-2 rounded-t-[10px] border-b border-gray-200/70 px-3 py-2 ${meta.headerClass}`}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          <span className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold ${meta.badgeClass}`}>
            {meta.label}
          </span>
          <span className="truncate text-xs font-bold text-gray-900">@{node.title}</span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {node.kind !== 'image' && (
            <span className="rounded bg-white/80 px-1.5 py-0.5 text-[10px] text-gray-600">
              {getReferenceUsageShortLabel(node.usage)}
            </span>
          )}
          {hasMask && (
            <span className="rounded bg-rose-100 px-1 py-0.5 text-[10px] font-medium text-rose-700">
              蒙版
            </span>
          )}
          <button
            type="button"
            aria-label={`删除节点 ${node.title}`}
            onClick={e => {
              e.stopPropagation()
              onDeleteNode(node.id)
            }}
            className="rounded px-1 text-xs text-gray-400 hover:bg-rose-50 hover:text-rose-600"
          >
            ×
          </button>
        </div>
      </div>

      {/* Body */}
      <div className="p-2.5 space-y-2">
        {displayUrl ? (
          <div className="relative overflow-hidden rounded-lg border border-gray-200 bg-gray-100">
            <img
              src={displayUrl}
              alt={node.title}
              className="h-36 w-full object-contain bg-[radial-gradient(#e5e7eb_1px,transparent_1px)] [background-size:12px_12px]"
            />
            {isBusy && (
              <div className="absolute inset-0 flex items-center justify-center bg-black/35 text-xs font-medium text-white">
                正在生成…
              </div>
            )}
          </div>
        ) : isBusy ? (
          <div className="flex h-28 flex-col items-center justify-center gap-1.5 rounded-lg border border-dashed border-sky-300 bg-sky-50/50 text-xs text-sky-800">
            <span className="inline-block size-5 animate-spin rounded-full border-2 border-sky-600 border-t-transparent" />
            <span>生成中（{turn?.count ?? 1} 张）…</span>
          </div>
        ) : (
          <div className="rounded-lg border border-dashed border-gray-200 bg-gray-50 px-2.5 py-2 text-[11px] text-gray-500">
            {node.kind === 'image'
              ? '连接上游节点并编辑提示词后点击下方「确认出图」'
              : '可在右侧检查器上传参考图或完善文字描述'}
          </div>
        )}

        {/* Multi-image switcher for generated turn */}
        {okImages.length > 1 && (
          <div className="flex gap-1 overflow-x-auto pb-0.5">
            {okImages.map(im => (
              <button
                key={im.id}
                type="button"
                onClick={e => {
                  e.stopPropagation()
                  onSelectTurnImage(node.id, im.id)
                }}
                className={`size-9 shrink-0 overflow-hidden rounded border ${
                  node.image_id === im.id
                    ? 'border-indigo-600 ring-1 ring-indigo-300'
                    : 'border-gray-200 opacity-75 hover:opacity-100'
                }`}
              >
                <img src={im.image_url!} alt={`#${im.index + 1}`} className="h-full w-full object-cover" />
              </button>
            ))}
          </div>
        )}

        {/* Text summary */}
        {node.kind === 'image' ? (
          <p className="line-clamp-2 text-[11px] text-gray-700">
            {node.prompt || <span className="italic text-gray-400">暂无提示词</span>}
          </p>
        ) : (
          <p className="line-clamp-2 text-[11px] text-gray-600">
            {node.description || <span className="italic text-gray-400">暂无设定描述</span>}
          </p>
        )}

        {/* Meta footer */}
        {node.kind === 'image' && (
          <div className="flex flex-wrap items-center gap-1 text-[10px] text-gray-500 font-mono">
            <span>{(node.output_size || '2k').toUpperCase()}</span>
            <span>·</span>
            <span>{node.aspect_ratio || '自动'}</span>
            <span>·</span>
            <span>{node.count}张</span>
            {upstreamCount > 0 && (
              <span className="ml-auto rounded bg-indigo-50 px-1 text-indigo-700 font-sans">
                {upstreamCount} 路输入
              </span>
            )}
          </div>
        )}

        {turn?.status === 'error' && (
          <div className="rounded bg-rose-50 px-2 py-1 text-[10px] text-rose-700">
            {turn.error || '部分图片生成失败，可在右侧重生成'}
          </div>
        )}

        {/* Quick actions */}
        <div className="flex flex-wrap items-center gap-1 pt-0.5">
          {node.kind === 'image' && (
            <button
              type="button"
              onClick={e => {
                e.stopPropagation()
                onTriggerGenerate(node.id)
              }}
              className="flex-1 rounded-md bg-indigo-600 px-2 py-1 text-[11px] font-medium text-white hover:bg-indigo-700"
            >
              确认出图
            </button>
          )}
          {displayUrl && (
            <button
              type="button"
              onClick={e => {
                e.stopPropagation()
                onOpenEdit(node.id)
              }}
              className="rounded-md border border-gray-300 bg-white px-2 py-1 text-[11px] text-gray-700 hover:bg-gray-50"
            >
              编辑源图
            </button>
          )}
          {(node.source_image_url || (displayUrl && upstreamCount > 0)) && (
            <button
              type="button"
              onClick={e => {
                e.stopPropagation()
                onOpenCompare(node.id)
              }}
              className="rounded-md border border-gray-300 bg-white px-2 py-1 text-[11px] text-gray-700 hover:bg-gray-50"
            >
              对比
            </button>
          )}
          <button
            type="button"
            onClick={e => {
              e.stopPropagation()
              onBranchDownstream(node.id)
            }}
            className="rounded-md border border-indigo-200 bg-indigo-50 px-2 py-1 text-[11px] text-indigo-700 hover:bg-indigo-100"
          >
            + 下游
          </button>
        </div>
      </div>
    </div>
  )
}
