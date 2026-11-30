import { useId } from 'react'
import { publishStatusBadge } from './collectUiHelpers'
import {
  useWarehousePublish,
  type UseWarehousePublishParams,
  type WarehousePublishController,
} from './useWarehousePublish'

export interface WarehousePublishPanelViewProps {
  controller: WarehousePublishController
}

export function WarehousePublishPanelView({ controller }: WarehousePublishPanelViewProps) {
  const selectId = useId()
  const {
    eligibility,
    prepareData,
    freightOptions,
    selectedFreight,
    prepareBusy,
    prepareError,
    executeBusy,
    executeResult,
    executeError,
    canPrepare,
    canExecute,
    runPrepare,
    selectFreight,
    runExecute,
  } = controller

  const resultBadge = executeResult ? publishStatusBadge(executeResult.status) : null

  return (
    <section
      aria-label="本店商品放入仓库"
      className="bg-amber-50/40 border-2 border-amber-200 rounded-lg p-3.5 space-y-3"
    >
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-xs font-semibold text-gray-900">本店商品放入仓库</span>
          <span className="text-[11px] px-2 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-200">
            独立通道 · 仅淘宝同店 · 1件不上架
          </span>
        </div>
        <span
          className={`text-[11px] px-2 py-0.5 rounded border font-medium ${
            eligibility.eligible
              ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
              : 'bg-gray-100 text-gray-600 border-gray-200'
          }`}
        >
          {eligibility.eligible ? `已就绪 · ${eligibility.store?.name}` : '当前条件不可用'}
        </span>
      </div>

      <div className="text-[11px] text-amber-900 bg-white/80 border border-amber-200/80 rounded p-2.5 space-y-1">
        <div>
          本入口直接读取所选店铺的「卖家编辑页当前资料」并复制到本店仓库（真实入仓 1 件、不在售），店铺中在售原品不修改。
        </div>
        <div className="text-gray-600">
          与下方五段发布相互独立：不读取「2. 编辑五段发布字段」和「3. 过滤与修补规则」中的任何编辑项或覆盖配置。
        </div>
      </div>

      {!eligibility.eligible && (
        <div className="text-xs text-amber-800 bg-amber-100/60 border border-amber-200 rounded p-2.5 space-y-1">
          {eligibility.reasons.map((reason, idx) => (
            <div key={idx}>· {reason}</div>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void runPrepare()}
          disabled={!canPrepare}
          className="px-3.5 py-1.5 text-xs font-medium bg-white border border-amber-300 text-amber-900 rounded-md hover:bg-amber-50 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {prepareBusy
            ? '正在读取卖家资料…'
            : prepareData
              ? '重新读取卖家上架资料'
              : '读取卖家上架资料（预备入仓）'}
        </button>

        <button
          type="button"
          onClick={() => void runExecute()}
          disabled={!canExecute}
          className="px-3.5 py-1.5 text-xs font-medium bg-amber-600 text-white rounded-md hover:bg-amber-700 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {executeBusy ? '正在放入仓库…' : '放入仓库（1件·不上架）'}
        </button>
      </div>

      {prepareError && (
        <div className="p-2.5 text-xs bg-rose-50 border border-rose-200 text-rose-800 rounded">
          读取卖家资料失败：{prepareError}
        </div>
      )}

      {eligibility.eligible && prepareData && (
        <div className="bg-white border border-amber-200/80 rounded-md p-3 space-y-3 text-xs">
          <div className="flex items-start justify-between gap-2 flex-wrap">
            <div className="min-w-0">
              <div className="font-medium text-gray-900 break-words">
                {prepareData.title || '—'}
              </div>
              <div className="text-[11px] text-gray-500 font-mono mt-0.5">
                源商品 ID: {prepareData.source_item_id} · 类目 ID: {prepareData.category_id || '—'}
              </div>
            </div>
            <span className="text-[11px] text-gray-400 font-mono shrink-0">
              预备记录: {prepareData.record_id}
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
            <InfoCell label="实际源模板" value={prepareData.freight_template || '未设置'} />
            <InfoCell label="发货地" value={prepareData.ship_from || '—'} />
            <InfoCell label="重量 (kg)" value={prepareData.weight_kg || '—'} />
            <InfoCell
              label="发货时效"
              value={prepareData.dispatch_time ? prepareData.dispatch_time : '未设置'}
            />
            <InfoCell label="SKU 数" value={String(prepareData.sku_count)} />
            <InfoCell label="图片数" value={String(prepareData.image_count)} />
          </div>

          <div className="space-y-1">
            <label htmlFor={selectId} className="block text-gray-600 font-medium">
              选择入仓运费模板（仅支持从列表按名称选择，默认源模板）
            </label>
            <select
              id={selectId}
              aria-label="入仓运费模板"
              value={selectedFreight}
              onChange={e => selectFreight(e.target.value)}
              disabled={!eligibility.eligible || prepareBusy || executeBusy || freightOptions.length === 0}
              className="w-full sm:w-80 px-2.5 py-1.5 border border-gray-300 rounded bg-white disabled:bg-gray-100 disabled:text-gray-500"
            >
              {freightOptions.length === 0 ? (
                <option value="">暂无可用运费模板</option>
              ) : (
                <>
                  {!freightOptions.includes(prepareData.freight_template) && (
                    <option value="">请选择运费模板</option>
                  )}
                  {freightOptions.map(opt => (
                    <option key={opt} value={opt}>
                      {opt}
                    </option>
                  ))}
                </>
              )}
            </select>
            {freightOptions.length === 0 && (
              <div className="text-[11px] text-rose-700">
                未返回可用运费模板列表，无法执行入仓。
              </div>
            )}
            {freightOptions.length > 0 && selectedFreight === '' && (
              <div className="text-[11px] text-amber-700">
                源模板未匹配当前模板列表，请先从下拉列表中选择一个运费模板。
              </div>
            )}
          </div>
        </div>
      )}

      {executeError && (
        <div className="p-2.5 text-xs bg-rose-50 border border-rose-200 text-rose-800 rounded space-y-1">
          <div>入仓执行失败：{executeError}</div>
          <div className="text-[11px] text-rose-700">
            系统不会自动重试，请检查原因后再决定是否重新读取资料或重试。
          </div>
        </div>
      )}

      {executeResult && resultBadge && (
        <div
          className={`p-3 rounded-md border text-xs space-y-1.5 ${
            executeResult.status === 'warehoused' || executeResult.status === 'already_warehoused'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-900'
              : executeResult.status === 'awaiting_verification'
                ? 'bg-amber-50 border-amber-300 text-amber-900'
                : 'bg-rose-50 border-rose-200 text-rose-900'
          }`}
        >
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <div className="flex items-center gap-2 flex-wrap">
              <span className={`px-1.5 py-0.5 rounded border font-medium ${resultBadge.cls}`}>
                {resultBadge.label}
              </span>
              {executeResult.target_item_id && (
                <span className="font-mono font-medium">
                  仓库商品 ID: {executeResult.target_item_id}
                </span>
              )}
            </div>
            <span className="font-mono text-[11px] opacity-75">
              记录 ID: {executeResult.record_id}
            </span>
          </div>
          {executeResult.message && <div>{executeResult.message}</div>}
          {executeResult.status === 'awaiting_verification' && (
            <form key={`${executeResult.record_id}:${executeResult.updated_at || ''}`} className="space-y-2" onSubmit={event => {
              event.preventDefault()
              const id = String(new FormData(event.currentTarget).get('itemId') || '').trim()
              if (id) void controller.confirmOutcome('warehoused', id)
            }}>
              <p>请到「仓库中的宝贝」核查本次提交，请勿重复提交。</p>
              <label className="flex items-center gap-2">核查到的新商品 ID
                <input name="itemId" required pattern="[1-9][0-9]*" inputMode="numeric" defaultValue={executeResult.target_item_id || ''} disabled={executeBusy} className="border rounded px-2 py-1" />
              </label>
              <div className="flex gap-3">
                <button type="submit" disabled={executeBusy} className="border rounded px-2 py-1">确认已入仓</button>
                <button type="button" disabled={executeBusy} onClick={() => void controller.confirmOutcome('not_created')} className="border rounded px-2 py-1">确认仓库未建品</button>
              </div>
            </form>
          )}
          {(executeResult.status === 'warehoused' ||
            executeResult.status === 'already_warehoused') && (
            <div className="text-[11px] text-emerald-800">
              当前商品在仓库中保持 1 件不在售状态，店铺在售原品未修改。
            </div>
          )}
        </div>
      )}
    </section>
  )
}

export function WarehousePublishPanel(props: UseWarehousePublishParams) {
  const controller = useWarehousePublish(props)
  return <WarehousePublishPanelView controller={controller} />
}

function InfoCell({ label, value }: { label: string; value: string }) {
  return (
    <div className="p-2 bg-gray-50 border border-gray-200 rounded">
      <div className="text-[11px] text-gray-500">{label}</div>
      <div className="font-medium text-gray-900 truncate mt-0.5" title={value}>
        {value}
      </div>
    </div>
  )
}
