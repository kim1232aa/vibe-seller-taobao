import { useState } from 'react'
import { formatFreeStudioError, freeStudioApi } from './freeStudioApi'
import type { AssistantDraft, FreeStudioCapabilities } from './types'

export interface CanvasAssistantPanelProps {
  open: boolean
  capabilities: FreeStudioCapabilities | null
  activeNodeContext: string
  onClose: () => void
  onApplyDraft: (draft: AssistantDraft) => void
}

export function CanvasAssistantPanel({
  open,
  capabilities,
  activeNodeContext,
  onClose,
  onApplyDraft,
}: CanvasAssistantPanelProps) {
  const [mode, setMode] = useState<'ask' | 'image'>('ask')
  const [message, setMessage] = useState('')
  const [reply, setReply] = useState('')
  const [draft, setDraft] = useState<AssistantDraft | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  if (!open) return null

  const ready = Boolean(capabilities?.assistant_ready)
  const reason = capabilities?.assistant_reason || ''

  const handleSend = async () => {
    const text = message.trim()
    if (!text || busy) return
    setBusy(true)
    setError('')
    try {
      const res = await freeStudioApi.assistantAsk({
        mode,
        message: text,
        node_context: activeNodeContext,
      })
      setReply(res.reply)
      setDraft(res.draft)
    } catch (err) {
      setError(formatFreeStudioError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <aside
      data-testid="canvas-assistant-panel"
      className="absolute bottom-0 right-0 top-0 z-20 flex w-80 flex-col border-l border-gray-200 bg-white/95 text-xs shadow-xl backdrop-blur-sm"
    >
      <div className="flex items-center justify-between border-b border-gray-200 px-3.5 py-2.5">
        <div className="flex items-center gap-1.5">
          <span className="font-bold text-gray-900">AI 画布助手</span>
          {capabilities?.fake && (
            <span className="rounded bg-amber-100 px-1 text-[10px] text-amber-800">
              离线模式
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded px-2 py-0.5 text-gray-400 hover:bg-gray-100 hover:text-gray-700"
        >
          ×
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-3.5 space-y-3">
        {/* Mode selector */}
        <div className="flex rounded-lg border border-gray-200 bg-gray-100 p-0.5">
          <button
            type="button"
            onClick={() => setMode('ask')}
            className={`flex-1 rounded py-1 text-center font-medium ${
              mode === 'ask' ? 'bg-white text-gray-900 shadow-xs' : 'text-gray-600'
            }`}
          >
            Ask 构图问答
          </button>
          <button
            type="button"
            onClick={() => setMode('image')}
            className={`flex-1 rounded py-1 text-center font-medium ${
              mode === 'image' ? 'bg-white text-indigo-700 shadow-xs' : 'text-gray-600'
            }`}
          >
            生图草案起草
          </button>
        </div>

        {!ready && (
          <div role="alert" className="rounded-lg border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-900">
            {reason || '未配置对话助手模型（仅生图网关）。可输入离线提示词或在设置中绑定兼容网关。'}
          </div>
        )}

        {/* Input */}
        <div className="space-y-1.5">
          <span className="text-[11px] font-medium text-gray-700">
            {mode === 'image' ? '描述想要起草的画面意图' : '提问构图、光影或参考图编排'}
          </span>
          <textarea
            rows={4}
            value={message}
            onChange={e => setMessage(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                void handleSend()
              }
            }}
            placeholder={
              mode === 'image'
                ? '例如：基于当前角色与咖啡馆场景，起草一组高点击率手袋街拍主图参数'
                : '例如：道具节点与场景节点如何设置参考强度才能保证商品不变形？'
            }
            className="w-full resize-y rounded-md border border-gray-300 p-2 text-xs focus:border-indigo-500 focus:outline-none"
          />
          <button
            type="button"
            disabled={busy || !message.trim()}
            onClick={() => void handleSend()}
            className="w-full rounded-md bg-indigo-600 py-1.5 font-semibold text-white hover:bg-indigo-700 disabled:opacity-40"
          >
            {busy ? '正在分析…' : mode === 'image' ? '生成草案' : '发送提问'}
          </button>
        </div>

        {error && (
          <div role="alert" className="rounded border border-rose-200 bg-rose-50 p-2 text-[11px] text-rose-800">
            {error}
          </div>
        )}

        {/* Reply output */}
        {reply && (
          <div className="space-y-2 rounded-lg border border-gray-200 bg-gray-50 p-3">
            <span className="font-semibold text-gray-800">助手回复</span>
            <p className="whitespace-pre-wrap leading-relaxed text-gray-700">{reply}</p>
          </div>
        )}

        {/* Draft card */}
        {draft && (
          <div className="space-y-2 rounded-lg border border-indigo-200 bg-indigo-50/60 p-3">
            <div className="flex items-center justify-between font-semibold text-indigo-900">
              <span>生图参数草案</span>
              <span className="font-mono text-[11px]">
                {draft.output_size.toUpperCase()} · {draft.aspect_ratio || '自动'}
              </span>
            </div>
            <p className="rounded bg-white p-2 text-[11px] text-gray-800 border border-indigo-100">
              {draft.prompt}
            </p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => onApplyDraft(draft)}
                className="rounded bg-indigo-600 px-3 py-1 font-semibold text-white hover:bg-indigo-700"
              >
                应用到选中节点
              </button>
            </div>
          </div>
        )}
      </div>
    </aside>
  )
}
