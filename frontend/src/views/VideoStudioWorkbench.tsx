import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { AcousticAnalyzerPanel } from '../components/videoStudio/AcousticAnalyzerPanel'
import { AssetSelectorPanel } from '../components/videoStudio/AssetSelectorPanel'
import { BatchProductionPanel } from '../components/videoStudio/BatchProductionPanel'
import { CharacterAssetBoardPanel } from '../components/videoStudio/CharacterAssetBoardPanel'
import { NineGridReferencePanel } from '../components/videoStudio/NineGridReferencePanel'
import { ProjectSidebar } from '../components/videoStudio/ProjectSidebar'
import { ReverseMigratePanel } from '../components/videoStudio/ReverseMigratePanel'
import { QianniuPublishPanel } from '../components/videoStudio/QianniuPublishPanel'
import { Stage6TemplatePanel } from '../components/videoStudio/Stage6TemplatePanel'
import { StrategyScriptPanel } from '../components/videoStudio/StrategyScriptPanel'
import { SynthesisDraftPanel } from '../components/videoStudio/SynthesisDraftPanel'
import type { Store } from '../types'
import { formatVideoStudioError, videoStudioApi } from '../videoStudioApi'
import type {
  AspectRatio,
  StudioCatalog,
  VideoProject,
} from '../videoStudioTypes'

export function VideoStudioWorkbench({ store, itemId, projectId, onBackToImages }: {
  store?: Store
  itemId?: string
  projectId?: string
  onBackToImages?: (itemId: string) => void
}) {
  const { t } = useTranslation()
  const fromItemId = itemId?.trim() ?? ''
  const [catalog, setCatalog] = useState<StudioCatalog | null>(null)
  const [projects, setProjects] = useState<VideoProject[]>([])
  const [selected, setSelected] = useState<VideoProject | null>(null)
  const [busy, setBusy] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [extraInstructionsByProject, setExtraInstructionsByProject] = useState<
    Record<string, string>
  >({})
  const [notice, setNotice] = useState<{
    type: 'info' | 'success' | 'error'
    text: string
  } | null>(null)

  const syncProject = useCallback((updated: VideoProject) => {
    setSelected(updated)
    setProjects(prev => {
      const exists = prev.some(p => p.id === updated.id)
      return exists
        ? prev.map(p => (p.id === updated.id ? updated : p))
        : [updated, ...prev]
    })
  }, [])

  const loadAll = useCallback(async () => {
    try {
      const [cat, list] = await Promise.all([
        videoStudioApi.getCatalog(false),
        videoStudioApi.listProjects(store || fromItemId ? {
          store_id: store?.id, item_id: fromItemId || undefined,
        } : undefined),
      ])
      setCatalog(cat)
      setProjects(list)
      setSelected(prev => {
        if (projectId) return list.find(x => x.id === projectId) ?? null
        if (prev) {
          const fresh = list.find(x => x.id === prev.id)
          if (fresh) return fresh
        }
        return list[0] ?? null
      })
    } catch (err) {
      setNotice({ type: 'error', text: formatVideoStudioError(err) })
    }
  }, [store, fromItemId, projectId])

  useEffect(() => {
    void loadAll()
  }, [loadAll])

  const withAction = async (fn: () => Promise<void>, successText?: string) => {
    setBusy(true)
    setNotice(null)
    try {
      await fn()
      if (successText) setNotice({ type: 'success', text: successText })
    } catch (err) {
      setNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setBusy(false)
    }
  }

  const handleScanRecovery = async () => {
    setScanning(true)
    setNotice(null)
    try {
      const res = await videoStudioApi.scanRecovery(store?.id)
      const freshList = await videoStudioApi.listProjects(
        store ? { store_id: store.id } : undefined,
      )
      setProjects(freshList)
      if (selected) {
        const hit = freshList.find(p => p.id === selected.id)
        if (hit) setSelected(hit)
      }
      setNotice({
        type: 'info',
        text: `已扫描 ${res.scanned_count} 个未完成项目，认领/恢复 ${res.recovered_count} 项`,
      })
    } catch (err) {
      setNotice({ type: 'error', text: formatVideoStudioError(err) })
    } finally {
      setScanning(false)
    }
  }

  const handleCreateProject = async (payload: {
    title: string
    product_name: string
    selling_points: string[]
    aspect_ratio: AspectRatio
    style: string
    strategy_id: string
    preset_slot_id: string
    item_id?: string
  }) => {
    await withAction(async () => {
      const itemId = (payload.item_id ?? '').trim()
      const created = itemId
        ? await videoStudioApi.createProjectFromItem({
            ...payload,
            item_id: itemId,
            store_id: store?.id ?? null,
          })
        : await videoStudioApi.createProject({
            ...payload,
            store_id: store?.id ?? null,
          })
      syncProject(created)
    }, '已创建主图视频项目')
  }

  const handleDeleteProject = async (projectId: string) => {
    await withAction(async () => {
      await videoStudioApi.deleteProject(projectId)
      setProjects(prev => {
        const next = prev.filter(p => p.id !== projectId)
        setSelected(curr => (curr?.id === projectId ? next[0] ?? null : curr))
        return next
      })
    }, '已删除项目')
  }

  const caps = catalog?.capabilities

  return (
    <div
      data-testid="video-studio-workbench"
      className="flex flex-col h-full min-h-0 bg-gray-50 overflow-y-auto p-4 gap-3"
    >
      <header className="bg-white border border-gray-200 rounded-xl px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-base font-bold text-gray-900">
            淘宝主图视频工作台
          </h1>
          <p className="text-xs text-gray-500 mt-0.5">
            {store ? `店铺：${store.name} · ` : ''}
            从参考视频拆解镜头与对白，用本商品素材改写分镜，再制作参考帧和出片模板。
          </p>
          <p
            data-testid="vs-render-mode-banner"
            className="text-[11px] text-amber-800 mt-0.5"
          >
            {t('videoStudio.compose.workbenchDescription', {
              defaultValue: '本机合成可输出「图片轮播式短视频」（缩放与翻转）或静态幻灯片（可混入配音）。批量流水线选择 Seedance 时，会将阶段 6 提示词和参考图提交到已配置的视频接口；也可导出阶段 6 模板包供外部使用。',
            })}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          {caps && (
            <>
              <span className={`px-2 py-0.5 rounded ${caps.ffmpeg_available ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'}`}>
                FFmpeg {caps.ffmpeg_available ? '✓' : '未就绪'}
              </span>
              <span className={`px-2 py-0.5 rounded ${caps.ffprobe_available ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'}`}>
                ffprobe {caps.ffprobe_available ? '✓' : '未就绪'}
              </span>
              <span className={`px-2 py-0.5 rounded ${caps.jianying_draft_available ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'}`}>
                剪映草稿 {caps.jianying_draft_available ? '✓' : '缺依赖'}
              </span>
            </>
          )}
          <button
            type="button"
            onClick={() => void videoStudioApi.getCatalog(true).then(setCatalog)}
            className="px-2.5 py-1 border border-gray-300 rounded bg-white text-gray-700 hover:bg-gray-50"
          >
            刷新网关模型
          </button>
        </div>
      </header>

      {selected?.item_id && (
        <div className="bg-white border border-teal-200 rounded-xl px-4 py-2 flex items-center justify-between gap-3 text-xs">
          <span>关联商品：{selected.product_name} · ID {selected.item_id} · 成片将回写到这件商品</span>
          {onBackToImages && (
            <button type="button" data-testid="vs-back-to-images" onClick={() => onBackToImages(selected.item_id!)} className="shrink-0 px-3 py-1 rounded border border-teal-300 text-teal-800 hover:bg-teal-50">
              返回主图补齐
            </button>
          )}
        </div>
      )}

      {notice && (
        <div
          role="status"
          className={`px-4 py-2 rounded-lg text-xs flex items-center justify-between border ${
            notice.type === 'error'
              ? 'bg-rose-50 border-rose-200 text-rose-800'
              : notice.type === 'success'
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                : 'bg-indigo-50 border-indigo-200 text-indigo-800'
          }`}
        >
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} className="font-bold">
            ✕
          </button>
        </div>
      )}

      <BatchProductionPanel
        catalog={catalog}
        store={store}
        onSelectProjectId={pid => {
          const hit = projects.find(p => p.id === pid)
          if (hit) {
            setSelected(hit)
          } else {
            void videoStudioApi
              .getProject(pid)
              .then(syncProject)
              .catch(() => undefined)
          }
        }}
        onProjectsRefresh={async () => {
          const list = await videoStudioApi.listProjects(
            store ? { store_id: store.id } : undefined,
          )
          setProjects(list)
          setSelected(prev => {
            if (!prev) return list[0] ?? null
            return list.find(x => x.id === prev.id) ?? prev
          })
        }}
        onNotice={setNotice}
      />

      <div className="flex flex-col lg:flex-row gap-4 items-start flex-1 min-h-0">
        <ProjectSidebar
          projects={projects}
          selectedId={selected?.id ?? null}
          catalog={catalog}
          busy={busy}
          scanning={scanning}
          itemId={fromItemId || undefined}
          onSelect={p => setSelected(p)}
          onCreate={handleCreateProject}
          onDelete={handleDeleteProject}
          onScanRecovery={handleScanRecovery}
        />

        <main className="flex-1 min-w-0 w-full space-y-3">
          {!selected ? (
            <div className="bg-white border border-gray-200 rounded-xl p-8 text-center text-xs text-gray-500">
              请在左侧新建或选择一个主图视频项目开始制作
            </div>
          ) : (
            <>
              {(selected.status === 'paused_interrupted' ||
                selected.recovery_info.needs_recovery ||
                selected.last_error) && (
                <div className="p-3 rounded-xl border border-amber-300 bg-amber-50 text-xs text-amber-900 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <strong>状态提示：</strong>
                    {selected.recovery_info.detail || selected.last_error || '项目存在未完成步骤'}
                  </div>
                  <button
                    type="button"
                    data-testid="vs-claim-recovery-btn"
                    disabled={busy}
                    title="扫描并认领磁盘上已生成的 TTS、合成 MP4 与剪映草稿（当前流程无自动云端视频任务）"
                    onClick={() =>
                      void withAction(async () => {
                        const claimed = await videoStudioApi.claimProject(selected.id)
                        syncProject(claimed)
                      }, '已完成本地已有产物认领检查（TTS / 成片 / 草稿）')
                    }
                    className="px-3 py-1 bg-amber-600 text-white rounded hover:bg-amber-700 disabled:opacity-50"
                  >
                    认领本地已有产物
                  </button>
                </div>
              )}

              <div className="bg-white border border-gray-200 rounded-xl px-4 py-2.5 flex flex-wrap items-center gap-2 text-[11px]">
                <span className="font-semibold text-gray-900 mr-2">
                  {selected.title}
                </span>
                <span className={`px-2 py-0.5 rounded ${selected.confirmations.images.confirmed ? 'bg-emerald-100 text-emerald-800' : 'bg-gray-100 text-gray-600'}`}>
                  ① 图片{selected.confirmations.images.confirmed ? '已确认' : '待确认'}
                </span>
                <span className={`px-2 py-0.5 rounded ${selected.confirmations.script.confirmed ? 'bg-emerald-100 text-emerald-800' : 'bg-gray-100 text-gray-600'}`}>
                  ② 文案分镜{selected.confirmations.script.confirmed ? '已确认' : '待确认'}
                </span>
                <span className={`px-2 py-0.5 rounded ${selected.confirmations.output.confirmed ? 'bg-emerald-100 text-emerald-800' : 'bg-gray-100 text-gray-600'}`}>
                  ③ 成片草稿{selected.confirmations.output.confirmed ? '已确认' : '待确认'}
                </span>
              </div>

              <ReverseMigratePanel project={selected} busy={busy} onProjectUpdated={syncProject} />
              <AssetSelectorPanel
                project={selected}
                busy={busy}
                onUploadFile={file =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.uploadAsset(selected.id, file))
                  }, '已上传商品图片')
                }
                onAddLocalPath={path =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.addLocalAsset(selected.id, path))
                  }, '已从安全路径导入图片')
                }
                onRemoveAsset={assetId =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.deleteAsset(selected.id, assetId))
                  }, '已移除图片素材')
                }
                onConfirmImages={note =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.confirmImages(selected.id, { note }))
                  }, '已确认商品图片')
                }
              />

              <CharacterAssetBoardPanel
                key={`chars-${selected.id}-${selected.updated_at}`}
                project={selected}
                catalog={catalog}
                busy={busy}
                onProjectUpdated={syncProject}
                onNotice={setNotice}
              />

              <AcousticAnalyzerPanel
                key={`acoustic-${selected.id}`}
                project={selected}
                busy={busy}
                onApplyToScript={text =>
                  setExtraInstructionsByProject(prev => {
                    const existing = (prev[selected.id] ?? '').trim()
                    return {
                      ...prev,
                      [selected.id]: existing ? `${existing}\n${text}` : text,
                    }
                  })
                }
                onProjectUpdated={syncProject}
                onNotice={setNotice}
              />

              <StrategyScriptPanel
                onProjectUpdated={syncProject}
                key={`script-${selected.id}-${selected.updated_at}`}
                project={selected}
                catalog={catalog}
                busy={busy}
                extraInstructions={extraInstructionsByProject[selected.id] ?? ''}
                onExtraInstructionsChange={val =>
                  setExtraInstructionsByProject(prev => ({
                    ...prev,
                    [selected.id]: val,
                  }))
                }
                onRecommendStrategies={async () => {
                  const res = await videoStudioApi.recommendStrategies({
                    product_name: selected.product_name,
                    selling_points: selected.selling_points,
                    pain_points: selected.pain_points,
                    video_style: selected.style,
                  })
                  return res.strategies
                }}
                onGenerateScript={opts =>
                  withAction(async () => {
                    try {
                      syncProject(await videoStudioApi.generateScript(selected.id, opts))
                    } catch (err) {
                      try {
                        syncProject(await videoStudioApi.getProject(selected.id))
                      } catch {
                        // Ignore refresh errors; primary error notice is surfaced below.
                      }
                      throw err
                    }
                  }, '已生成分镜与口播草稿，请核对并确认')
                }
                onSaveScript={payload =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.updateScript(selected.id, payload))
                  }, '已保存分镜与口播编辑（需重新人工确认）')
                }
                onConfirmScript={note =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.confirmScript(selected.id, { note }))
                  }, '已确认文案与分镜')
                }
              />

              <NineGridReferencePanel
                key={`grid-${selected.id}-${selected.updated_at}`}
                project={selected}
                catalog={catalog}
                busy={busy}
                onProjectUpdated={syncProject}
                onNotice={setNotice}
              />

              <Stage6TemplatePanel
                key={`stage6-${selected.id}-${selected.updated_at}`}
                project={selected}
                catalog={catalog}
                busy={busy}
                onProjectUpdated={syncProject}
                onNotice={setNotice}
              />

              <SynthesisDraftPanel
                key={`synth-${selected.id}-${selected.updated_at}`}
                project={selected}
                catalog={catalog}
                busy={busy}
                onGenerateTts={payload =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.generateTts(selected.id, payload))
                  }, '已生成 TTS 语音与 SRT 字幕')
                }
                onComposeVideo={payload =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.composeVideo(selected.id, payload))
                  }, '已完成短视频合成并完成 ffprobe 质检')
                }
                onProbeVideo={() =>
                  withAction(async () => {
                    await videoStudioApi.probeProjectVideo(selected.id)
                    syncProject(await videoStudioApi.getProject(selected.id))
                  }, '已刷新 ffprobe 媒体元数据')
                }
                onCreateDraft={payload =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.createDraft(selected.id, payload))
                  }, '已打包剪映草稿 ZIP')
                }
                onConfirmOutput={payload =>
                  withAction(async () => {
                    syncProject(await videoStudioApi.confirmOutput(selected.id, payload))
                  }, '已完成最终成片与草稿确认')
                }
                onProjectUpdated={syncProject}
                onNotice={setNotice}
              />

              <QianniuPublishPanel
                key={`publish-${selected.id}-${store?.id ?? 'none'}-${selected.video.input_hash}`}
                project={selected}
                store={store}
                busy={busy}
                onProjectUpdated={syncProject}
                onNotice={setNotice}
              />
            </>
          )}
        </main>
      </div>
    </div>
  )
}
