import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { ReactNode } from 'react'
import type { Store, Task } from '../../types'
import { checkCollectCatalogStore, checkTaobaoOrTmall } from '../mainImageWorkbenchGuide/guideHelpers'
import { badgeStatus } from '../../lib/taskBadge'
import { sellerToolGroups, sellerToolName } from './sellerToolGroups'
import { ShellIcon } from './ShellIcon'

export interface SellerNavigationActions {
  tool: string | null
  recent: Task[]
  loading: boolean
  currentTask: string | null
  scheduled: boolean
  newChat: () => void
  openTool: (id: string) => void
  openTask: (task: Task) => void
  openSchedules: () => void
}

export function SellerNavigation({ actions: a, store, stores, chooseStore, chooseAll, addStore, creation, workspace, openWorkspace, workspaceTree, settings }: {
  actions: SellerNavigationActions; store: Store | null; stores: Store[]; chooseStore: (store: Store) => void; chooseAll: () => void; addStore: () => void; creation: ReactNode; workspace: boolean; openWorkspace: () => void; workspaceTree?: ReactNode; settings: boolean
}) {
  const { t } = useTranslation()
  const [more, setMore] = useState(false)
  const taobao = !store || checkTaobaoOrTmall(store)
  const row = (active = false) => `assistant-nav-row${active ? ' active' : ''}`
  const currentTool = a.tool === 'redraw' ? 'library' : a.tool
  const primaryTools = taobao
    ? ['main-image', 'material', 'video', 'library', 'items']
    : [...(checkCollectCatalogStore(store) ? ['collect-catalog'] : []), 'library', 'free']
  const recent = a.recent.filter(task => !task.schedule_id && (task.store_id || null) === (store?.id || null)).slice(0, 6)
  return <div className="assistant-side-content">
    <div className="assistant-scope">
      <div className="flex items-center justify-between"><label className="assistant-nav-label" htmlFor="assistant-store">{t('storeAssistant.scope')}</label>
        <button data-tour="new-store" type="button" className="assistant-icon-button" aria-label={t('settings.newStore')} title={t('settings.newStore')} onClick={addStore}><ShellIcon name="plus" size={15} /></button></div>
      <div className="assistant-select" data-tour="all-stores"><ShellIcon name="store" size={17} /><select id="assistant-store" value={store?.id || ''} onChange={e => {
        const next = stores.find(s => s.id === e.target.value)
        if (next) chooseStore(next)
        else chooseAll()
      }}>
        <option value="">{t('tasks.allStores')}</option>{stores.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
      </select></div>{creation}
    </div>
    <nav className="assistant-sections" aria-label={t('storeAssistant.navigation')}>
      <button className="assistant-new" type="button" onClick={a.newChat}><ShellIcon name="compose" />{t('storeAssistant.newChat')}</button>
      <button className={row(a.tool === 'history')} type="button" onClick={() => a.openTool('history')}><ShellIcon name="search" />{t('storeAssistant.history')}</button>
      <button className={row(a.scheduled)} type="button" onClick={a.openSchedules}><ShellIcon name="clock" />{t('schedules.scheduledTasks')}</button>
      <button className={row(workspace)} type="button" onClick={openWorkspace}><ShellIcon name="book" />{t('navigation.workspace')}</button>
      <div className="assistant-section-title">{t('storeAssistant.recent')}</div>
      {a.loading ? <div className="assistant-nav-empty">{t('common.loading')}</div> : recent.length ? recent.map(task => <button type="button" key={task.id} className={row(!settings && !workspace && a.currentTask === task.id)} onClick={() => a.openTask(task)} title={task.title}>
        <span className={`assistant-status ${badgeStatus(task)}`} aria-hidden="true" /><span className="min-w-0 flex-1 truncate">{task.title}</span><span className="sr-only">{t(`status.${badgeStatus(task)}`)}</span></button>) : <div className="assistant-nav-empty">{t('storeAssistant.noHistory')}</div>}
      <div data-tour="task-type" className="assistant-section-title">{t('sellerTools.title')}</div>
      {primaryTools.map(id => <button type="button" key={id} data-testid={`nav-tool-${id}`} className={row(currentTool === id)} aria-current={currentTool === id ? 'page' : undefined} onClick={() => a.openTool(id)}>
        <ShellIcon name={id === 'collect-catalog' ? 'book' : id === 'items' ? 'store' : id === 'library' ? 'grid' : 'image'} size={16} />{t(sellerToolName(id))}</button>)}
      <button data-testid="nav-seller-tools" type="button" className={row()} aria-expanded={more} onClick={() => setMore(!more)}><ShellIcon name="down" size={16} />{t(more ? 'storeAssistant.fewerTools' : 'storeAssistant.moreTools')}</button>
      {more && sellerToolGroups.map(group => <div key={group.id}><div className="assistant-nav-label ml-3 mt-2">{t(`storeAssistant.${group.id}`)}</div>
        {group.tools.filter(id => !primaryTools.includes(id) && (taobao || id === 'prices' || (id === 'peers' && checkCollectCatalogStore(store)))).map(id => <button type="button" key={id} className={row(currentTool === id)} onClick={() => a.openTool(id)}>{t(sellerToolName(id))}</button>)}</div>)}
    </nav>
    {workspace && workspaceTree}
  </div>
}
