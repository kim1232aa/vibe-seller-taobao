import { useEffect, useMemo, useState } from 'react'
import { api, main34Api } from '../../api'
import { materialCenterApi } from '../../materialCenterApi'
import { VideoUploadChannelSelect, type VideoUploadChannel } from '../settings/OpenPlatformPanel'
import type { Store } from '../../types'
import {
  formatVideoStudioError,
  parseVideoStudioError,
  type ParsedVideoStudioError,
  videoStudioApi,
} from '../../videoStudioApi'
import type {
  TaobaoVideoValidation,
  VideoProject,
  VideoWritebackState,
  VideoWritebackStatusResponse,
} from '../../videoStudioTypes'

interface StoreItemOption {
  item_id: string
  title: string
  source: string
}

export interface QianniuPublishPanelProps {
  project: VideoProject
  store?: Store
  busy: boolean
  onProjectUpdated: (project: VideoProject) => void
  onNotice: (notice: { type: 'info' | 'success' | 'error'; text: string }) => void
}

function buildEditUrl(itemId: string): string {
  const clean = encodeURIComponent(itemId.trim())
  return `https://upload.taobao.com/auction/publish/edit.htm?item_num_id=${clean}&auto=false&itemId=${clean}`
}

function deriveLocalValidation(project: VideoProject): TaobaoVideoValidation {
  if (!project.video.rel_path) {
    return {
      ok: false,
      video_rel_path: null,
      resolved_aspect: null,
      meta: null,
      errors: ['尚未合成短视频成片'],
      warnings: [],
      checked_at: '',
    }
  }
  const meta = project.video.meta
  if (!meta) {
    return {
      ok: true,
      video_rel_path: project.video.rel_path,
      resolved_aspect: project.aspect_ratio,
      meta: null,
      errors: [],
      warnings: ['尚未刷新 ffprobe 元数据，发布前将由服务端再次校验'],
      checked_at: '',
    }
  }
  const errors: string[] = []
  const warnings: string[] = []
  if (meta.duration < 5) {
    errors.push(`视频时长 ${meta.duration}s 低于淘宝最低要求 5 秒`)
  } else if (meta.duration > 300) {
    errors.push(`视频时长 ${meta.duration}s 超过淘宝上限 300 秒（5 分钟）`)
  }
  const ratio = meta.height > 0 ? meta.width / meta.height : 0
  let resolvedAspect: string | null = null
  if (Math.abs(ratio - 1) <= 0.03) resolvedAspect = '1:1'
  else if (Math.abs(ratio - 0.75) <= 0.03) resolvedAspect = '3:4'
  else if (Math.abs(ratio - 9 / 16) <= 0.03) resolvedAspect = '9:16'
  if (!resolvedAspect) {
    errors.push(`视频分辨率 ${meta.width}×${meta.height} 不符合 1:1 / 3:4 / 9:16`)
  } else if (resolvedAspect === '9:16') {
    warnings.push('9:16 视频不在商品详情页展示，仅在首页推荐/微详情展示')
  }
  if (Math.min(meta.width, meta.height) < 480) {
    errors.push(`视频分辨率 ${meta.width}×${meta.height} 过低（短边需 ≥ 480px）`)
  } else if (Math.min(meta.width, meta.height) < 720) {
    warnings.push('当前分辨率低于 720p，建议 1080p 以提升千牛画质判定')
  }
  return {
    ok: errors.length === 0,
    video_rel_path: project.video.rel_path,
    resolved_aspect: resolvedAspect,
    meta,
    errors,
    warnings,
    checked_at: project.video.composed_at || '',
  }
}

function isTaobaoLikeStore(s: Store): boolean {
  const plats = [
    ...(s.platforms || []),
    ...Object.keys(s.platform_countries || {}),
  ].map(p => p.toLowerCase())
  return plats.length === 0 || plats.includes('taobao') || plats.includes('tmall')
}

export function QianniuPublishPanel({
  project,
  store,
  busy,
  onProjectUpdated,
  onNotice,
}: QianniuPublishPanelProps) {
  const [stores, setStores] = useState<Store[]>(store ? [store] : [])
  const [targetStoreId, setTargetStoreId] = useState(
    store?.id || project.store_id || project.writeback?.store_id || '',
  )
  const [storeItems, setStoreItems] = useState<StoreItemOption[]>([])
  const [targetItemId, setTargetItemId] = useState(
    project.item_id || project.writeback?.item_id || '',
  )
  const [museGroupOverride, setMuseGroupOverride] = useState<string | null>(null)
  const museGroupId =
    museGroupOverride ??
    (project.writeback?.muse_group_id || (!project.video.rel_path && project.muse?.group?.id) || '')
  const [statusResp, setStatusResp] = useState<VideoWritebackStatusResponse | null>(null)
  const [channel, setChannel] = useState<VideoUploadChannel>('page')
  const [checkingValidation, setCheckingValidation] = useState(false)
  const [publishing, setPublishing] = useState(false)
  const [openingBrowser, setOpeningBrowser] = useState(false)
  const [openingChallenge, setOpeningChallenge] = useState(false)
  const [publishError, setPublishError] = useState<ParsedVideoStudioError | null>(null)

  const trimmedMuseId = museGroupId.trim()
  const queryMuseGroupId =
    !trimmedMuseId || /^vgrp_[a-fA-F0-9]{32}$/.test(trimmedMuseId)
      ? trimmedMuseId || undefined
      : undefined

  useEffect(() => {
    if (store) {
      return
    }
    let cancelled = false
    void (async () => {
      try {
        const list = (await api.get('/api/stores')) as Store[]
        if (cancelled || !Array.isArray(list)) return
        const filtered = list.filter(isTaobaoLikeStore)
        setStores(filtered)
        if (!targetStoreId && filtered[0]?.id) {
          setTargetStoreId(filtered[0].id)
        }
      } catch {
        // Ignore silent fetch failures in standalone/mocked unit test runs.
      }
    })()
    return () => {
      cancelled = true
    }
  }, [store, targetStoreId])

  useEffect(() => {
    const sid = targetStoreId.trim()
    if (!sid) {
      return
    }
    let cancelled = false
    void (async () => {
      const [m34Res, mcRes] = await Promise.allSettled([
        main34Api.getItems(sid, { limit: 100 }),
        materialCenterApi.getItems(sid, { limit: 100 }),
      ])
      if (cancelled) return
      const seen = new Map<string, StoreItemOption>()
      if (m34Res.status === 'fulfilled' && Array.isArray(m34Res.value?.items)) {
        for (const item of m34Res.value.items) {
          if (item.item_id && !seen.has(item.item_id)) {
            seen.set(item.item_id, {
              item_id: item.item_id,
              title: item.title || item.item_id,
              source: '3:4主图',
            })
          }
        }
      }
      if (mcRes.status === 'fulfilled' && Array.isArray(mcRes.value?.items)) {
        for (const item of mcRes.value.items) {
          if (item.item_id && !seen.has(item.item_id)) {
            seen.set(item.item_id, {
              item_id: item.item_id,
              title: item.title || item.item_id,
              source: '素材中心',
            })
          }
        }
      }
      setStoreItems(Array.from(seen.values()))
    })()
    return () => {
      cancelled = true
    }
  }, [targetStoreId])

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const resp = await videoStudioApi.getWritebackStatus(
          project.id,
          queryMuseGroupId,
        )
        if (!cancelled && resp?.validation) {
          setStatusResp(resp)
        }
      } catch {
        // Keep local validation fallback when status endpoint is not mocked.
      }
    })()
    return () => {
      cancelled = true
    }
  }, [
    project.id,
    project.updated_at,
    project.video.composed_at,
    project.confirmations.output.confirmed,
    queryMuseGroupId,
  ])

  const effectiveWriteback: VideoWritebackState | undefined =
    statusResp?.writeback ?? project.writeback

  const validation = useMemo(
    () => statusResp?.validation ?? deriveLocalValidation(project),
    [statusResp, project],
  )

  const outputConfirmed = project.confirmations.output.confirmed
  const hasVideo = Boolean(project.video.rel_path || museGroupId.trim())
  const canPublish =
    !busy &&
    !publishing &&
    outputConfirmed &&
    hasVideo &&
    validation.ok &&
    Boolean(targetStoreId.trim()) &&
    Boolean(targetItemId.trim())

  const isHumanRequired = Boolean(
    publishError?.humanRequired ||
      effectiveWriteback?.human_required ||
      effectiveWriteback?.status === 'human_required',
  )

  const effectiveErrorCode =
    publishError?.code || effectiveWriteback?.error_code || null
  const effectiveErrorMessage =
    publishError?.message || effectiveWriteback?.error_message || null
  const effectivePunishUrl =
    publishError?.punishUrl || effectiveWriteback?.punish_url || null
  const effectiveStoreId =
    targetStoreId.trim() || effectiveWriteback?.store_id || ''
  const effectiveItemId =
    targetItemId.trim() || effectiveWriteback?.item_id || ''
  const jumpHref =
    effectivePunishUrl ||
    (effectiveItemId ? buildEditUrl(effectiveItemId) : null)

  const handleRefreshValidation = async () => {
    setCheckingValidation(true)
    try {
      const resp = await videoStudioApi.getWritebackStatus(
        project.id,
        museGroupId.trim() || undefined,
      )
      setStatusResp(resp)
      onNotice({
        type: resp.validation.ok ? 'success' : 'error',
        text: resp.validation.ok
          ? '成片已通过淘宝主图视频规格校验'
          : `成片未通过校验：${resp.validation.errors.join('；')}`,
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setCheckingValidation(false)
    }
  }

  const handleOpenStoreBrowser = async () => {
    if (!effectiveStoreId) return
    setOpeningBrowser(true)
    try {
      await api.post(
        `/api/stores/${encodeURIComponent(effectiveStoreId)}/browser/start?open_home=1`,
      )
      onNotice({
        type: 'info',
        text: '已打开店铺浏览器，请在窗口中确认千牛已登录',
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setOpeningBrowser(false)
    }
  }

  const handleOpenChallenge = async () => {
    if (!effectiveStoreId) return
    setOpeningChallenge(true)
    try {
      const res = await main34Api.openChallenge(effectiveStoreId)
      onNotice({
        type: 'info',
        text: res.opened
          ? '已在店铺浏览器中唤起千牛验证页，请人工完成验证后重新点击「发布到千牛」'
          : res.reason || '已置前店铺浏览器窗口，请人工完成验证后重试',
      })
    } catch (err) {
      onNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setOpeningChallenge(false)
    }
  }

  const handlePublish = async () => {
    if (!canPublish) return
    setPublishing(true)
    setPublishError(null)
    try {
      const resp = await videoStudioApi.publishToQianniu(project.id, {
        store_id: targetStoreId.trim(),
        item_id: targetItemId.trim(),
        muse_group_id: museGroupId.trim() || null,
        ...(channel === 'direct' && { upload_channel: 'direct' as const }),
      })
      setStatusResp(resp)
      onProjectUpdated(resp.project)
      onNotice({
        type: 'success',
        text: `已将成片发布到千牛商品 ${targetItemId.trim()} 主图视频位并完成重载回读校验`,
      })
    } catch (err) {
      const parsed = parseVideoStudioError(err)
      setPublishError(parsed)
      try {
        const refreshed = await videoStudioApi.getWritebackStatus(
          project.id,
          museGroupId.trim() || undefined,
        )
        setStatusResp(refreshed)
        onProjectUpdated(refreshed.project)
      } catch {
        // Keep parsed error directly when refresh fails.
      }
      onNotice({
        type: 'error',
        text: parsed.humanRequired
          ? `需要人工完成验证（${parsed.code || 'HUMAN_REQUIRED'}）：${parsed.message}`
          : `${parsed.code ? `[${parsed.code}] ` : ''}${parsed.message}`,
      })
    } finally {
      setPublishing(false)
    }
  }

  const badge = (() => {
    if (publishing || effectiveWriteback?.status === 'running') {
      return { label: '发布回写中…', cls: 'bg-indigo-100 text-indigo-800' }
    }
    if (isHumanRequired) {
      return { label: '⚠ 需要人工完成验证', cls: 'bg-amber-100 text-amber-900' }
    }
    if (effectiveWriteback?.status === 'succeeded' && !publishError) {
      return { label: '✓ 已发布并回读生效', cls: 'bg-emerald-100 text-emerald-800' }
    }
    if (effectiveWriteback?.status === 'failed' || publishError) {
      return { label: '✕ 发布失败', cls: 'bg-rose-100 text-rose-800' }
    }
    return { label: '待发布到千牛', cls: 'bg-gray-100 text-gray-700' }
  })()

  return (
    <section
      data-testid="vs-qianniu-publish-panel"
      className="bg-white border border-gray-200 rounded-xl p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">
            4. 发布成片到千牛主图视频位
          </h3>
          <p className="text-[11px] text-gray-500">
            校验成片后，自动打开千牛商品编辑页「商品视频」上传并提交，完成后重载回读确认落库。
          </p>
        </div>
        <span
          data-testid="vs-publish-status-badge"
          className={`px-2 py-0.5 rounded text-[11px] font-medium ${badge.cls}`}
        >
          {badge.label}
        </span>
      </div>

      <div
        data-testid="vs-publish-validation-box"
        className="p-3 rounded-lg bg-gray-50 border border-gray-200 space-y-2 text-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`px-2 py-0.5 rounded text-[11px] font-medium ${
                outputConfirmed
                  ? 'bg-emerald-100 text-emerald-800'
                  : 'bg-amber-100 text-amber-800'
              }`}
            >
              {outputConfirmed ? '✓ 最终成片已确认' : '✕ 未完成最终成片确认'}
            </span>
            <span
              data-testid="vs-publish-validation-badge"
              className={`px-2 py-0.5 rounded text-[11px] font-medium ${
                validation.ok
                  ? 'bg-emerald-100 text-emerald-800'
                  : 'bg-rose-100 text-rose-800'
              }`}
            >
              {validation.ok ? '✓ 成片符合千牛要求' : '✕ 成片未通过校验'}
            </span>
          </div>
          <button
            type="button"
            data-testid="vs-refresh-validation-btn"
            disabled={busy || checkingValidation || publishing}
            onClick={() => void handleRefreshValidation()}
            className="px-2.5 py-1 text-[11px] border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
          >
            {checkingValidation ? '校验中…' : '刷新校验'}
          </button>
        </div>

        {validation.meta && (
          <div className="text-[11px] text-gray-600">
            成片：{validation.video_rel_path || project.video.rel_path} · 时长{' '}
            {validation.meta.duration}s · 尺寸 {validation.meta.width}×
            {validation.meta.height} · 画幅{' '}
            {validation.resolved_aspect || validation.meta.aspect} ·{' '}
            {Math.round(validation.meta.size_bytes / 1024)} KB
          </div>
        )}

        {!outputConfirmed && (
          <div
            data-testid="vs-publish-confirm-gate-hint"
            className="text-[11px] text-amber-800"
          >
            请先在上方步骤 C 点击「确认最终合成与草稿导出」，确认后方可发布到千牛。
          </div>
        )}

        {validation.errors.length > 0 && (
          <ul className="list-disc list-inside text-[11px] text-rose-700 space-y-0.5">
            {validation.errors.map(err => (
              <li key={err}>{err}</li>
            ))}
          </ul>
        )}

        {validation.warnings.length > 0 && (
          <ul className="list-disc list-inside text-[11px] text-amber-700 space-y-0.5">
            {validation.warnings.map(warn => (
              <li key={warn}>{warn}</li>
            ))}
          </ul>
        )}
      </div>

      <VideoUploadChannelSelect value={channel} onChange={setChannel} disabled={publishing || busy} directAvailable={statusResp?.direct_available === true} />
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 text-xs">
        <div className="space-y-1">
          <label className="block text-[11px] text-gray-600">目标淘宝店铺</label>
          {store ? (
            <div className="px-2.5 py-1.5 rounded-md border border-gray-200 bg-gray-50 text-gray-800">
              {store.name}
            </div>
          ) : (
            <select
              aria-label="目标淘宝店铺"
              data-testid="vs-publish-store-select"
              value={targetStoreId}
              onChange={e => setTargetStoreId(e.target.value)}
              className="w-full px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              <option value="">请选择淘宝/天猫店铺</option>
              {stores.map(s => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          )}
        </div>

        <div className="space-y-1">
          <label className="block text-[11px] text-gray-600">
            目标商品（从店铺商品选择或输入商品 ID）
          </label>
          <div className="flex items-center gap-1.5">
            <select
              aria-label="选择店铺商品"
              data-testid="vs-publish-item-select"
              value={
                storeItems.some(i => i.item_id === targetItemId)
                  ? targetItemId
                  : ''
              }
              onChange={e => {
                if (e.target.value) setTargetItemId(e.target.value)
              }}
              className="w-1/2 px-2 py-1.5 border border-gray-300 rounded-md bg-white"
            >
              <option value="">
                {storeItems.length > 0
                  ? '从已同步商品选择…'
                  : '暂无已同步商品，可右侧手填 ID'}
              </option>
              {storeItems.map(item => (
                <option key={item.item_id} value={item.item_id}>
                  {item.title} ({item.item_id})
                </option>
              ))}
            </select>
            <input
              type="text"
              aria-label="目标商品 ID"
              data-testid="vs-publish-item-id-input"
              value={targetItemId}
              onChange={e => setTargetItemId(e.target.value)}
              placeholder="输入千牛商品 ID"
              className="w-1/2 px-2.5 py-1.5 border border-gray-300 rounded-md bg-white"
            />
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <input
            type="text"
            aria-label="外部导入 Muse 分组 ID（可选）"
            data-testid="vs-publish-muse-group-input"
            value={museGroupId}
            onChange={e => setMuseGroupOverride(e.target.value)}
            placeholder="外部导入 Muse 分组 ID（需先在步骤 3 导入，留空用主成片）"
            className="w-72 px-2.5 py-1.5 text-[11px] border border-gray-300 rounded-md bg-white"
          />
          {project.muse?.group?.id && museGroupId !== project.muse.group.id && (
            <button
              type="button"
              onClick={() => setMuseGroupOverride(project.muse?.group?.id || '')}
              className="px-2 py-1 text-[11px] bg-indigo-50 text-indigo-700 border border-indigo-200 rounded hover:bg-indigo-100"
            >
              填入已导入分组
            </button>
          )}
          <button
            type="button"
            data-testid="vs-open-store-browser-btn"
            disabled={busy || openingBrowser || !effectiveStoreId}
            onClick={() => void handleOpenStoreBrowser()}
            className="px-3 py-1.5 text-xs border border-gray-300 rounded-lg bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50"
          >
            {openingBrowser ? '启动中…' : '打开店铺浏览器'}
          </button>
        </div>

        <button
          type="button"
          data-testid="vs-publish-qianniu-btn"
          disabled={!canPublish}
          onClick={() => void handlePublish()}
          className="px-4 py-1.5 text-xs font-medium bg-orange-600 text-white rounded-lg hover:bg-orange-700 disabled:opacity-50"
        >
          {publishing ? '正在上传并回写千牛…' : '发布到千牛'}
        </button>
      </div>

      {publishing && (
        <div
          data-testid="vs-publish-progress"
          className="p-2.5 rounded-lg bg-indigo-50 border border-indigo-200 text-xs text-indigo-800"
        >
          正在连接千牛商品编辑页 → 打开视频选择器上传 MP4 → 提交并重载回读校验，请勿关闭店铺浏览器…
        </div>
      )}

      {isHumanRequired && (
        <div
          data-testid="vs-publish-human-required"
          className="p-3 rounded-lg bg-amber-50 border border-amber-300 text-xs text-amber-950 space-y-2"
        >
          <div className="font-semibold">
            需要人工完成验证（错误码：{effectiveErrorCode || 'HUMAN_REQUIRED'}）
          </div>
          <p className="text-[11px] text-amber-900">
            {effectiveErrorMessage ||
              '千牛触发安全验证（滑块/验证码），系统已暂停自动操作，请人工完成验证后重新点击「发布到千牛」。'}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            {effectiveStoreId && (
              <button
                type="button"
                data-testid="vs-publish-open-challenge-btn"
                disabled={openingChallenge}
                onClick={() => void handleOpenChallenge()}
                className="px-3 py-1 bg-amber-600 text-white rounded hover:bg-amber-700 disabled:opacity-50"
              >
                {openingChallenge ? '正在唤起验证页…' : '打开千牛验证页'}
              </button>
            )}
            {jumpHref && (
              <a
                data-testid="vs-publish-jump-link"
                href={jumpHref}
                target="_blank"
                rel="noreferrer"
                className="px-3 py-1 bg-white border border-amber-300 text-amber-900 rounded hover:bg-amber-100"
              >
                前往千牛完成验证
              </a>
            )}
          </div>
        </div>
      )}

      {!isHumanRequired &&
        (publishError || effectiveWriteback?.status === 'failed') && (
          <div
            data-testid="vs-publish-error"
            className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-900 space-y-1"
          >
            <div className="font-semibold">
              发布失败（错误码：{effectiveErrorCode || 'WRITEBACK_FAILED'}）
            </div>
            <div className="text-[11px]">
              {effectiveErrorMessage || '千牛回写未成功，请核对店铺登录态与商品状态后重试'}
            </div>
          </div>
        )}

      {effectiveWriteback?.status === 'succeeded' && !publishError && (
        <div
          data-testid="vs-publish-result"
          className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-900 space-y-1"
        >
          <div className="font-semibold">✓ 已发布到千牛并完成重载回读校验</div>
          <div className="text-[11px] flex flex-wrap gap-3">
            <span>商品 ID：{effectiveWriteback.item_id || '—'}</span>
            <span>视频 ID：{effectiveWriteback.video_id || '—'}</span>
            {effectiveWriteback.audit_status && (
              <span>平台状态：{effectiveWriteback.audit_status}</span>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
