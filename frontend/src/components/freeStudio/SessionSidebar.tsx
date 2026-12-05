import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { FreeStudioSessionSummary } from './types'

export interface SessionSidebarProps {
  sessions: FreeStudioSessionSummary[]
  selectedSessionId: string | null
  loading: boolean
  onCreateNew: () => void
  onSelectSession: (sessionId: string) => void
  onRenameSession: (sessionId: string, title: string) => Promise<void> | void
  onDeleteSession: (sessionId: string) => void
  onClearAll: () => void
}

function formatShortTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date)
}

export function SessionSidebar({
  sessions,
  selectedSessionId,
  loading,
  onCreateNew,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onClearAll,
}: SessionSidebarProps) {
  const { t } = useTranslation()
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingTitle, setEditingTitle] = useState('')

  const startEdit = (session: FreeStudioSessionSummary) => {
    setEditingId(session.id)
    setEditingTitle(session.title)
  }

  const commitEdit = async () => {
    const clean = editingTitle.trim()
    if (editingId && clean) {
      await onRenameSession(editingId, clean)
    }
    setEditingId(null)
    setEditingTitle('')
  }

  return (
    <aside className="flex h-full flex-col rounded-xl border border-gray-200 bg-white shadow-xs">
      <div className="flex items-center gap-2 border-b border-gray-200 p-3">
        <button
          type="button"
          onClick={onCreateNew}
          className="flex-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700"
        >
          + {t('freeStudio.newSession', '新建会话')}
        </button>
        <button
          type="button"
          disabled={sessions.length === 0}
          onClick={onClearAll}
          className="rounded-lg border border-gray-300 bg-white px-2.5 py-1.5 text-xs text-gray-600 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-40"
          title={t('freeStudio.clearAll', '清空全部会话')}
        >
          {t('freeStudio.clearBtn', '清空')}
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-2 space-y-1">
        {loading && sessions.length === 0 ? (
          <div className="px-2 py-4 text-center text-xs text-gray-500">
            {t('freeStudio.loadingSessions', '正在加载会话…')}
          </div>
        ) : sessions.length === 0 ? (
          <div className="px-2 py-6 text-center text-xs leading-5 text-gray-500">
            {t('freeStudio.emptySessions', '暂无生图会话，在下方输入提示词即可开始创作。')}
          </div>
        ) : (
          sessions.map(session => {
            const active = session.id === selectedSessionId
            const isEditing = editingId === session.id
            return (
              <div
                key={session.id}
                data-testid={`session-item-${session.id}`}
                className={`group rounded-lg border p-2 transition ${
                  active
                    ? 'border-indigo-300 bg-indigo-50/70'
                    : 'border-transparent hover:border-gray-200 hover:bg-gray-50'
                }`}
              >
                {isEditing ? (
                  <div className="flex items-center gap-1">
                    <input
                      type="text"
                      value={editingTitle}
                      onChange={e => setEditingTitle(e.target.value)}
                      onKeyDown={e => {
                        if (e.key === 'Enter') void commitEdit()
                        if (e.key === 'Escape') setEditingId(null)
                      }}
                      aria-label={t('freeStudio.renameInput', '编辑会话名称')}
                      autoFocus
                      className="min-w-0 flex-1 rounded border border-indigo-400 bg-white px-2 py-1 text-xs text-gray-900 focus:outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => void commitEdit()}
                      className="rounded bg-indigo-600 px-2 py-1 text-[11px] text-white hover:bg-indigo-700"
                    >
                      {t('freeStudio.save', '保存')}
                    </button>
                  </div>
                ) : (
                  <div className="flex items-start justify-between gap-1.5">
                    <button
                      type="button"
                      onClick={() => onSelectSession(session.id)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="truncate text-xs font-semibold text-gray-900">
                        {session.title}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-gray-500">
                        <span>
                          {t('freeStudio.turnCount', '{{count}} 轮', {
                            count: session.turn_count,
                          })}
                        </span>
                        {session.active_count > 0 && (
                          <span className="rounded-full bg-sky-100 px-1.5 py-0.2 text-[10px] font-medium text-sky-700">
                            {t('freeStudio.generatingCount', '生成中 {{count}}', {
                              count: session.active_count,
                            })}
                          </span>
                        )}
                        <span>{formatShortTime(session.updated_at)}</span>
                      </div>
                    </button>
                    <div className="flex shrink-0 items-center gap-0.5">
                      <button
                        type="button"
                        onClick={() => startEdit(session)}
                        aria-label={t('freeStudio.renameSession', '重命名会话 {{title}}', {
                          title: session.title,
                        })}
                        title={t('freeStudio.rename', '重命名')}
                        className="rounded px-1.5 py-0.5 text-[11px] text-gray-500 hover:bg-white hover:text-indigo-700"
                      >
                        {t('freeStudio.rename', '重命名')}
                      </button>
                      <button
                        type="button"
                        onClick={() => onDeleteSession(session.id)}
                        aria-label={t('freeStudio.deleteSession', '删除会话 {{title}}', {
                          title: session.title,
                        })}
                        title={t('freeStudio.delete', '删除')}
                        className="rounded px-1.5 py-0.5 text-[11px] text-gray-400 hover:bg-rose-50 hover:text-rose-600"
                      >
                        {t('freeStudio.delete', '删除')}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )
          })
        )}
      </div>
    </aside>
  )
}
