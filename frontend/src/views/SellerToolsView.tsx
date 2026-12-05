import { lazy, Suspense } from 'react'
import { useNavigate, useRouterState } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { checkCollectCatalogStore, checkTaobaoOrTmall } from '../components/mainImageWorkbenchGuide/guideHelpers'
import { MobileMenuButton } from '../components/MobileMenuButton'
import { sellerToolName } from '../components/assistant/sellerToolGroups'
import { ShellIcon } from '../components/assistant/ShellIcon'
import type { RedrawHandoff } from '../components/imageLibrary/types'
import type { AuthUser, Store } from '../types'
import { sellerToolTarget, taskTarget } from '../lib/route'

const Gallery = lazy(() => import('../components/imageLibrary').then(m => ({ default: m.ImageLibraryWorkbench })))
const FreeStudio = lazy(() => import('../components/freeStudio').then(m => ({ default: m.FreeStudioWorkbench })))
const Redraw = lazy(() => import('../components/imageLibrary/LibraryRedraw').then(m => ({ default: m.LibraryRedraw })))
const Detail = lazy(() => import('../components/detailStudio').then(m => ({ default: m.DetailStudioWorkbench })))
const Items = lazy(() => import('../components/itemManage/ItemManagePanel').then(m => ({ default: m.ItemManagePanel })))
const Marketing = lazy(() => import('../components/marketing').then(m => ({ default: m.MarketingPanel })))
const Prices = lazy(() => import('../components/priceWatch/PriceWatchPanel').then(m => ({ default: m.PriceWatchPanel })))
const Peers = lazy(() => import('../components/competitor/PeersWorkbench').then(m => ({ default: m.PeersWorkbench })))
const Collect = lazy(() => import('../components/competitor/CrossPlatformCollectCard').then(m => ({ default: m.CrossPlatformCollectCard })))
const CollectCatalog = lazy(() => import('../components/collectCatalog').then(m => ({ default: m.CollectCatalogPanel })))
const Video = lazy(() => import('./VideoStudioWorkbench').then(m => ({ default: m.VideoStudioWorkbench })))
const MainImages = lazy(() => import('./MainImageWorkbench').then(m => ({ default: m.MainImageWorkbench })))
const Materials = lazy(() => import('./MaterialCenterWorkbench').then(m => ({ default: m.MaterialCenterWorkbench })))
const MerchantMedia = lazy(() => import('../components/merchantMedia/MerchantMediaPanel').then(m => ({ default: m.MerchantMediaPanel })))
const Lifestyle = lazy(() => import('./BuyerShowWorkbench').then(m => ({ default: m.BuyerShowWorkbench })))
const Listing = lazy(() => import('../components/collect/CollectItemPane').then(m => ({ default: m.CollectItemPane })))
const Skills = lazy(() => import('../components/tasks/TaobaoQuickActions').then(m => ({ default: m.TaobaoQuickActions })))

export function SellerToolsView({ tool, storeId, stores, mobile, openNav, startSkill, currentUser }: {
  tool: string; storeId: string | null; stores: Store[]; mobile: boolean; openNav: () => void; startSkill: (prompt?: string) => void
  currentUser: Pick<AuthUser, 'id' | 'role'>
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const hash = useRouterState({ select: state => state.location.hash })
  const search = useRouterState({ select: state => state.location.search })
  const itemId = typeof search.item === 'string' ? search.item : undefined
  const projectId = typeof search.project === 'string' ? search.project : undefined
  const eligible = stores.filter(checkTaobaoOrTmall)
  const store = stores.find(s => s.id === storeId)
  const canTakeOver = currentUser.role !== 'ai_bot'
  const chooseTool = (id: string) => void navigate(sellerToolTarget(id, storeId))
  const redraw = (handoff: RedrawHandoff, free = false) => navigate({
    ...sellerToolTarget(free || handoff.target === 'free_studio' ? 'free' : 'redraw', handoff.store_id || storeId),
    hash: handoff.image_id,
  })
  function content() {
    const pick = <p className="p-5 text-sm text-gray-600">{t('storeAssistant.pickStore')}</p>
    if (storeId && !store) return pick
    switch (tool) {
      case 'main-image': return store && checkTaobaoOrTmall(store) ? <MainImages store={store} currentUser={currentUser} initialItemId={itemId} onOpenTask={id => void navigate(taskTarget(store.id, id))} onOpenVideoStudio={(itemId, projectId) => void navigate({ to: '/stores/$storeId/tools/$tool', params: { storeId: store.id, tool: 'video' }, search: { item: itemId, project: projectId } })} /> : pick
      case 'material': return store && checkTaobaoOrTmall(store) ? <Materials store={store} /> : pick
      case 'media-space': return store && checkTaobaoOrTmall(store) ? <div className="p-4"><MerchantMedia storeId={store.id} /></div> : pick
      case 'buyershow': return <Lifestyle store={store} />
      case 'listing': return <Listing stores={eligible} selectedStore={store} canTakeOver={canTakeOver} />
      case 'skills': return store && checkTaobaoOrTmall(store) ? <Skills store={store} onOpenMainImage={() => chooseTool('main-image')} onOpenBuyerShow={() => chooseTool('buyershow')} onOpenMaterialCenter={() => chooseTool('material')} onOpenVideoStudio={() => chooseTool('video')} onOpenCollect={() => chooseTool('listing')} onStartSkillTask={startSkill} /> : pick
      case 'library': return <Gallery initialStoreId={storeId || ''} onRedraw={item => redraw(item)} onFreeRedraw={item => redraw(item, true)} />
      case 'free': return hash ? <Redraw imageId={hash} free /> : <FreeStudio />
      case 'redraw': return hash ? <Redraw imageId={hash} free={false} /> : <p>{t('sellerTools.pickImage')}</p>
      case 'detail': return <Detail store={store} className="p-4" />
      case 'video': return <Video store={store} itemId={itemId} projectId={projectId} onBackToImages={store ? itemId => void navigate({ to: '/stores/$storeId/tools/$tool', params: { storeId: store.id, tool: 'main-image' }, search: { item: itemId } }) : undefined} />
      case 'items': return store && checkTaobaoOrTmall(store) ? <Items storeId={store.id} /> : pick
      case 'marketing': return <Marketing initialStoreId={storeId || undefined} />
      case 'peers': return <Peers stores={stores} storeId={storeId} canTakeOver={canTakeOver} />
      case 'prices': return <Prices />
      case 'collect': return <Collect stores={eligible} storeId={storeId} canTakeOver={canTakeOver} className="p-4" />
      case 'collect-catalog': return !store || checkCollectCatalogStore(store) ? <CollectCatalog stores={stores.filter(checkCollectCatalogStore)} storeId={storeId} canTakeOver={canTakeOver} className="p-4" /> : pick
      default: return <p className="p-4">{t('sellerTools.pickTool')}</p>
    }
  }
  return <main className="flex min-h-0 min-w-0 flex-1 flex-col bg-gray-50" data-testid="seller-tools">
    <header className="assistant-topbar">{mobile && <MobileMenuButton onClick={openNav} label={t('common.menu')} />}<ShellIcon name="store" size={17} /><span className="truncate">{store?.name || t('tasks.allStores')}</span><span aria-hidden="true">/</span><h1 className="truncate font-semibold">{t(sellerToolName(tool), { defaultValue: t('sellerTools.title') })}</h1></header>
    <div className="min-h-0 flex-1 overflow-auto" key={`${tool}/${storeId || ''}/${hash}/${itemId || ''}/${projectId || ''}`}><Suspense fallback={<p role="status" className="p-4">{t('common.loading')}</p>}>{content()}</Suspense></div>
  </main>
}
