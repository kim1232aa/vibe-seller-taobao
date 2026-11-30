import { useTranslation } from 'react-i18next'
import type { Store, Task } from '../../types'
import { MainImageWorkbench } from '../../views/MainImageWorkbench'

export interface TasksViewSubTabsProps {
  taskSubTab: 'onetime' | 'scheduled'
  isTaobaoOrTmall: boolean
  isMainImageTab: boolean
  onSelectOnetime: () => void
  onSelectScheduled: () => void
  onSelectMainImage: () => void
  onSelectCollect: () => void
  isCollectTab: boolean
}

export function TasksViewSubTabs({
  taskSubTab,
  isTaobaoOrTmall,
  isMainImageTab,
  onSelectOnetime,
  onSelectScheduled,
  onSelectMainImage,
  onSelectCollect,
  isCollectTab,
}: TasksViewSubTabsProps) {
  const { t } = useTranslation()

  return (
    <div data-tour="task-type" className="flex bg-gray-100 rounded-lg p-0.5 mb-2">
      <button
        onClick={onSelectOnetime}
        className={`flex-1 px-2 py-1 text-xs font-medium rounded-md transition-colors ${
          !isMainImageTab && !isCollectTab && taskSubTab === 'onetime' ? 'bg-white shadow text-gray-900' : 'text-gray-500 hover:text-gray-700'
        }`}
      >
        {t('schedules.oneTimeTasks')}
      </button>
      {isTaobaoOrTmall && (
        <button
          onClick={onSelectMainImage}
          className={`flex-1 px-2 py-1 text-xs font-medium rounded-md transition-colors ${
            isMainImageTab ? 'bg-white shadow text-gray-900' : 'text-gray-500 hover:text-gray-700'
          }`}
        >
          {t('mainImageWorkbench.tabTitle', '主图补齐')}
        </button>
      )}
      {isTaobaoOrTmall && (
        <button
          onClick={onSelectCollect}
          className={`flex-1 px-2 py-1 text-xs font-medium rounded-md transition-colors ${
            isCollectTab ? 'bg-white shadow text-gray-900' : 'text-gray-500 hover:text-gray-700'
          }`}
        >
          {t('collect.tabTitle', '采集')}
        </button>
      )}
      <button
        onClick={onSelectScheduled}
        className={`flex-1 px-2 py-1 text-xs font-medium rounded-md transition-colors ${
          !isMainImageTab && !isCollectTab && taskSubTab === 'scheduled' ? 'bg-white shadow text-gray-900' : 'text-gray-500 hover:text-gray-700'
        }`}
      >
        {t('schedules.scheduledTasks')}
      </button>
    </div>
  )
}

export function MainImageWorkbenchGuide() {
  const { t } = useTranslation()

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
      <div className="text-xs text-gray-500 leading-relaxed">
        {t('mainImageWorkbench.guideHint', '请在右侧工作台管理商品主图缺失与补齐状态。')}
      </div>
    </div>
  )
}

export function StoreMainImageWorkbenchPane({
  selectedStore,
  tasks,
  selectTask,
  setTaskSubTab,
  onClose,
}: {
  selectedStore: Store
  tasks: Task[]
  selectTask: (t: Task) => void
  setTaskSubTab: (tab: 'onetime' | 'scheduled') => void
  onClose: () => void
}) {
  return (
    <MainImageWorkbench
      key={selectedStore.id}
      store={selectedStore}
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
