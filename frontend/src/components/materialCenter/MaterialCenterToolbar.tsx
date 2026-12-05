import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { modelAspectFeedback } from '../mainImageWorkbench/modelAspectFeedback'
import type { Main34AiModels } from '../../api'
import { modelOptionLabel, reviewModelOptions } from '../mainImageWorkbench/workbenchOptions'
import type { MaterialCenterCounts, MaterialTypeKey } from '../../materialCenterTypes'

export interface MaterialCenterToolbarProps {
  storeName: string
  lastSyncedText: string
  syncQuery: string
  setSyncQuery: (val: string) => void
  syncing: boolean
  loading: boolean
  openingBrowser: boolean
  captchaBusy: boolean
  counts: MaterialCenterCounts
  missingFilter: string
  setMissingFilter: (val: string) => void
  shelfFilter: string
  setShelfFilter: (val: string) => void
  searchQuery: string
  setSearchQuery: (val: string) => void
  selectedCount: number
  batchBusy: boolean
  aiModel: string
  setAiModel: (val: string) => void
  reviewModel: string
  setReviewModel: (val: string) => void
  aiModels: Main34AiModels | null
  modelsLoading: boolean
  onRefreshModels: () => void
  onOpenBrowser: () => void
  onSolveCaptcha: () => void
  onSyncTargeted: () => void
  onSyncPage: () => void
  onBatchGenerate: (types: MaterialTypeKey[]) => void
  onBatchRedoAll?: (types: MaterialTypeKey[]) => void
  onBatchCopy: () => void
  onBatchApprove: () => void
  onBatchWriteback: () => void
  onClearSelection: () => void
  creativeOptions?: ReactNode
}

export function MaterialCenterToolbar(p: MaterialCenterToolbarProps) {
  const { t } = useTranslation()
  const model = p.aiModel || p.aiModels?.default_generation_model
  const square = modelAspectFeedback(t, model, '1:1'), portrait = modelAspectFeedback(t, model, '3:4')
  const filters = [
    { key: 'all', label: `全部 (${p.counts.total})` },
    { key: 'white_bg', label: `缺白底 (${p.counts.missing_white_bg})` },
    { key: 'transparent', label: `缺透明 (${p.counts.missing_transparent})` },
    { key: 'scene', label: `缺场景 (${p.counts.missing_scene})` },
    { key: 'copy', label: `缺卖点 (${p.counts.missing_copy})` },
    { key: 'pending_human_review', label: `待看图 (${p.counts.pending_human_review})` },
    { key: 'ready', label: `已确认 (${p.counts.ready})` },
    { key: 'done', label: `千牛已有 (${p.counts.done})` },
  ]

  const reviewOpts = reviewModelOptions(
    p.aiModels?.review_models,
    p.aiModels?.provider_names,
    p.aiModels?.model_labels,
  )

  return (
    <div className="bg-white border-b border-gray-200 p-4 space-y-3 shrink-0">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold text-gray-900">商品素材中心工作台</h1>
          <p className="text-xs text-gray-500 mt-0.5">
            店铺：{p.storeName} · 白底图 / 真透明 PNG / 场景图 / 卖点文案（支持一键补到千牛并核验）· 上次同步 {p.lastSyncedText}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={p.onOpenBrowser}
            disabled={p.openingBrowser}
            className="px-3 py-1.5 text-xs font-medium bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50 disabled:opacity-50"
          >
            {p.openingBrowser ? '启动中…' : '打开浏览器'}
          </button>
          <button
            type="button"
            onClick={p.onSolveCaptcha}
            disabled={p.captchaBusy}
            className="px-3 py-1.5 text-xs font-medium bg-white border border-blue-300 text-blue-700 rounded-lg hover:bg-blue-50 disabled:opacity-50"
          >
            {p.captchaBusy ? '等待滑块…' : '过验证'}
          </button>
          <a
            href="https://myseller.taobao.com/home.htm/material-center/material-management"
            target="_blank"
            rel="noreferrer"
            className="px-3 py-1.5 text-xs font-medium bg-white border border-gray-300 text-gray-700 rounded-lg hover:bg-gray-50"
          >
            千牛素材中心 ↗
          </a>
        </div>
      </div>

      {/* Targeted sync strip: ID search or single-page pull (never blind 62-page scan) */}
      <div className="flex flex-wrap items-center gap-2 bg-indigo-50/70 border border-indigo-200 rounded-lg p-2.5">
        <span className="text-xs font-medium text-indigo-950 whitespace-nowrap">从千牛定向同步：</span>
        <input
          type="text"
          data-testid="mc-sync-query-input"
          value={p.syncQuery}
          onChange={e => p.setSyncQuery(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter') p.onSyncTargeted()
          }}
          placeholder="输入商品 ID 或标题关键词（低频单品直查）"
          className="w-64 sm:w-80 px-2.5 py-1 text-xs bg-white border border-indigo-200 rounded focus:outline-none focus:ring-1 focus:ring-indigo-500"
        />
        <button
          type="button"
          data-testid="mc-sync-btn"
          disabled={p.syncing}
          onClick={p.onSyncTargeted}
          className="px-3 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50 whitespace-nowrap"
        >
          {p.syncing ? '同步中…' : '查单品同步'}
        </button>
        <button
          type="button"
          disabled={p.syncing}
          onClick={p.onSyncPage}
          className="px-3 py-1 text-xs font-medium bg-white border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50 disabled:opacity-50 whitespace-nowrap"
        >
          同步当前第 1 页（10 条）
        </button>
      </div>

      {/* Filters & local search */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {filters.map(f => (
            <button
              key={f.key}
              type="button"
              onClick={() => p.setMissingFilter(f.key)}
              className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors whitespace-nowrap ${
                p.missingFilter === f.key
                  ? 'bg-indigo-600 text-white'
                  : 'bg-gray-100 text-gray-600 hover:bg-gray-200'
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <input
            type="text"
            value={p.searchQuery}
            onChange={e => p.setSearchQuery(e.target.value)}
            placeholder="过滤已同步列表：ID / 标题"
            className="w-52 px-2.5 py-1 text-xs bg-gray-50 border border-gray-300 rounded-md focus:outline-none focus:ring-1 focus:ring-indigo-500"
          />
          <select
            value={p.shelfFilter}
            onChange={e => p.setShelfFilter(e.target.value)}
            aria-label="上架状态筛选"
            className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-700"
          >
            <option value="all">全部状态</option>
            <option value="on_sale">出售中</option>
            <option value="in_stock">仓库中</option>
            <option value="delisted">已下架</option>
          </select>
        </div>
      </div>

      {/* Model selection & batch action bar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 px-3 py-2 rounded-lg bg-gray-50 border border-gray-200">
        <div className="flex items-center gap-2.5 flex-wrap text-xs text-gray-600">
          <label className="inline-flex items-center gap-1">
            <span>生图模型：</span>
            <select
              value={p.aiModel}
              onChange={e => p.setAiModel(e.target.value)}
              className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800"
            >
              <option value="">
                {p.aiModels?.default_generation_model
                  ? `默认（${modelOptionLabel(p.aiModels.default_generation_model, p.aiModels.provider_names, p.aiModels.model_labels)}）`
                  : '默认'}
              </option>
              {(p.aiModels?.generation_models ?? []).map(id => (
                <option key={id} value={id}>
                  {modelOptionLabel(id, p.aiModels?.provider_names, p.aiModels?.model_labels)}
                </option>
              ))}
            </select>
          </label>

          <label className="inline-flex items-center gap-1">
            <span>审图/文案模型：</span>
            <select
              value={p.reviewModel}
              onChange={e => p.setReviewModel(e.target.value)}
              className="px-2 py-1 text-xs border border-gray-300 rounded bg-white text-gray-800"
            >
              {reviewOpts.length === 0 ? (
                <option value="">默认</option>
              ) : (
                reviewOpts.map(opt => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))
              )}
            </select>
          </label>

          <button
            type="button"
            disabled={p.modelsLoading}
            onClick={p.onRefreshModels}
            className="px-2 py-1 text-xs bg-white border border-gray-300 rounded hover:bg-gray-100 disabled:opacity-50"
          >
            {p.modelsLoading ? '刷新中…' : '刷新模型'}
          </button>
        </div>

        <div className="flex items-center gap-2 flex-wrap ml-auto">
          <span className="text-xs text-gray-500">已选 {p.selectedCount} 件</span>
          {p.selectedCount > 0 && (
            <button
              type="button"
              onClick={p.onClearSelection}
              className="px-2 py-0.5 text-[11px] bg-white border border-gray-200 rounded hover:bg-gray-100"
            >
              清空
            </button>
          )}
          <button
            type="button"
            data-testid="mc-batch-generate-btn"
            disabled={p.selectedCount === 0 || p.batchBusy || p.loading}
            onClick={() => p.onBatchGenerate(['white_bg', 'transparent', 'scene'])}
            className="px-3 py-1 text-xs font-medium bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50"
          >
            {p.batchBusy ? '批量处理中…' : '批量生成缺失素材图'}
          </button>
          {p.onBatchRedoAll && (
            <button
              type="button"
              data-testid="mc-batch-toolbar-redo-btn"
              disabled={p.selectedCount === 0 || p.batchBusy || p.loading}
              onClick={() => p.onBatchRedoAll?.(['white_bg', 'transparent', 'scene'])}
              className="px-3 py-1 text-xs font-medium bg-white border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50 disabled:opacity-50"
            >
              重做全部
            </button>
          )}
          <button
            type="button"
            disabled={p.selectedCount === 0 || p.batchBusy || p.loading}
            onClick={p.onBatchCopy}
            className="px-3 py-1 text-xs font-medium bg-sky-600 text-white rounded hover:bg-sky-700 disabled:opacity-50"
          >
            批量生成卖点文案
          </button>
          <button
            type="button"
            disabled={p.selectedCount === 0 || p.batchBusy || p.loading}
            onClick={p.onBatchApprove}
            className="px-3 py-1 text-xs font-medium bg-emerald-600 text-white rounded hover:bg-emerald-700 disabled:opacity-50"
          >
            批量确认可用
          </button>
          <button
            type="button"
            data-testid="mc-batch-writeback-btn"
            disabled={p.selectedCount === 0 || p.batchBusy || p.loading}
            onClick={p.onBatchWriteback}
            className="px-3 py-1 text-xs font-medium bg-teal-600 text-white rounded hover:bg-teal-700 disabled:opacity-50"
          >
            批量补到千牛
          </button>
        </div>
      </div>
      <div className="text-[11px] text-gray-600 space-y-0.5">
        <p className={square.blocked ? 'text-amber-800' : undefined}>{square.text}</p>
        {portrait.text !== square.text && <p className={portrait.blocked ? 'text-amber-800' : undefined}>{t('materialCenter.size.scene', '竖版场景图：')}{portrait.text}</p>}
      </div>
      {p.creativeOptions}
    </div>
  )
}
