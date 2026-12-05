import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { materialCenterApi } from '../../materialCenterApi'
import type { MaterialBatchJobOut, MaterialBatchSlotType } from '../../materialCenterTypes'
import { formatMcError } from './materialWorkbenchHelpers'

export type MaterialNotice = { type: 'info' | 'success' | 'error'; text: string }

const SLOT_LABELS: Record<MaterialBatchSlotType, string> = {
  white_bg: '白底图',
  transparent: '透明图',
  scene: '场景图',
  copy: '卖点文案',
}

export function isMaterialBatchActive(job: MaterialBatchJobOut | null | undefined): boolean {
  return job?.status === 'queued' || job?.status === 'running' || job?.status === 'stopping'
}

export function canResumeMaterialBatch(job: MaterialBatchJobOut | null | undefined): boolean {
  if (!job || isMaterialBatchActive(job)) return false
  if (job.status === 'stopped' || job.status === 'interrupted') return true
  return job.slots.some(
    s => s.status === 'failed' || s.status === 'stopped' || s.status === 'interrupted' || s.status === 'queued',
  )
}

export function materialBatchOutcomeNotice(job: MaterialBatchJobOut): MaterialNotice {
  if (job.status === 'stopped') {
    return {
      type: 'info',
      text: `批量任务已停止：成功 ${job.succeeded} 格，跳过 ${job.skipped} 格，剩余 ${job.stopped + job.queued} 格可继续。`,
    }
  }
  if (job.status === 'interrupted') {
    return {
      type: 'error',
      text: `批量任务曾中断：已完成 ${job.succeeded + job.skipped} 格，剩余 ${job.interrupted + job.queued + job.failed} 格可继续。`,
    }
  }
  if (job.status === 'failed' || job.failed > 0) {
    return {
      type: 'error',
      text: `批量任务完成：成功 ${job.succeeded} 格，跳过 ${job.skipped} 格，失败 ${job.failed} 格${job.error ? `（${job.error}）` : ''}。`,
    }
  }
  if (job.succeeded === 0 && job.skipped > 0) {
    return {
      type: 'info',
      text: `所选 ${job.skipped} 个卡位均已有有效产物，已全部跳过（如需重新生成请点击「重做全部」）。`,
    }
  }
  return {
    type: 'success',
    text: `批量生成完成：成功 ${job.succeeded} 格${job.skipped > 0 ? `，跳过有效产物 ${job.skipped} 格` : ''}。`,
  }
}

export function useMaterialBatch(
  storeId: string,
  loadItems: () => Promise<void>,
  setNotice: (notice: MaterialNotice | null) => void,
) {
  const [batchJob, setBatchJob] = useState<MaterialBatchJobOut | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [stoppingRequest, setStoppingRequest] = useState(false)
  const [dismissedJobId, setDismissedJobId] = useState<string | null>(null)

  const storeIdRef = useRef(storeId)
  const mountedRef = useRef(true)
  const watchAbortRef = useRef<AbortController | null>(null)
  const wakeRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      watchAbortRef.current?.abort()
    }
  }, [])

  const watchJob = useCallback(
    (targetStore: string, initialJob: MaterialBatchJobOut, delayFirstMs = 500) => {
      watchAbortRef.current?.abort()
      const controller = new AbortController()
      watchAbortRef.current = controller
      const isCurrent = () =>
        !controller.signal.aborted && mountedRef.current && storeIdRef.current === targetStore

      let es: EventSource | null = null
      if (typeof EventSource !== 'undefined') {
        try {
          es = new EventSource('/api/sse')
          es.onmessage = event => {
            try {
              const payload = JSON.parse(event.data) as { type?: string; job_id?: string; store_id?: string }
              if (
                payload.type === 'material_center_batch_progress' &&
                payload.job_id === initialJob.job_id &&
                payload.store_id === targetStore
              ) {
                wakeRef.current?.()
              }
            } catch {
              // ignore malformed SSE event
            }
          }
        } catch {
          es = null
        }
      }

      const waitTick = (ms: number) =>
        new Promise<void>(resolve => {
          if (controller.signal.aborted) {
            resolve()
            return
          }
          let done = false
          const finish = () => {
            if (done) return
            done = true
            clearTimeout(timer)
            controller.signal.removeEventListener('abort', finish)
            if (wakeRef.current === finish) wakeRef.current = null
            resolve()
          }
          const timer = setTimeout(finish, ms)
          wakeRef.current = finish
          controller.signal.addEventListener('abort', finish, { once: true })
        })

      void (async () => {
        let lastCompleted = initialJob.completed
        let nextDelay = delayFirstMs
        try {
          while (isCurrent()) {
            await waitTick(nextDelay)
            if (!isCurrent()) return
            const latest = await materialCenterApi.getBatchJob(targetStore, initialJob.job_id)
            if (!isCurrent()) return
            setBatchJob(latest)
            if (latest.completed > lastCompleted) {
              lastCompleted = latest.completed
              void loadItems()
            }
            if (!isMaterialBatchActive(latest)) {
              setNotice(materialBatchOutcomeNotice(latest))
              await loadItems()
              return
            }
            nextDelay = latest.status === 'stopping' ? 350 : 900
          }
        } catch (err) {
          if (isCurrent()) {
            setNotice({ type: 'error', text: `批量进度查询中断：${formatMcError(err)}` })
          }
        } finally {
          es?.close()
          if (watchAbortRef.current === controller) {
            watchAbortRef.current = null
          }
        }
      })()
    },
    [loadItems, setNotice],
  )

  useEffect(() => {
    storeIdRef.current = storeId
    watchAbortRef.current?.abort()
    setBatchJob(null)
    setSubmitting(false)
    setStoppingRequest(false)
    setDismissedJobId(null)

    const targetStore = storeId
    void materialCenterApi
      .getLatestBatchJob(targetStore)
      .then(latest => {
        if (!mountedRef.current || storeIdRef.current !== targetStore || !latest) return
        setBatchJob(latest)
        if (isMaterialBatchActive(latest)) {
          watchJob(targetStore, latest, 400)
        }
      })
      .catch(() => null)
  }, [storeId, watchJob])

  const startBatch = useCallback(
    async (
      body: Parameters<typeof materialCenterApi.createBatchJob>[1],
    ) => {
      const targetStore = storeId
      setSubmitting(true)
      setDismissedJobId(null)
      setNotice(null)
      try {
        const job = await materialCenterApi.createBatchJob(targetStore, body)
        if (!mountedRef.current || storeIdRef.current !== targetStore) return
        setBatchJob(job)
        if (isMaterialBatchActive(job)) {
          watchJob(targetStore, job, 300)
        } else {
          setNotice(materialBatchOutcomeNotice(job))
          await loadItems()
        }
      } catch (err) {
        if (mountedRef.current && storeIdRef.current === targetStore) {
          setNotice({ type: 'error', text: formatMcError(err) })
        }
      } finally {
        if (mountedRef.current && storeIdRef.current === targetStore) {
          setSubmitting(false)
        }
      }
    },
    [storeId, watchJob, loadItems, setNotice],
  )

  const stopBatch = useCallback(async () => {
    if (!batchJob || !isMaterialBatchActive(batchJob) || stoppingRequest) return
    const targetStore = storeId
    setStoppingRequest(true)
    try {
      const updated = await materialCenterApi.stopBatchJob(targetStore, batchJob.job_id)
      if (!mountedRef.current || storeIdRef.current !== targetStore) return
      setBatchJob(updated)
      if (isMaterialBatchActive(updated)) {
        setNotice({ type: 'info', text: '已发送停止指令，当前卡位完成后将安全停止剩余卡位' })
        wakeRef.current?.()
      } else {
        setNotice(materialBatchOutcomeNotice(updated))
        watchAbortRef.current?.abort()
        await loadItems()
      }
    } catch (err) {
      if (mountedRef.current && storeIdRef.current === targetStore) {
        setNotice({ type: 'error', text: formatMcError(err) })
      }
    } finally {
      if (mountedRef.current && storeIdRef.current === targetStore) {
        setStoppingRequest(false)
      }
    }
  }, [batchJob, stoppingRequest, storeId, loadItems, setNotice])

  const resumeBatch = useCallback(
    async (onlyPending: boolean) => {
      if (!batchJob || isMaterialBatchActive(batchJob) || submitting) return
      const targetStore = storeId
      setSubmitting(true)
      setDismissedJobId(null)
      setNotice(null)
      try {
        const job = await materialCenterApi.resumeBatchJob(targetStore, batchJob.job_id, {
          only_pending: onlyPending,
        })
        if (!mountedRef.current || storeIdRef.current !== targetStore) return
        setBatchJob(job)
        if (isMaterialBatchActive(job)) {
          watchJob(targetStore, job, 300)
        } else {
          setNotice(materialBatchOutcomeNotice(job))
          await loadItems()
        }
      } catch (err) {
        if (mountedRef.current && storeIdRef.current === targetStore) {
          setNotice({ type: 'error', text: formatMcError(err) })
        }
      } finally {
        if (mountedRef.current && storeIdRef.current === targetStore) {
          setSubmitting(false)
        }
      }
    },
    [batchJob, submitting, storeId, watchJob, loadItems, setNotice],
  )

  const { batchBusyMap, batchBusyLabelMap } = useMemo(() => {
    const busy: Record<string, boolean> = {}
    const labels: Record<string, string> = {}
    if (!batchJob || !isMaterialBatchActive(batchJob)) {
      return { batchBusyMap: busy, batchBusyLabelMap: labels }
    }
    for (const slot of batchJob.slots) {
      if (slot.status === 'running') {
        busy[slot.item_id] = true
        labels[slot.item_id] =
          batchJob.status === 'stopping'
            ? `${SLOT_LABELS[slot.slot_type]} 完成后停止…`
            : `${SLOT_LABELS[slot.slot_type]} 生成中…`
      } else if (slot.status === 'queued' && !busy[slot.item_id]) {
        busy[slot.item_id] = true
        labels[slot.item_id] = batchJob.status === 'stopping' ? '待停止…' : '批量排队中…'
      }
    }
    return { batchBusyMap: busy, batchBusyLabelMap: labels }
  }, [batchJob])

  const batchActive = isMaterialBatchActive(batchJob)
  const showBatchBar = Boolean(batchJob && batchJob.job_id !== dismissedJobId)

  return {
    batchJob,
    batchActive,
    batchBusy: batchActive || submitting,
    stoppingRequest,
    showBatchBar,
    batchBusyMap,
    batchBusyLabelMap,
    startBatch,
    stopBatch,
    resumeBatch,
    dismissBatchBar: () => {
      if (batchJob && !isMaterialBatchActive(batchJob)) setDismissedJobId(batchJob.job_id)
    },
  }
}
