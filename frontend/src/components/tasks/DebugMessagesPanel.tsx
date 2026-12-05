import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { AgentMessage } from '../../types'

export function DebugMessagesPanel({
  agentMessages,
  isActive,
  messagesEndRef,
}: {
  agentMessages: AgentMessage[]
  isActive: boolean
  messagesEndRef: React.RefObject<HTMLDivElement | null>
}) {
  const { t } = useTranslation()
  const [debugCopied, setDebugCopied] = useState(false)
  const copyTimer = useRef<number>(0)
  useEffect(() => () => window.clearTimeout(copyTimer.current), [])

  if (agentMessages.length > 0) {
    return (
      <div className="mb-4">
        <div className="overflow-y-auto overflow-x-hidden bg-gray-900 rounded-lg border border-gray-700">
          <div className="flex items-center justify-between px-3 py-1.5 border-b border-gray-700">
            <span className="text-[10px] text-gray-500">
              {agentMessages.filter(m => m.role !== '_streaming').length} messages
            </span>
            <button
              onClick={() => {
                const text = agentMessages
                  .filter(m => m.role !== '_streaming')
                  .map(m => `[${m.role}] ${m.content}`)
                  .join('\n')
                navigator.clipboard.writeText(text).then(() => {
                  setDebugCopied(true)
                  copyTimer.current = window.setTimeout(() => setDebugCopied(false), 1500)
                }).catch(() => {})
              }}
              className="text-[10px] text-gray-400 hover:text-gray-200 px-1.5 py-0.5 rounded hover:bg-gray-700"
            >
              {debugCopied ? t('tasks.copied') : t('tasks.copyAll')}
            </button>
          </div>
          <div className="p-3 space-y-1">
            {agentMessages.filter(m => m.role !== '_streaming').map((msg, i) => (
              <div key={i} className="text-xs font-mono min-w-0">
                <span className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-bold mr-1.5 ${
                  msg.role === 'assistant' || msg.role === 'result' ? 'bg-green-900 text-green-300' :
                  msg.role === 'user' ? 'bg-indigo-900 text-indigo-300' :
                  msg.role === 'tool_use' ? 'bg-indigo-900 text-indigo-300' :
                  msg.role === 'system' ? 'bg-red-900 text-red-300' :
                  'bg-gray-700 text-gray-400'
                }`}>{msg.role}</span>
                <span className="text-gray-300 whitespace-pre-wrap break-all">{msg.content}</span>
              </div>
            ))}
            <div ref={messagesEndRef} />
          </div>
        </div>
      </div>
    )
  }
  if (isActive) {
    return (
      <div className="mb-4 flex items-center gap-3 px-4 py-4 bg-indigo-50 rounded-lg border border-indigo-200">
        <div className="w-5 h-5 rounded-full border-2 border-indigo-500 border-t-transparent animate-spin shrink-0" />
        <div className="text-sm font-medium text-indigo-700">{t('tasks.agentStarting')}</div>
      </div>
    )
  }
  return <div className="mb-4 text-center text-gray-400 py-12">{t('tasks.noLogs')}</div>
}
