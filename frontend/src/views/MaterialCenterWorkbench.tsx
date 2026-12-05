import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, main34Api, type Main34AiModels } from '../api'
import { EMPTY_COUNTS, formatMcError, orderedReviewCandidates } from '../components/materialCenter/materialWorkbenchHelpers'
import { modelAspectFeedback } from '../components/mainImageWorkbench/modelAspectFeedback'
import { MaterialBatchBar } from '../components/materialCenter/MaterialBatchBar'
import { MaterialCenterTable } from '../components/materialCenter/MaterialCenterTable'
import { MaterialCenterToolbar } from '../components/materialCenter/MaterialCenterToolbar'
import { MaterialCopyModal } from '../components/materialCenter/MaterialCopyModal'
import { MaterialCreativeOptions } from '../components/materialCenter/MaterialCreativeOptions'
import { buildSceneGenerationOptions } from '../components/materialCenter/sceneCreativeOptions'
import { MaterialReadOnlyPanel } from '../components/materialCenter/MaterialReadOnlyPanel'
import { MaterialReviewModal } from '../components/materialCenter/MaterialReviewModal'
import { useMaterialBatch } from '../components/materialCenter/useMaterialBatch'
import { materialCenterApi, type MaterialPresetContext } from '../materialCenterApi'
import {
  hasMaterialPendingWriteback,
  type MaterialCenterCandidate,
  type MaterialCenterCopyDraft,
  type MaterialCenterCounts,
  type MaterialCenterItem,
  type MaterialTypeKey,
} from '../materialCenterTypes'
import type { Store } from '../types'

export function MaterialCenterWorkbench({ store }: { store: Store }) {
  const { t } = useTranslation()
  const tabBaseId = useId()
  const [subMode, setSubMode] = useState<'basic' | 'readonly'>('basic')
  const [items, setItems] = useState<MaterialCenterItem[]>([])
  const [counts, setCounts] = useState<MaterialCenterCounts>(EMPTY_COUNTS)
  const [lastSyncedAt, setLastSyncedAt] = useState<string | null>(null)
  const [missingFilter, setMissingFilter] = useState('all')
  const [shelfFilter, setShelfFilter] = useState('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [syncQuery, setSyncQuery] = useState('')
  const [loading, setLoading] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [batchBusy, setBatchBusy] = useState(false)
  const [openingBrowser, setOpeningBrowser] = useState(false)
  const [captchaBusy, setCaptchaBusy] = useState(false)
  const [busyMap, setBusyMap] = useState<Record<string, boolean>>({})
  const [busyLabelMap, setBusyLabelMap] = useState<Record<string, string>>({})
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [notice, setNotice] = useState<{ type: 'info' | 'success' | 'error'; text: string } | null>(null)

  const [aiModels, setAiModels] = useState<Main34AiModels | null>(null)
  const [modelsLoading, setModelsLoading] = useState(false)
  const [aiModel, setAiModel] = useState('')
  const [reviewModel, setReviewModel] = useState('')
  const [presetSlotId, setPresetSlotId] = useState('')
  const [presetContext, setPresetContext] = useState<MaterialPresetContext>({})
  const [textMode, setTextMode] = useState<'none' | 'overlay'>('none')
  const [overlayTitle, setOverlayTitle] = useState('')
  const [overlaySubtitle, setOverlaySubtitle] = useState('')
  const [overlayTags, setOverlayTags] = useState('')

  const [reviewModal, setReviewModal] = useState<{
    item: MaterialCenterItem
    cand: MaterialCenterCandidate
  } | null>(null)
  const [copyItem, setCopyItem] = useState<MaterialCenterItem | null>(null)

  const storeIdRef = useRef(store.id)

  useEffect(() => {
    storeIdRef.current = store.id
    setItems([])
    setPresetContext({})
    setSelectedIds(new Set())
    setNotice(null)
    setReviewModal(null)
    setCopyItem(null)
  }, [store.id])

  const loadModels = useCallback(async (force = false) => {
    if (force) setModelsLoading(true)
    try {
      const m = await materialCenterApi.getAiModels(store.id, force)
      if (storeIdRef.current === store.id) {
        setAiModels(m)
        if (!reviewModel && m.default_review_model) {
          setReviewModel(m.default_review_model)
        }
      }
    } catch {
      // Non-fatal: server defaults apply
    } finally {
      if (force) setModelsLoading(false)
    }
  }, [store.id, reviewModel])

  const loadItems = useCallback(async () => {
    const targetStore = store.id
    setLoading(true)
    try {
      const res = await materialCenterApi.getItems(targetStore, {
        q: searchQuery || undefined,
        missing_type: missingFilter,
        shelf_status: shelfFilter,
      })
      if (storeIdRef.current !== targetStore) return
      setItems(res.items)
      setCounts(res.counts)
      setLastSyncedAt(res.last_synced_at ?? null)
    } catch (err) {
      if (storeIdRef.current === targetStore) {
        setNotice({ type: 'error', text: formatMcError(err) })
      }
    } finally {
      if (storeIdRef.current === targetStore) setLoading(false)
    }
  }, [store.id, searchQuery, missingFilter, shelfFilter])

  useEffect(() => {
    void loadModels(false)
  }, [loadModels])

  useEffect(() => {
    void loadItems()
  }, [loadItems])

  const patchItem = useCallback((updated: MaterialCenterItem) => {
    setItems(prev => prev.map(row => (row.item_id === updated.item_id ? updated : row)))
    setReviewModal(prev => {
      if (!prev || prev.item.item_id !== updated.item_id) return prev
      const nextCand =
        updated.candidates.find(c => c.candidate_id === prev.cand.candidate_id) ||
        updated.candidates[0]
      return nextCand ? { item: updated, cand: nextCand } : null
    })
    setCopyItem(prev => (prev && prev.item_id === updated.item_id ? updated : prev))
  }, [])

  const withItemBusy = async (itemId: string, fn: () => Promise<void>, label?: string) => {
    setBusyMap(prev => ({ ...prev, [itemId]: true }))
    if (label) setBusyLabelMap(prev => ({ ...prev, [itemId]: label }))
    setNotice(null)
    try {
      await fn()
    } catch (err) {
      setNotice({ type: 'error', text: formatMcError(err) })
    } finally {
      setBusyMap(prev => ({ ...prev, [itemId]: false }))
      setBusyLabelMap(prev => {
        const next = { ...prev }
        delete next[itemId]
        return next
      })
    }
  }

  const runSync = async (targeted: boolean) => {
    const q = targeted ? syncQuery.trim() : ''
    if (targeted && !q) {
      setNotice({ type: 'info', text: '请先输入要定向查询的商品 ID 或标题关键词' })
      return
    }
    setSyncing(true)
    setNotice(null)
    try {
      const res = await materialCenterApi.sync(store.id, {
        query: q,
        page: 1,
        page_size: 10,
        fetch_slots: true,
      })
      setNotice({
        type: 'success',
        text: `已从千牛同步 ${res.synced_count} 件商品素材（千牛匹配总数 ${res.total_remote}）`,
      })
      if (targeted) setSearchQuery(q)
      await loadItems()
    } catch (err) {
      setNotice({ type: 'error', text: formatMcError(err) })
    } finally {
      setSyncing(false)
    }
  }

  const creativeState = { presetSlotId, presetContext, textMode, overlayTitle, overlaySubtitle, overlayTags }

  const checkGeneration = (aspect: string) => {
    const check = modelAspectFeedback(t, aiModel || aiModels?.default_generation_model, aspect)
    if (check.blocked) throw new Error(check.text)
  }

  const {
    batchJob,
    batchBusy: durableBatchBusy,
    stoppingRequest,
    showBatchBar,
    batchBusyMap,
    batchBusyLabelMap,
    startBatch,
    stopBatch,
    resumeBatch,
    dismissBatchBar,
  } = useMaterialBatch(store.id, loadItems, setNotice)

  const effectiveBatchBusy = batchBusy || durableBatchBusy
  const mergedBusyMap = { ...batchBusyMap, ...busyMap }
  const mergedBusyLabelMap = { ...batchBusyLabelMap, ...busyLabelMap }

  const launchMaterialBatch = async (
    slotTypes: Array<MaterialTypeKey | 'copy'>,
    onlyPending: boolean,
  ) => {
    const targets = items.filter(i => selectedIds.has(i.id))
    if (targets.length === 0) {
      setNotice({ type: 'info', text: '请先勾选要处理的商品' })
      return
    }
    try {
      if (slotTypes.some(s => s !== 'copy')) checkGeneration('1:1')
      const sceneOpts = slotTypes.includes('scene')
        ? buildSceneGenerationOptions('scene', creativeState)
        : slotTypes.includes('white_bg') && presetSlotId === 'sku_01'
          ? buildSceneGenerationOptions('white_bg', creativeState)
          : {}
      await startBatch({
        item_ids: targets.map(item => item.item_id),
        slot_types: slotTypes,
        only_pending: onlyPending,
        target_aspect: '1:1',
        ...sceneOpts,
        ai_model: aiModel || undefined,
        review_model: reviewModel || undefined,
        auto_review: true,
      })
    } catch (err) {
      setNotice({ type: 'error', text: formatMcError(err) })
    }
  }

  const handleGenerate = (
    item: MaterialCenterItem,
    mt: MaterialTypeKey,
    opts?: { referenceSlots?: number[]; targetAspect?: '1:1' | '3:4'; customPrompt?: string },
  ) =>
    withItemBusy(
      item.item_id,
      async () => {
        checkGeneration(mt === 'scene' ? opts?.targetAspect ?? '1:1' : '1:1')
        const res = await materialCenterApi.generate(store.id, item.item_id, {
          material_type: mt,
          reference_slots: opts?.referenceSlots,
          target_aspect: opts?.targetAspect ?? '1:1',
          custom_prompt: opts?.customPrompt,
          ...buildSceneGenerationOptions(mt, creativeState),
          ai_model: aiModel || undefined,
          review_model: reviewModel || undefined,
          auto_review: true,
        })
        patchItem(res.item)
        setReviewModal(prev =>
          prev && prev.item.item_id === res.item.item_id
            ? { item: res.item, cand: res.candidate }
            : prev,
        )
        await loadItems()
      },
      mt === 'white_bg' ? '生成白底图中…' : mt === 'transparent' ? '生成透明图中…' : '生成场景图中…',
    )

  const handleOneClickFill = (item: MaterialCenterItem) =>
    withItemBusy(item.item_id, async () => {
      let current = item
      const hasWhite =
        Boolean(current.qianniu_assets?.white_bg?.url && !current.qianniu_assets?.white_bg?.issue) ||
        current.candidates.some(c => c.material_type === 'white_bg')
      let whiteCandId = current.candidates.find(c => c.material_type === 'white_bg')?.candidate_id
      if (!hasWhite) {
        checkGeneration('1:1')
        setBusyLabelMap(prev => ({ ...prev, [item.item_id]: '白底图中 1/4…' }))
        const resW = await materialCenterApi.generate(store.id, current.item_id, {
          material_type: 'white_bg',
          ai_model: aiModel || undefined,
          review_model: reviewModel || undefined,
          auto_review: true,
        })
        current = resW.item
        whiteCandId = resW.candidate.candidate_id
        patchItem(current)
      }
      const hasTrans =
        Boolean(current.qianniu_assets?.transparent?.url && !current.qianniu_assets?.transparent?.issue) ||
        current.candidates.some(c => c.material_type === 'transparent')
      if (!hasTrans) {
        setBusyLabelMap(prev => ({ ...prev, [item.item_id]: '抠透明图中 2/4…' }))
        if (whiteCandId) {
          const resT = await materialCenterApi.cutoutTransparent(store.id, current.item_id, {
            source_candidate_id: whiteCandId,
            review_model: reviewModel || undefined,
            auto_review: true,
          })
          current = resT.item
        } else {
          checkGeneration('1:1')
          const resT = await materialCenterApi.generate(store.id, current.item_id, {
            material_type: 'transparent',
            ai_model: aiModel || undefined,
            review_model: reviewModel || undefined,
            auto_review: true,
          })
          current = resT.item
        }
        patchItem(current)
      }
      const hasScene =
        Boolean(current.qianniu_assets?.scene?.url && !current.qianniu_assets?.scene?.issue) ||
        current.candidates.some(c => c.material_type === 'scene')
      if (!hasScene) {
        checkGeneration('1:1')
        setBusyLabelMap(prev => ({ ...prev, [item.item_id]: '场景图中 3/4…' }))
        const resS = await materialCenterApi.generate(store.id, current.item_id, {
          material_type: 'scene',
          ...buildSceneGenerationOptions('scene', creativeState),
          ai_model: aiModel || undefined,
          review_model: reviewModel || undefined,
          auto_review: true,
        })
        current = resS.item
        patchItem(current)
      }
      const hasCopy = Object.values(current.copy_draft || {}).some(v => v.trim().length > 0)
      if (!hasCopy) {
        setBusyLabelMap(prev => ({ ...prev, [item.item_id]: '卖点文案 4/4…' }))
        current = await materialCenterApi.generateCopy(store.id, current.item_id, {
          model: reviewModel || undefined,
        })
        patchItem(current)
      }
      setNotice({ type: 'success', text: `已完成「${current.title}」缺失素材与文案生成，请查看并确认` })
      await loadItems()
    }, '准备补齐…')

  const handleWriteback = (
    item: MaterialCenterItem,
    opts?: { material_types?: MaterialTypeKey[]; include_copy?: boolean },
  ) =>
    withItemBusy(
      item.item_id,
      async () => {
        const res = await materialCenterApi.writeback(store.id, item.item_id, opts)
        patchItem(res.item)
        setNotice({
          type: res.ok ? 'success' : 'error',
          text: res.message,
        })
        await loadItems()
      },
      '回写千牛中…',
    )

  const handleOpenBrowser = async () => {
    setOpeningBrowser(true)
    try {
      await api.post(`/api/stores/${store.id}/browser/start?open_home=1`)
      setNotice({ type: 'info', text: '已打开店铺浏览器，请在窗口中确认千牛登录态' })
    } catch (err) {
      setNotice({ type: 'error', text: formatMcError(err) })
    } finally {
      setOpeningBrowser(false)
    }
  }

  const handleSolveCaptcha = async () => {
    setCaptchaBusy(true)
    try {
      const opened = await main34Api.openChallenge(store.id)
      setNotice({
        type: 'info',
        text: opened?.opened
          ? '已打开千牛验证页，请人工拖动滑块完成后再重试同步'
          : opened?.reason || '当前未检测到验证挑战',
      })
    } catch (err) {
      setNotice({ type: 'error', text: formatMcError(err) })
    } finally {
      setCaptchaBusy(false)
    }
  }

  const lastSyncedText = lastSyncedAt ? new Date(lastSyncedAt).toLocaleString() : '未同步'

  return (
    <div data-testid="material-center-workbench" className="flex flex-col h-full min-h-0 bg-gray-50 overflow-y-auto">
      <div className="bg-white border-b border-gray-200 px-4 pt-2 shrink-0">
        <div role="tablist" aria-label="素材中心子工作区" className="flex items-center gap-4 overflow-x-auto whitespace-nowrap">
          <button
            type="button"
            id={`${tabBaseId}-basic`}
            role="tab"
            aria-selected={subMode === 'basic'}
            onClick={() => setSubMode('basic')}
            className={`py-2 text-xs font-semibold ${subMode === 'basic' ? 'text-indigo-600' : 'text-gray-600 hover:text-gray-900'}`}
          >
            基础素材补齐
          </button>
          <button
            type="button"
            id={`${tabBaseId}-readonly`}
            role="tab"
            aria-selected={subMode === 'readonly'}
            onClick={() => setSubMode('readonly')}
            className={`py-2 text-xs font-semibold ${subMode === 'readonly' ? 'text-indigo-600' : 'text-gray-600 hover:text-gray-900'}`}
          >
            搜推 · 测图（只读）
          </button>
        </div>
      </div>

      {notice && (
        <div
          role="status"
          className={`px-4 py-2 text-xs flex items-center justify-between border-b ${
            notice.type === 'error'
              ? 'bg-rose-50 border-rose-200 text-rose-800'
              : notice.type === 'success'
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                : 'bg-indigo-50 border-indigo-200 text-indigo-800'
          }`}
        >
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-bold">✕</button>
        </div>
      )}

      <div
        role="tabpanel"
        aria-labelledby={`${tabBaseId}-basic`}
        hidden={subMode !== 'basic'}
        className={subMode === 'basic' ? 'flex-1 min-h-0 flex flex-col' : 'hidden'}
      >
        <MaterialCenterToolbar
          storeName={store.name}
          lastSyncedText={lastSyncedText}
          syncQuery={syncQuery}
          setSyncQuery={setSyncQuery}
          syncing={syncing}
          loading={loading}
          openingBrowser={openingBrowser}
          captchaBusy={captchaBusy}
          counts={counts}
          missingFilter={missingFilter}
          setMissingFilter={setMissingFilter}
          shelfFilter={shelfFilter}
          setShelfFilter={setShelfFilter}
          searchQuery={searchQuery}
          setSearchQuery={setSearchQuery}
          selectedCount={selectedIds.size}
          batchBusy={effectiveBatchBusy}
          aiModel={aiModel}
          setAiModel={setAiModel}
          reviewModel={reviewModel}
          setReviewModel={setReviewModel}
          aiModels={aiModels}
          modelsLoading={modelsLoading}
          onRefreshModels={() => void loadModels(true)}
          onOpenBrowser={() => void handleOpenBrowser()}
          onSolveCaptcha={() => void handleSolveCaptcha()}
          onSyncTargeted={() => void runSync(true)}
          onSyncPage={() => void runSync(false)}
          onBatchGenerate={types => void launchMaterialBatch(types, true)}
          onBatchRedoAll={types => void launchMaterialBatch(types, false)}
          onBatchCopy={() => void launchMaterialBatch(['copy'], true)}
          onBatchApprove={async () => {
            const targets = items.filter(i => selectedIds.has(i.id))
            setBatchBusy(true)
            try {
              for (const t of targets) {
                for (const c of t.candidates) {
                  if (!c.human_review?.decision && c.ai_review?.verdict !== 'reject') {
                    const updated = await materialCenterApi.humanReview(store.id, t.item_id, c.candidate_id, {
                      decision: 'approve',
                      checklist: { batch: true },
                    })
                    patchItem(updated)
                  }
                }
              }
            } finally {
              setBatchBusy(false)
              await loadItems()
            }
          }}
          onBatchWriteback={async () => {
            const targets = items.filter(i => selectedIds.has(i.id) && hasMaterialPendingWriteback(i))
            if (targets.length === 0) {
              setNotice({ type: 'info', text: '所选商品暂无待写回千牛的已确认图片或新文案' })
              return
            }
            setBatchBusy(true)
            let okCount = 0
            let failMsg = ''
            try {
              for (const t of targets) {
                try {
                  const res = await materialCenterApi.writeback(store.id, t.item_id, { include_copy: true })
                  patchItem(res.item)
                  if (res.ok) okCount += 1
                  else failMsg = res.message
                } catch (err) {
                  failMsg = formatMcError(err)
                  break
                }
              }
              setNotice({
                type: failMsg ? 'error' : 'success',
                text: failMsg
                  ? `已完成 ${okCount}/${targets.length} 件写回，遇到中断：${failMsg}`
                  : `已将 ${okCount} 件商品素材与文案补到千牛并回读核验生效`,
              })
            } finally {
              setBatchBusy(false)
              await loadItems()
            }
          }}
          onClearSelection={() => setSelectedIds(new Set())}
          creativeOptions={(
            <MaterialCreativeOptions
              key={store.id} storeId={store.id}
              presetSlotId={presetSlotId}
              setPresetSlotId={setPresetSlotId}
              presetContext={presetContext}
              onPresetField={(key, value) => setPresetContext(prev => ({ ...prev, [key]: value }))}
              textMode={textMode}
              setTextMode={setTextMode}
              title={overlayTitle}
              setTitle={setOverlayTitle}
              subtitle={overlaySubtitle}
              setSubtitle={setOverlaySubtitle}
              tags={overlayTags}
              setTags={setOverlayTags}
            />
          )}
        />

        {showBatchBar && batchJob && (
          <MaterialBatchBar
            job={batchJob}
            submitting={effectiveBatchBusy}
            stopping={stoppingRequest}
            onStop={() => void stopBatch()}
            onResumePending={() => void resumeBatch(true)}
            onRedoAll={() => void resumeBatch(false)}
            onDismiss={dismissBatchBar}
          />
        )}

        <MaterialCenterTable
          storeId={store.id}
          items={items}
          loading={loading}
          selectedIds={selectedIds}
          busyMap={mergedBusyMap}
          busyLabelMap={mergedBusyLabelMap}
          onToggleSelectAll={() => {
            if (items.length === 0) return
            const allChecked = items.every(i => selectedIds.has(i.id))
            setSelectedIds(allChecked ? new Set() : new Set(items.map(i => i.id)))
          }}
          onToggleSelect={id =>
            setSelectedIds(prev => {
              const next = new Set(prev)
              if (next.has(id)) next.delete(id)
              else next.add(id)
              return next
            })
          }
          onGenerate={handleGenerate}
          onOneClickFill={handleOneClickFill}
          onCutoutFromWhite={(item, wId) =>
            withItemBusy(item.item_id, async () => {
              const res = await materialCenterApi.cutoutTransparent(store.id, item.item_id, {
                source_candidate_id: wId,
                review_model: reviewModel || undefined,
                auto_review: true,
              })
              patchItem(res.item)
              await loadItems()
            })
          }
          onPurifyWhite={(item, cId) =>
            withItemBusy(item.item_id, async () => {
              const res = await materialCenterApi.purifyWhite(store.id, item.item_id, {
                candidate_id: cId,
                review_model: reviewModel || undefined,
                auto_review: true,
              })
              patchItem(res.item)
              await loadItems()
            })
          }
          onUploadFile={(item, mt, file, aspect) =>
            withItemBusy(item.item_id, async () => {
              const res = await materialCenterApi.uploadFile(store.id, item.item_id, {
                material_type: mt,
                target_aspect: aspect,
                file,
                review_model: reviewModel || undefined,
                auto_review: true,
              })
              patchItem(res.item)
              await loadItems()
            })
          }
          onOpenReview={(item, cand) => setReviewModal({ item, cand })}
          onOpenCopy={item => setCopyItem(item)}
          onApprove={(item, cand) =>
            withItemBusy(item.item_id, async () => {
              const updated = await materialCenterApi.humanReview(store.id, item.item_id, cand.candidate_id, {
                decision: 'approve',
                checklist: { confirmed: true },
              })
              patchItem(updated)
              await loadItems()
            })
          }
          onWithdraw={(item, cand) =>
            withItemBusy(item.item_id, async () => {
              const updated = await materialCenterApi.deleteCandidate(store.id, item.item_id, cand.candidate_id)
              patchItem(updated)
              await loadItems()
            })
          }
          onWriteback={item => void handleWriteback(item)}
        />
      </div>

      <div
        role="tabpanel"
        aria-labelledby={`${tabBaseId}-readonly`}
        hidden={subMode !== 'readonly'}
        className={subMode === 'readonly' ? 'flex-1 overflow-y-auto' : 'hidden'}
      >
        <MaterialReadOnlyPanel storeId={store.id} />
      </div>

      {reviewModal && (
        <MaterialReviewModal
          item={reviewModal.item}
          candidate={reviewModal.cand}
          busy={!!busyMap[reviewModal.item.item_id]}
          onClose={() => setReviewModal(null)}
          onSelectCandidate={cand => setReviewModal(prev => (prev ? { ...prev, cand } : null))}
          onApprove={async (cand, checklist) => {
            await withItemBusy(reviewModal.item.item_id, async () => {
              const updated = await materialCenterApi.humanReview(store.id, reviewModal.item.item_id, cand.candidate_id, {
                decision: 'approve',
                checklist,
              })
              patchItem(updated)
              const ordered = orderedReviewCandidates(updated)
              const nextPending = ordered.find(
                c => c.candidate_id !== cand.candidate_id && c.human_review?.decision !== 'approve',
              )
              if (nextPending) {
                setReviewModal({ item: updated, cand: nextPending })
              }
              await loadItems()
            }, '确认中…')
          }}
          onApproveAll={async () => {
            await withItemBusy(reviewModal.item.item_id, async () => {
              let latest = reviewModal.item
              const targets = orderedReviewCandidates(latest).filter(
                c => c.human_review?.decision !== 'approve',
              )
              for (const c of targets) {
                latest = await materialCenterApi.humanReview(store.id, latest.item_id, c.candidate_id, {
                  decision: 'approve',
                  checklist: { confirmed: true },
                })
                patchItem(latest)
              }
              setNotice({ type: 'success', text: `已确认「${latest.title}」全部 ${orderedReviewCandidates(latest).length} 张素材` })
              await loadItems()
            }, '全部确认中…')
          }}
          onWriteback={async () => {
            await handleWriteback(reviewModal.item)
          }}
          onReject={async (cand, note) => {
            await withItemBusy(reviewModal.item.item_id, async () => {
              const updated = await materialCenterApi.humanReview(store.id, reviewModal.item.item_id, cand.candidate_id, {
                decision: 'reject',
                note,
              })
              patchItem(updated)
              await loadItems()
            }, '退回中…')
          }}
          onRegenerateWithFeedback={async (cand, note) => {
            const cleanNote = note.trim()
            await withItemBusy(reviewModal.item.item_id, async () => {
              checkGeneration(cand.material_type === 'scene' ? cand.target_aspect ?? '1:1' : '1:1')
              if (cleanNote && cand.human_review?.decision !== 'reject') {
                const rejected = await materialCenterApi.humanReview(store.id, reviewModal.item.item_id, cand.candidate_id, {
                  decision: 'reject',
                  note: cleanNote,
                })
                patchItem(rejected)
              }
              const res = await materialCenterApi.generate(store.id, reviewModal.item.item_id, {
                material_type: cand.material_type,
                target_aspect: cand.target_aspect ?? '1:1',
                custom_prompt: cleanNote || undefined,
                ...buildSceneGenerationOptions(cand.material_type, creativeState),
                ai_model: aiModel || undefined,
                review_model: reviewModel || undefined,
                auto_review: true,
              })
              patchItem(res.item)
              setReviewModal({ item: res.item, cand: res.candidate })
              await loadItems()
            }, '按意见重做中…')
          }}
          onAiReview={async cand => {
            await withItemBusy(reviewModal.item.item_id, async () => {
              const res = await materialCenterApi.aiReview(store.id, reviewModal.item.item_id, cand.candidate_id, reviewModel || undefined)
              patchItem(res.item)
            })
          }}
          onCutoutFromWhite={async wId => {
            await withItemBusy(reviewModal.item.item_id, async () => {
              const res = await materialCenterApi.cutoutTransparent(store.id, reviewModal.item.item_id, {
                source_candidate_id: wId,
                review_model: reviewModel || undefined,
                auto_review: true,
              })
              patchItem(res.item)
              setReviewModal({ item: res.item, cand: res.candidate })
            })
          }}
          onPurifyWhite={async cId => {
            await withItemBusy(reviewModal.item.item_id, async () => {
              const res = await materialCenterApi.purifyWhite(store.id, reviewModal.item.item_id, {
                candidate_id: cId,
                review_model: reviewModel || undefined,
                auto_review: true,
              })
              patchItem(res.item)
              setReviewModal({ item: res.item, cand: res.candidate })
            })
          }}
        />
      )}

      {copyItem && (
        <MaterialCopyModal
          key={`${copyItem.item_id}-${copyItem.updated_at}`}
          item={copyItem}
          busy={!!busyMap[copyItem.item_id]}
          onClose={() => setCopyItem(null)}
          onGenerateCopy={async item => {
            await withItemBusy(item.item_id, async () => {
              const updated = await materialCenterApi.generateCopy(store.id, item.item_id, {
                model: reviewModel || undefined,
              })
              patchItem(updated)
            })
          }}
          onSaveCopy={async (item, draft: MaterialCenterCopyDraft) => {
            await withItemBusy(item.item_id, async () => {
              const updated = await materialCenterApi.updateCopy(store.id, item.item_id, draft)
              patchItem(updated)
              setCopyItem(null)
              await loadItems()
            })
          }}
          onSaveAndWriteback={async (item, draft: MaterialCenterCopyDraft) => {
            await withItemBusy(item.item_id, async () => {
              const updated = await materialCenterApi.updateCopy(store.id, item.item_id, draft)
              patchItem(updated)
              const res = await materialCenterApi.writeback(store.id, updated.item_id, {
                material_types: [],
                include_copy: true,
              })
              patchItem(res.item)
              setCopyItem(null)
              setNotice({
                type: res.ok ? 'success' : 'error',
                text: res.message,
              })
              await loadItems()
            }, '同步文案到千牛中…')
          }}
        />
      )}
    </div>
  )
}
