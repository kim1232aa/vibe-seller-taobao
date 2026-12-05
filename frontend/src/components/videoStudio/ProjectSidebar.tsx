import { useState } from 'react'
import type {
  AspectRatio,
  StudioCatalog,
  VideoProject,
} from '../../videoStudioTypes'

export interface ProjectSidebarProps {
  projects: VideoProject[]
  selectedId: string | null
  catalog: StudioCatalog | null
  busy: boolean
  scanning: boolean
  itemId?: string
  onSelect: (project: VideoProject) => void
  onCreate: (payload: {
    title: string
    product_name: string
    selling_points: string[]
    aspect_ratio: AspectRatio
    style: string
    strategy_id: string
    preset_slot_id: string
    item_id?: string
  }) => Promise<void>
  onDelete: (projectId: string) => Promise<void>
  onScanRecovery: () => Promise<void>
}

const STATUS_BADGE: Record<string, { label: string; cls: string }> = {
  draft: { label: '新建草稿', cls: 'bg-gray-100 text-gray-700' },
  images_confirmed: { label: '图片已确认', cls: 'bg-sky-100 text-sky-800' },
  script_ready: { label: '分镜待确认', cls: 'bg-amber-100 text-amber-800' },
  script_confirmed: { label: '文案已确认', cls: 'bg-indigo-100 text-indigo-800' },
  tts_ready: { label: '配音已就绪', cls: 'bg-violet-100 text-violet-800' },
  video_ready: { label: '视频已合成', cls: 'bg-blue-100 text-blue-800' },
  draft_ready: { label: '草稿已生成', cls: 'bg-teal-100 text-teal-800' },
  completed: { label: '已完成确认', cls: 'bg-emerald-100 text-emerald-800' },
  running: { label: '执行中', cls: 'bg-indigo-600 text-white' },
  paused_interrupted: { label: '中断待恢复', cls: 'bg-orange-100 text-orange-800' },
  failed: { label: '失败待处理', cls: 'bg-rose-100 text-rose-800' },
}

export function ProjectSidebar({
  projects,
  selectedId,
  catalog,
  busy,
  scanning,
  itemId,
  onSelect,
  onCreate,
  onDelete,
  onScanRecovery,
}: ProjectSidebarProps) {
  const [title, setTitle] = useState('')
  const [sellingPointsText, setSellingPointsText] = useState('')
  const [aspectRatio, setAspectRatio] = useState<AspectRatio>('3:4')
  const [style, setStyle] = useState('现代极简商业风')
  const [strategyId, setStrategyId] = useState('auto')
  const [presetSlotId, setPresetSlotId] = useState('main_01')

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanTitle = title.trim()
    if (!cleanTitle) return
    const points = sellingPointsText
      .split(/[,，\n]+/)
      .map(s => s.trim())
      .filter(Boolean)
    await onCreate({
      title: cleanTitle,
      product_name: cleanTitle,
      selling_points: points,
      aspect_ratio: aspectRatio,
      style,
      strategy_id: strategyId,
      preset_slot_id: presetSlotId,
      item_id: itemId,
    })
    setTitle('')
    setSellingPointsText('')
  }

  return (
    <aside className="w-full lg:w-72 shrink-0 bg-white border border-gray-200 rounded-xl p-3 flex flex-col gap-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-xs font-semibold text-gray-800">视频项目空间</h2>
        <button
          type="button"
          data-testid="vs-scan-recovery-btn"
          disabled={scanning || busy}
          onClick={() => void onScanRecovery()}
          className="px-2 py-1 text-[11px] font-medium rounded border border-amber-300 bg-amber-50 text-amber-800 hover:bg-amber-100 disabled:opacity-50"
        >
          {scanning ? '扫描中…' : '扫描未完成项目'}
        </button>
      </div>

      <form onSubmit={e => void handleSubmit(e)} className="space-y-2 p-2.5 rounded-lg bg-gray-50 border border-gray-200">
        <div className="text-[11px] font-medium text-gray-700">新建主图视频项目</div>
        {itemId && (
          <div className="text-[11px] text-indigo-700 bg-indigo-50 border border-indigo-200 rounded px-2 py-1" data-testid="vs-from-item-hint">
            从商品 {itemId} 创建，成片将回写到这件商品
          </div>
        )}
        <input
          type="text"
          data-testid="vs-new-project-title"
          value={title}
          onChange={e => setTitle(e.target.value)}
          placeholder="商品名称 / 项目标题"
          className="w-full px-2.5 py-1.5 text-xs bg-white border border-gray-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />
        <input
          type="text"
          data-testid="vs-new-project-points"
          value={sellingPointsText}
          onChange={e => setSellingPointsText(e.target.value)}
          placeholder="核心卖点（逗号分隔，可选）"
          className="w-full px-2.5 py-1.5 text-xs bg-white border border-gray-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />
        <div className="grid grid-cols-2 gap-1.5">
          <select
            aria-label="新项目画幅"
            data-testid="vs-new-project-ratio"
            value={aspectRatio}
            onChange={e => setAspectRatio(e.target.value as AspectRatio)}
            className="px-2 py-1 text-[11px] bg-white border border-gray-300 rounded-md"
          >
            <option value="3:4">3:4 主图竖屏</option>
            <option value="1:1">1:1 主图方图</option>
            <option value="9:16">9:16 竖屏</option>
          </select>
          <select
            aria-label="新项目拍摄风格"
            value={style}
            onChange={e => setStyle(e.target.value)}
            className="px-2 py-1 text-[11px] bg-white border border-gray-300 rounded-md"
          >
            {(catalog?.styles ?? [{ name: '现代极简商业风' }]).map(s => (
              <option key={s.name} value={s.name}>
                {s.name}
              </option>
            ))}
          </select>
        </div>
        <div className="grid grid-cols-2 gap-1.5">
          <select
            aria-label="新项目策略"
            value={strategyId}
            onChange={e => setStrategyId(e.target.value)}
            className="px-2 py-1 text-[11px] bg-white border border-gray-300 rounded-md"
          >
            <option value="auto">智能匹配策略</option>
            {(catalog?.strategies ?? []).map(c => (
              <option key={c.id} value={c.id}>
                #{c.num} {c.hook}
              </option>
            ))}
          </select>
          <select
            aria-label="新项目预设槽位"
            value={presetSlotId}
            onChange={e => setPresetSlotId(e.target.value)}
            className="px-2 py-1 text-[11px] bg-white border border-gray-300 rounded-md"
          >
            {(catalog?.presets ?? [{ slot_id: 'main_01', title: '主图01_营销爆款首图' }]).map(p => (
              <option key={p.slot_id} value={p.slot_id}>
                {p.title}
              </option>
            ))}
          </select>
        </div>
        <button
          type="submit"
          data-testid="vs-create-project-btn"
          disabled={busy || !title.trim()}
          className="w-full py-1.5 text-xs font-medium text-white bg-indigo-600 rounded-md hover:bg-indigo-700 disabled:opacity-50"
        >
          ＋ 创建视频项目
        </button>
      </form>

      <div className="space-y-1.5 overflow-y-auto max-h-[540px]">
        {projects.length === 0 ? (
          <div className="text-xs text-gray-400 text-center py-6">
            暂无视频项目，请先新建项目
          </div>
        ) : (
          projects.map(p => {
            const badge = STATUS_BADGE[p.status] ?? { label: p.status, cls: 'bg-gray-100 text-gray-700' }
            const selected = p.id === selectedId
            return (
              <div
                key={p.id}
                className={`p-2.5 rounded-lg border transition-colors ${
                  selected
                    ? 'border-indigo-500 bg-indigo-50/70'
                    : 'border-gray-200 bg-white hover:bg-gray-50'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <button
                    type="button"
                    data-testid={`vs-project-item-${p.id}`}
                    onClick={() => onSelect(p)}
                    className="text-left min-w-0 flex-1"
                  >
                    <div className="text-xs font-semibold text-gray-900 truncate">
                      {p.title}
                    </div>
                    <div className="flex items-center gap-1.5 mt-1 flex-wrap">
                      <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${badge.cls}`}>
                        {badge.label}
                      </span>
                      <span className="text-[10px] text-gray-500">{p.aspect_ratio}</span>
                      <span className="text-[10px] text-gray-400">{p.assets.length}图</span>
                    </div>
                  </button>
                  <button
                    type="button"
                    aria-label={`删除项目 ${p.title}`}
                    disabled={busy}
                    onClick={() => void onDelete(p.id)}
                    className="text-[11px] text-gray-400 hover:text-rose-600 px-1"
                  >
                    ✕
                  </button>
                </div>
              </div>
            )
          })
        )}
      </div>
    </aside>
  )
}
