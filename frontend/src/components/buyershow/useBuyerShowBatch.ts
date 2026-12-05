import { useState } from 'react'
import type { TFunction } from 'i18next'
import { buyerShowApi, formatBuyerShowError } from '../../buyerShowApi'
import type {
  BuyerShowDrawCount,
  BuyerShowEngineMode,
  BuyerShowMode,
  BuyerShowProductProfile,
  BuyerShowTask,
} from '../../buyerShowTypes'
import { submitBatchGenerate } from './batchApi'
import {
  DEFAULT_BATCH_LIMIT,
  DEFAULT_CIRCUIT_BREAKER_THRESHOLD,
  DEFAULT_CONCURRENCY,
  isCircuitBrokenTask,
  resolveEffectiveBatchLimit,
  type BuyerShowCircuitState,
} from './batchTypes'

export interface UseBuyerShowBatchOpts {
  t: TFunction
  tasks: BuyerShowTask[]
  selectedIds: Set<string>
  mode: BuyerShowMode
  engineMode: BuyerShowEngineMode
  aspectRatio: '9:16' | '16:9'
  drawCount: BuyerShowDrawCount
  customPrompt: string
  aiModel: string
  reviewModel: string
  profile: BuyerShowProductProfile
  enableFission: boolean
  confirmGeneration: (count: number) => boolean
  folderIds: Set<string> | null
  generationAllowed: (task?: BuyerShowTask) => boolean
  runAction: (fn: () => Promise<void>) => Promise<void>
  refreshAll: () => Promise<void>
  setNotice: (notice: { type: 'info' | 'success' | 'error'; text: string } | null) => void
}

export function useBuyerShowBatch(opts: UseBuyerShowBatchOpts) {
  const { t, tasks, selectedIds, runAction, refreshAll, setNotice } = opts
  const [concurrency, setConcurrency] = useState<number>(DEFAULT_CONCURRENCY)
  const [batchLimit, setBatchLimit] = useState<number>(DEFAULT_BATCH_LIMIT)
  const [customBatchLimit, setCustomBatchLimit] = useState<string>('')
  const [circuitThreshold, setCircuitThreshold] = useState<number>(
    DEFAULT_CIRCUIT_BREAKER_THRESHOLD,
  )
  const [circuitState, setCircuitState] = useState<BuyerShowCircuitState | null>(null)
  const [circuitBannerDismissed, setCircuitBannerDismissed] = useState(false)
  const [stopping, setStopping] = useState(false)

  const handleBatchGenerate = (onlyFailed: boolean) =>
    runAction(async () => {
      const limitCheck = resolveEffectiveBatchLimit(batchLimit, customBatchLimit)
      if (!limitCheck.valid) {
        setNotice({
          type: 'error',
          text: t('buyerShow.batch.invalidCustomLimit', '请输入大于 0 的自定义批量上限'),
        })
        return
      }
      let targets = tasks.filter(task => {
        if (selectedIds.size > 0 && !selectedIds.has(task.task_id)) return false
        if (selectedIds.size === 0 && opts.folderIds && !opts.folderIds.has(task.task_id)) return false
        return onlyFailed
          ? task.status === 'failed' || task.status === 'stopped'
          : task.status === 'pending' ||
              task.status === 'failed' ||
              task.status === 'stopped' ||
              isCircuitBrokenTask(task)
      })
      if (limitCheck.limit > 0) {
        targets = targets.slice(0, limitCheck.limit)
      }
      if (targets.length === 0) {
        setNotice({ type: 'info', text: '没有符合条件的待生成任务' })
        return
      }
      if (!targets.every(opts.generationAllowed)) return
      if (opts.enableFission && !opts.confirmGeneration(targets.length)) return
      setCircuitState(null)
      setCircuitBannerDismissed(false)
      await buyerShowApi.startTasks().catch(() => {})
      const res = await submitBatchGenerate({
        task_ids: targets.map(task => task.task_id),
        mode: opts.mode,
        engine_mode: opts.engineMode,
        aspect_ratio: opts.aspectRatio,
        draw_count: opts.drawCount,
        custom_prompt: opts.customPrompt,
        enable_fission: opts.enableFission || undefined,
        ai_model: opts.aiModel || undefined,
        review_model: opts.reviewModel || undefined,
        product_profile: opts.profile.enabled ? opts.profile : undefined,
        concurrency,
        batch_limit: limitCheck.limit,
        circuit_breaker_threshold: circuitThreshold,
      })
      await refreshAll()
      if (res.circuit_broken) {
        const failures = res.consecutive_failures ?? circuitThreshold
        const threshold = res.circuit_breaker_threshold ?? circuitThreshold
        const skipped = res.skipped_count ?? 0
        setCircuitState({ consecutiveFailures: failures, threshold, skippedCount: skipped })
        setNotice({
          type: 'error',
          text: t(
            'buyerShow.batch.circuitStoppedNotice',
            '连续失败 {{failures}} 次触发自动熔断：成功 {{succeeded}} 组，失败 {{failed}} 组，因熔断未执行 {{skipped}} 组',
            { failures, succeeded: res.succeeded_count, failed: res.failed_count, skipped },
          ),
        })
      } else if (res.stopped) {
        setNotice({
          type: 'info',
          text: t(
            'buyerShow.batch.stoppedNotice',
            '批量任务已停止：成功 {{succeeded}} 组，失败 {{failed}} 组，已停止 {{stopped}} 组',
            {
              succeeded: res.succeeded_count,
              failed: res.failed_count,
              stopped: res.stopped_count ?? 0,
            },
          ),
        })
      } else {
        setNotice({
          type: res.failed_count > 0 ? 'error' : 'success',
          text: `批量处理完成：成功 ${res.succeeded_count} 组，失败 ${res.failed_count} 组`,
        })
      }
    })

  const handleStopAll = async () => {
    setStopping(true)
    try {
      const res = await buyerShowApi.stopTasks()
      setNotice({ type: 'info', text: res.msg })
      await refreshAll()
    } catch (err) {
      setNotice({ type: 'error', text: formatBuyerShowError(err) })
    } finally {
      setStopping(false)
    }
  }

  return {
    concurrency,
    setConcurrency,
    batchLimit,
    setBatchLimit,
    customBatchLimit,
    setCustomBatchLimit,
    circuitThreshold,
    setCircuitThreshold,
    circuitState,
    circuitBannerDismissed,
    dismissCircuitBanner: () => setCircuitBannerDismissed(true),
    stopping,
    handleBatchGenerate,
    handleStopAll,
  }
}
