import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'
import type { AuthUser, Store, Task } from '../../types'
import { MainImageWorkbench } from '../../views/MainImageWorkbench'
import { MaterialCenterWorkbench } from '../../views/MaterialCenterWorkbench'

export interface TasksViewSubTabsProps {
  taskSubTab: 'onetime' | 'scheduled'
  isTaobaoOrTmall: boolean
  isMainImageTab: boolean
  isMaterialCenterTab?: boolean
  isBuyerShowTab?: boolean
  isVideoStudioTab?: boolean
  onSelectOnetime: () => void
  onSelectScheduled: () => void
  onSelectMainImage: () => void
  onSelectMaterialCenter?: () => void
  onSelectCollect: () => void
  onSelectBuyerShow?: () => void
  onSelectVideoStudio?: () => void
  isCollectTab: boolean
}

export function TasksViewSubTabs({
  taskSubTab,
  isTaobaoOrTmall,
  isMainImageTab,
  isMaterialCenterTab = false,
  isBuyerShowTab = false,
  isVideoStudioTab = false,
  onSelectOnetime,
  onSelectScheduled,
  onSelectMainImage,
  onSelectMaterialCenter,
  onSelectCollect,
  onSelectBuyerShow,
  onSelectVideoStudio,
  isCollectTab,
}: TasksViewSubTabsProps) {
  const { t } = useTranslation()
  const hasCreativeTab = isMainImageTab || isMaterialCenterTab || isCollectTab || isBuyerShowTab || isVideoStudioTab
  const isOnetimeActive = !hasCreativeTab && taskSubTab === 'onetime'
  const isScheduledActive = !hasCreativeTab && taskSubTab === 'scheduled'
  const tabClass = (active: boolean) =>
    `px-2 py-1.5 text-xs font-medium rounded-md transition-colors whitespace-nowrap truncate text-center ${
      active
        ? 'bg-white shadow-sm text-indigo-700 font-semibold'
        : 'text-gray-500 hover:text-gray-700'
    }`
  const toolClass = (active: boolean) =>
    `px-1.5 py-2 text-xs font-medium rounded-md border transition-colors whitespace-nowrap truncate text-center ${
      active
        ? 'bg-indigo-50 border-indigo-200 text-indigo-700 font-semibold'
        : 'bg-white border-gray-200 text-gray-600 hover:border-indigo-200 hover:text-indigo-600'
    }`
  const tools = [
    { key: 'mainImage', active: isMainImageTab, onClick: onSelectMainImage, label: t('mainImageWorkbench.tabTitle', '主图补齐') },
    onSelectMaterialCenter && { key: 'materialCenter', active: isMaterialCenterTab, onClick: onSelectMaterialCenter, label: t('materialCenter.tabTitle', '素材中心') },
    { key: 'collect', active: isCollectTab, onClick: onSelectCollect, label: t('collect.tabTitle', '采集') },
    onSelectBuyerShow && { key: 'buyerShow', active: isBuyerShowTab, onClick: onSelectBuyerShow, label: t('buyerShow.tabTitle', '买家秀') },
    onSelectVideoStudio && { key: 'videoStudio', active: isVideoStudioTab, onClick: onSelectVideoStudio, label: t('videoStudio.tabTitle', '主图视频') },
  ].filter((tool): tool is { key: string; active: boolean; onClick: () => void; label: string } => Boolean(tool))

  return (
    <div data-tour="task-type" className="mb-2.5 space-y-2">
      <div className="bg-gray-100 rounded-lg p-1 grid grid-cols-2 gap-1">
        <button
          onClick={onSelectOnetime}
          className={tabClass(isOnetimeActive)}
        >
          {t('schedules.oneTimeTasks')}
        </button>
        <button
          onClick={onSelectScheduled}
          className={tabClass(isScheduledActive)}
        >
          {t('schedules.scheduledTasks')}
        </button>
      </div>
      {isTaobaoOrTmall && (
        <div data-testid="taobao-tool-tabs" className="grid grid-cols-3 gap-1.5">
          {tools.map(tool => (
            <button
              key={tool.key}
              data-testid={`taobao-tool-${tool.key}`}
              onClick={tool.onClick}
              className={toolClass(tool.active)}
            >
              {tool.label}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

export function MainImageWorkbenchGuide({
  store,
  onOpenCollect,
  onOpenTasks,
}: {
  store?: Store
  onOpenCollect?: () => void
  onOpenTasks?: () => void
} = {}) {
  const { t } = useTranslation()
  const [launching, setLaunching] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const handleOpenBrowser = async () => {
    if (!store || launching) return
    setLaunching(true)
    setNotice(null)
    try {
      await api.post(`/api/stores/${store.id}/browser/start?open_home=1`)
      setNotice(t('taobaoQuick.browserStarted', '已启动该店铺浏览器，如未登录请在弹出的窗口中扫码或登录千牛。'))
    } catch (err) {
      setNotice(err instanceof Error ? err.message : t('taobaoQuick.browserStartFailed', '启动店铺浏览器失败'))
    } finally {
      setLaunching(false)
    }
  }

  return (
    <div className="p-4 space-y-3">
      <div className="p-3 bg-indigo-50/70 rounded-lg border border-indigo-100 text-xs text-indigo-900">
        <div className="font-medium mb-1">{t('mainImageWorkbench.guideTitle', '3:4 主图补齐流程')}</div>
        <ol className="list-decimal list-inside space-y-1 text-indigo-700">
          <li>{t('mainImageWorkbench.step1', '缺图盘点')}</li>
          <li>{t('mainImageWorkbench.step2', '生成 3:4 主图')}</li>
          <li>{t('mainImageWorkbench.step3', 'AI 智能审核')}</li>
          <li>{t('mainImageWorkbench.step4', '人工看图确认')}</li>
          <li>{t('mainImageWorkbench.step5', '补到千牛商品')}</li>
          <li>{t('mainImageWorkbench.step6', '千牛回读验证')}</li>
        </ol>
      </div>

      {store && (
        <div className="p-3 bg-white rounded-lg border border-gray-200 space-y-2">
          <div className="text-xs font-medium text-gray-800">{t('taobaoQuick.storeShortcuts', '店铺快捷操作')}</div>
          <button
            type="button"
            onClick={handleOpenBrowser}
            disabled={launching}
            className="w-full px-2.5 py-1.5 text-xs font-medium rounded-md border border-indigo-300 bg-indigo-50 text-indigo-700 hover:bg-indigo-100 disabled:opacity-50 text-left"
          >
            {launching
              ? t('taobaoQuick.launchingBrowser', '正在启动浏览器…')
              : t('taobaoQuick.openBrowser', '打开店铺浏览器 / 登录千牛')}
          </button>
          {onOpenCollect && (
            <button
              type="button"
              onClick={onOpenCollect}
              className="w-full px-2.5 py-1.5 text-xs font-medium rounded-md border border-gray-200 bg-gray-50 text-gray-700 hover:bg-gray-100 text-left"
            >
              {t('taobaoQuick.gotoCollect', '前往商品采集与发布 →')}
            </button>
          )}
          {onOpenTasks && (
            <button
              type="button"
              onClick={onOpenTasks}
              className="w-full px-2.5 py-1.5 text-xs font-medium rounded-md border border-gray-200 bg-gray-50 text-gray-700 hover:bg-gray-100 text-left"
            >
              {t('taobaoQuick.gotoQuickHub', '查看千牛运营专家技能 →')}
            </button>
          )}
          {notice && <p className="text-[11px] text-gray-600 leading-relaxed">{notice}</p>}
        </div>
      )}

      <div className="text-xs text-gray-500 leading-relaxed">
        {t('mainImageWorkbench.guideHint', '请在右侧工作台管理商品主图缺失与补齐状态。')}
      </div>
    </div>
  )
}

export function StoreMainImageWorkbenchPane({
  selectedStore,
  currentUser,
  tasks,
  selectTask,
  setTaskSubTab,
  onClose,
}: {
  selectedStore: Store
  currentUser: Pick<AuthUser, 'id' | 'role'>
  tasks: Task[]
  selectTask: (t: Task) => void
  setTaskSubTab: (tab: 'onetime' | 'scheduled') => void
  onClose: () => void
}) {
  return (
    <MainImageWorkbench
      key={selectedStore.id}
      store={selectedStore}
      currentUser={currentUser}
      onOpenTask={(taskId) => {
        const t = tasks.find(x => x.id === taskId)
        if (t) {
          onClose()
          setTaskSubTab('onetime')
          selectTask(t)
        }
      }}
    />
  )
}

export function MaterialCenterGuide({
  store,
  onOpenMainImage,
  onOpenTasks,
}: {
  store?: Store
  onOpenMainImage?: () => void
  onOpenTasks?: () => void
}) {
  const [launching, setLaunching] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const handleOpenBrowser = async () => {
    if (!store || launching) return
    setLaunching(true)
    setNotice(null)
    try {
      await api.post(`/api/stores/${store.id}/browser/start?open_home=1`)
      setNotice('已启动该店铺浏览器，如未登录请在弹出窗口中登录千牛。')
    } catch (err) {
      setNotice(err instanceof Error ? err.message : '启动店铺浏览器失败')
    } finally {
      setLaunching(false)
    }
  }

  return (
    <div className="p-4 space-y-3 text-xs">
      <div className="p-3 bg-indigo-50/70 rounded-lg border border-indigo-100 text-indigo-900">
        <div className="font-medium mb-1">商品素材中心（独立工作台）</div>
        <ol className="list-decimal list-inside space-y-1 text-indigo-700">
          <li>按商品 ID 定向同步千牛基础素材</li>
          <li>挑干净参考主图（自动避开多字规格图）</li>
          <li>生成白底图并自动提纯 RGB(255)</li>
          <li>一键提取真 Alpha 透明 PNG、生成场景图与卖点文案</li>
          <li>AI + 人工看图确认后一键补到千牛并自动核验</li>
        </ol>
      </div>
      <div className="p-3 bg-white rounded-lg border border-gray-200 space-y-2">
        {store && (
          <button
            type="button"
            onClick={handleOpenBrowser}
            disabled={launching}
            className="w-full px-2.5 py-1.5 text-xs font-medium rounded-md border border-indigo-300 bg-indigo-50 text-indigo-700 hover:bg-indigo-100 disabled:opacity-50 text-left"
          >
            {launching ? '正在启动浏览器…' : '打开店铺浏览器 / 登录千牛'}
          </button>
        )}
        {onOpenMainImage && (
          <button
            type="button"
            onClick={onOpenMainImage}
            className="w-full px-2.5 py-1.5 text-xs font-medium rounded-md border border-gray-200 bg-gray-50 text-gray-700 hover:bg-gray-100 text-left"
          >
            前往 3:4 主图补齐 →
          </button>
        )}
        {onOpenTasks && (
          <button
            type="button"
            onClick={onOpenTasks}
            className="w-full px-2.5 py-1.5 text-xs font-medium rounded-md border border-gray-200 bg-gray-50 text-gray-700 hover:bg-gray-100 text-left"
          >
            返回任务列表 →
          </button>
        )}
        {notice && <p className="text-[11px] text-gray-600 leading-relaxed">{notice}</p>}
      </div>
    </div>
  )
}

export function StoreMaterialCenterWorkbenchPane({
  selectedStore,
}: {
  selectedStore: Store
}) {
  return <MaterialCenterWorkbench key={selectedStore.id} store={selectedStore} />
}
