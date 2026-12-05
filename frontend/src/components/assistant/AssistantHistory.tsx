import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Task } from '../../types'
import { StatusBadge } from '../ui/StatusBadge'
import { MobileMenuButton } from '../MobileMenuButton'
import { ShellIcon } from './ShellIcon'

export function AssistantHistory({ tasks, loading, select, mobile, openNav, storeName }: {
  tasks: Task[]; loading: boolean; select: (task: Task) => void; mobile: boolean; openNav: () => void; storeName?: string
}) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const needle = query.trim().toLocaleLowerCase()
  const matches = tasks.filter(task => !task.schedule_id && `${task.title} ${task.description || ''}`.toLocaleLowerCase().includes(needle))
  return <main className="flex min-h-0 min-w-0 flex-1 flex-col bg-white">
    <header className="assistant-topbar">{mobile && <MobileMenuButton label={t('common.menu')} onClick={openNav} />}
      <ShellIcon name="chat" /><span>{storeName || t('storeAssistant.crossStore')}</span><span aria-hidden="true">/</span>{t('storeAssistant.history')}
    </header>
    <section className="mx-auto flex w-full max-w-5xl min-h-0 flex-col gap-4 p-4 sm:p-8">
      <h1 className="text-2xl font-semibold">{t('storeAssistant.history')}</h1>
      <label className="flex items-center gap-2 rounded-xl border border-gray-300 px-3 py-2"><ShellIcon name="search" /><input type="search" className="min-w-0 flex-1 text-sm" aria-label={t('storeAssistant.search')} placeholder={t('storeAssistant.search')} value={query} onChange={e => setQuery(e.target.value)} /></label>
      <div className="overflow-y-auto">{loading ? <p role="status">{t('common.loading')}</p> : matches.length ? matches.map(task => <button type="button" key={task.id} onClick={() => select(task)} className="flex w-full items-center gap-3 rounded-lg border-b border-gray-100 px-2 py-3 text-left hover:bg-gray-50"><span className="min-w-0 flex-1 truncate">{task.title}</span><StatusBadge task={task} /></button>) : <p className="text-sm text-gray-500">{t(needle ? 'storeAssistant.noMatches' : 'storeAssistant.noHistory')}</p>}</div>
    </section>
  </main>
}
