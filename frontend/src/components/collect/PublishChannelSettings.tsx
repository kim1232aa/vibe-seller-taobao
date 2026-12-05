import { useTranslation } from 'react-i18next'
import type { XwbStatusResponse } from '../../api'
import type { PublishedStoreSummary, Store } from '../../types'
import { publishStatusBadge, storePublishStatusSummary } from './collectUiHelpers'
import { CollectSection } from './CollectedDetailOverviewTab'

export interface PublishChannelSettingsProps {
  taobaoStores: Store[]
  pickedStoreIds: string[]
  publishedStores: PublishedStoreSummary[]
  onToggleStore: (storeId: string) => void
  publishChannel: 'local' | 'duotao' | 'cloud' | 'xwb'
  onChangeChannel: (channel: 'local' | 'duotao' | 'cloud' | 'xwb') => void
  targetPlatform: 'taobao' | 'tmall'
  onChangeTargetPlatform: (platform: 'taobao' | 'tmall') => void
  endpointMode: string
  onChangeEndpointMode: (mode: string) => void
  autoSolveSlider: boolean
  onChangeAutoSolveSlider: (checked: boolean) => void
  relayBase: string
  onChangeRelayBase: (value: string) => void
  relaySession: string
  onChangeRelaySession: (value: string) => void
  cloudRefreshBusy: boolean
  cloudRefreshNote: string | null
  onRefreshCloudHosts: () => void
  xwbBase: string
  onChangeXwbBase: (value: string) => void
  xwbStoreName: string
  onChangeXwbStoreName: (value: string) => void
  xwbCheckCookie: boolean
  onChangeXwbCheckCookie: (checked: boolean) => void
  xwbStatusBusy: boolean
  xwbStatusResult: XwbStatusResponse | null
  onCheckXwbStatus: () => void
}

export function PublishChannelSettings({
  taobaoStores,
  pickedStoreIds,
  publishedStores,
  onToggleStore,
  publishChannel,
  onChangeChannel,
  targetPlatform,
  onChangeTargetPlatform,
  endpointMode,
  onChangeEndpointMode,
  autoSolveSlider,
  onChangeAutoSolveSlider,
  relayBase,
  onChangeRelayBase,
  relaySession,
  onChangeRelaySession,
  cloudRefreshBusy,
  cloudRefreshNote,
  onRefreshCloudHosts,
  xwbBase,
  onChangeXwbBase,
  xwbStoreName,
  onChangeXwbStoreName,
  xwbCheckCookie,
  onChangeXwbCheckCookie,
  xwbStatusBusy,
  xwbStatusResult,
  onCheckXwbStatus,
}: PublishChannelSettingsProps) {
  const { t } = useTranslation()

  return (
    <CollectSection title="1. 选择发布目标店铺">
      {taobaoStores.length === 0 ? (
        <div className="text-xs text-amber-700 bg-amber-50 p-3 rounded border border-amber-200">
          没有配置淘宝/天猫店铺，请先在店铺设置中添加淘宝或天猫店铺。
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          {taobaoStores.map(st => {
            const checked = pickedStoreIds.includes(st.id)
            const prev = storePublishStatusSummary(publishedStores, st.id)
            const prevBadge = prev ? publishStatusBadge(prev.status) : null
            return (
              <label
                key={st.id}
                className={`flex items-center justify-between gap-2 p-2.5 rounded-lg border cursor-pointer text-xs ${
                  checked
                    ? 'bg-indigo-50/70 border-indigo-400'
                    : 'bg-white border-gray-200 hover:bg-gray-50'
                }`}
              >
                <span className="flex items-center gap-2 min-w-0">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => onToggleStore(st.id)}
                  />
                  <span className="font-medium text-gray-900 truncate">{st.name}</span>
                </span>
                {prevBadge ? (
                  <span className={`px-1.5 py-0.5 rounded border text-[11px] shrink-0 ${prevBadge.cls}`}>
                    {prevBadge.label}
                    {prev?.target_item_id ? ` #${prev.target_item_id}` : ''}
                  </span>
                ) : (
                  <span className="text-gray-400 shrink-0">未发布</span>
                )}
              </label>
            )
          })}
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-4 gap-3 mt-3 text-xs">
        <div>
          <label className="block text-gray-500 mb-1">发布通道</label>
          <select
            aria-label="发布通道"
            value={publishChannel}
            onChange={e =>
              onChangeChannel(e.target.value as 'local' | 'duotao' | 'cloud' | 'xwb')
            }
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          >
            <option value="local">本地千牛提交 (默认)</option>
            <option value="duotao">店淘通道2 (页面 X5)</option>
            <option value="xwb">{t('publishListing.channelXwb')}</option>
            <option value="cloud">厂商云中转</option>
          </select>
        </div>
        <div>
          <label className="block text-gray-500 mb-1">目标平台</label>
          <select
            value={targetPlatform}
            onChange={e => {
              const platform = e.target.value as 'taobao' | 'tmall'
              onChangeTargetPlatform(platform)
              onChangeEndpointMode(platform === 'taobao' ? 'v2' : 'tmall')
            }}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          >
            <option value="taobao">淘宝 (item.upload.taobao.com)</option>
            <option value="tmall">天猫 (sell.publish.tmall.com)</option>
          </select>
        </div>
        <div>
          <label className="block text-gray-500 mb-1">提交端点模式</label>
          <select
            value={endpointMode}
            onChange={e => onChangeEndpointMode(e.target.value)}
            className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
          >
            {targetPlatform === 'taobao' ? (
              <>
                <option value="v2">淘宝 v2 (sell/v2/submit.htm)</option>
                <option value="spuBased">淘宝 SPU (sell/spuBased/submit.htm)</option>
              </>
            ) : (
              <>
                <option value="tmall">天猫 (tmall/submit.htm)</option>
                <option value="tmall_standard">天猫标准 (tmall/standard/submit.htm)</option>
              </>
            )}
          </select>
        </div>
        <label className="flex items-center gap-2 pt-5 cursor-pointer">
          <input
            type="checkbox"
            checked={autoSolveSlider}
            onChange={e => onChangeAutoSolveSlider(e.target.checked)}
          />
          <span>遇滑块风控时尝试自动求解 (x5sec)</span>
        </label>
      </div>

      {publishChannel === 'cloud' && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3 text-xs">
          <div>
            <label className="block text-gray-500 mb-1">
              中转地址 (VIBE_RELAY_BASE)
            </label>
            <input
              value={relayBase}
              onChange={e => onChangeRelayBase(e.target.value)}
              placeholder="https://relay.example.com"
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
            />
          </div>
          <div>
            <label className="block text-gray-500 mb-1">
              中转会话 session (VIBE_RELAY_SESSION)
            </label>
            <input
              type="password"
              value={relaySession}
              onChange={e => onChangeRelaySession(e.target.value)}
              placeholder="留空则读服务端环境变量"
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
            />
          </div>
          <div className="sm:col-span-2 flex flex-wrap items-center gap-2 text-[11px] text-amber-700">
            <span>
              地址与 session 都为空时读取服务端 VIBE_RELAY_*；默认预设 sh-api.178pay.net 的 /submit/* 实测已 404 失效。
              中转请求体字段名尚未逆向确认。
            </span>
            <button
              type="button"
              disabled={cloudRefreshBusy}
              onClick={onRefreshCloudHosts}
              className="px-2 py-1 rounded border border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100 disabled:opacity-50"
            >
              {t('publishListing.cloudRefreshHosts')}
            </button>
            {cloudRefreshNote && <span>{cloudRefreshNote}</span>}
          </div>
        </div>
      )}

      {publishChannel === 'xwb' && (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3 text-xs">
          <div>
            <label className="block text-gray-500 mb-1">
              {t('publishListing.xwbBaseLabel')}
            </label>
            <input
              aria-label={t('publishListing.xwbBaseLabel')}
              value={xwbBase}
              onChange={e => onChangeXwbBase(e.target.value)}
              placeholder="http://c-topapi.xiaoweibao.net"
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
            />
          </div>
          <div>
            <label className="block text-gray-500 mb-1">
              {t('publishListing.xwbStoreLabel')}
            </label>
            <input
              aria-label={t('publishListing.xwbStoreLabel')}
              value={xwbStoreName}
              onChange={e => onChangeXwbStoreName(e.target.value)}
              placeholder="留空默认当前店铺名"
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded bg-white"
            />
          </div>
          <div className="sm:col-span-2 flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={xwbStatusBusy || pickedStoreIds.length === 0}
              onClick={onCheckXwbStatus}
              className="px-3 py-1.5 rounded border border-gray-300 bg-white hover:bg-gray-50 disabled:opacity-50"
            >
              {t(xwbStatusBusy ? 'publishListing.xwbChecking' : 'publishListing.xwbCheckAction')}
            </button>
            <label className="flex items-center gap-1.5 cursor-pointer text-gray-600">
              <input
                type="checkbox"
                checked={xwbCheckCookie}
                onChange={e => onChangeXwbCheckCookie(e.target.checked)}
              />
              <span>{t('publishListing.xwbCookieCheck')}</span>
            </label>
          </div>
          {xwbStatusResult && (
            <div className="sm:col-span-2 p-2 rounded border border-gray-200 bg-gray-50 text-[11px] space-y-1">
              <div>
                厂商店铺 <span className="font-medium">{xwbStatusResult.vendor_store_name}</span>{' '}
                · GetPublishCount: {String(xwbStatusResult.publish_count ?? '—')}{' '}
                · {xwbStatusResult.count_result.ok ? '查询成功' : `失败 (${xwbStatusResult.count_result.message})`}
              </div>
              {xwbStatusResult.cookie_check && (
                <div>
                  Cookie 连通检测: {xwbStatusResult.cookie_check.ok ? '正常' : xwbStatusResult.cookie_check.message}
                </div>
              )}
            </div>
          )}
          <p className="sm:col-span-2 text-[11px] text-amber-700">
            厂商 json 商品体字段名未逆向确认；带 str 加密参数的图片上传/属性/删品接口因密钥未破解会拒绝提交。
          </p>
        </div>
      )}
    </CollectSection>
  )
}
