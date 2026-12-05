import type { Store } from '../../types'
import { BuyerShowWorkbench } from '../../views/BuyerShowWorkbench'
import { VideoStudioWorkbench } from '../../views/VideoStudioWorkbench'

const GUIDES = {
  buyershow: {
    title: 'AI 买家秀工作流程',
    steps: ['上传商品参考图', 'AI 反推真实居家场景', '27:16 一次生成同场景三联图', '自动切成 3 张 9:16 连拍图', '人工确认后导出 ZIP'],
  },
  videoStudio: {
    title: '淘宝主图视频工作流程',
    steps: ['选择已确认的商品图', '生成营销分镜与口播', '人工确认脚本', '生成配音字幕与短视频', '人工确认后一键发布到千牛（或导出草稿 ZIP）'],
  },
} as const

export function CreativeWorkbenchGuide({ kind }: { kind: keyof typeof GUIDES }) {
  const guide = GUIDES[kind]
  return (
    <div className="p-4 space-y-3 text-xs">
      <div className="p-3 bg-indigo-50/70 rounded-lg border border-indigo-100 text-indigo-900">
        <div className="font-medium mb-1">{guide.title}</div>
        <ol className="list-decimal list-inside space-y-1 text-indigo-700">
          {guide.steps.map(step => <li key={step}>{step}</li>)}
        </ol>
      </div>
      <p className="text-gray-500 leading-relaxed">在右侧工作台操作；失败或中断会保留已完成的中间产物。</p>
    </div>
  )
}

export function StoreCreativeWorkbenchPane({
  kind,
  selectedStore,
}: {
  kind: keyof typeof GUIDES
  selectedStore: Store
}) {
  if (kind === 'buyershow') return <BuyerShowWorkbench key={selectedStore.id} store={selectedStore} />
  return <VideoStudioWorkbench key={selectedStore.id} store={selectedStore} />
}
