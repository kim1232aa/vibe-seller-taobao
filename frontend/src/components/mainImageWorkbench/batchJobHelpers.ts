import type { BatchJobItem, BatchJobOut, Main34Item } from '../../types'

export const BATCH_POLL_MS = 1500

export interface BatchJobOutcome {
  type: 'info' | 'error' | 'success'
  text: string
}

export interface BatchSlotStats {
  slotsCompleted: number
  slotsTotal: number
  running: number
  queued: number
  pct: number
}

// Patch only the live status of rows the job has touched; everything else
// on the row stays what the list endpoint gave us until the final reload.
export function applyJobItems(
  items: Main34Item[],
  job: BatchJobOut,
): Main34Item[] {
  return items.map(item => {
    const row = job.items.find(
      entry => entry.id === item.id || entry.item_id === item.item_id,
    )
    if (!row?.item_status) return item
    return { ...item, status: row.item_status as Main34Item['status'] }
  })
}

export function isBatchJobActive(job: BatchJobOut): boolean {
  return job.status === 'running' || job.status === 'queued'
}

export function canResumeBatch(job: BatchJobOut): boolean {
  return job.status === 'interrupted' && job.items.some(item => String(item.status) === 'interrupted')
}

export function isBatchEligibleStatus(status: string): boolean {
  return (
    status === 'missing_3_4' ||
    status === 'unscanned' ||
    status === 'ai_rejected' ||
    status === 'human_rejected' ||
    status === 'skipped'
  )
}

export function activeBatchItemIds(job: BatchJobOut): string[] {
  return job.items
    .filter(
      item =>
        item.status === 'queued' ||
        item.status === 'generating' ||
        item.status === 'reviewing',
    )
    .map(item => item.id)
}

export function batchJobSlotStats(job: BatchJobOut): BatchSlotStats {
  const slotsTotal = job.slots_total ?? job.total
  const slotsCompleted = job.slots_completed ?? job.completed
  const running =
    job.running ??
    job.items.filter(
      item => item.status === 'generating' || item.status === 'reviewing',
    ).length
  const queued =
    job.queued ?? job.items.filter(item => item.status === 'queued').length
  const pct =
    slotsTotal > 0
      ? Math.min(100, Math.round((slotsCompleted / slotsTotal) * 100))
      : job.total > 0
        ? Math.min(100, Math.round((job.completed / job.total) * 100))
        : 0
  return { slotsCompleted, slotsTotal, running, queued, pct }
}

export function findBatchItemProgress(
  job: BatchJobOut | null | undefined,
  item: Main34Item,
): BatchJobItem | undefined {
  if (!job) return undefined
  return job.items.find(
    entry => entry.id === item.id || entry.item_id === item.item_id,
  )
}

export function batchJobOutcome(
  job: BatchJobOut,
  t: (key: string, opts?: Record<string, unknown>) => string,
): BatchJobOutcome {
  if (job.status === 'cancelled') {
    if (job.failed > 0) {
      return {
        type: 'error',
        text: t('mainImageWorkbench.batchNotice.cancelledWithFailures', {
          succeeded: job.succeeded,
          failed: job.failed,
          skipped: job.skipped,
          defaultValue: `批量任务已取消：成功 ${job.succeeded} 件，失败 ${job.failed} 件，已跳过 ${job.skipped} 件`,
        }),
      }
    }
    return {
      type: 'info',
      text: t('mainImageWorkbench.batchNotice.cancelled', {
        succeeded: job.succeeded,
        skipped: job.skipped,
        defaultValue: `批量任务已取消：成功 ${job.succeeded} 件，已跳过 ${job.skipped} 件`,
      }),
    }
  }
  if (job.status === 'interrupted') {
    return {
      type: 'error',
      text: t('mainImageWorkbench.batchNotice.interrupted', {
        defaultValue: '后台批次被服务端中断',
      }),
    }
  }
  if (job.failed > 0) {
    // Name every failed item, not just the first: an operator reading one
    // banner has to know which products to retry.
    const failed = job.items.filter(item => item.status === 'failed')
    const details = failed
      .map(item => `${item.item_id}${item.detail ? `：${item.detail}` : ''}`)
      .join('；')
    return {
      type: 'error',
      text: t('mainImageWorkbench.batchNotice.partialFailures', {
        succeeded: job.succeeded,
        failed: job.failed,
        detail: details ? `：${details}` : '',
        defaultValue: `完成 ${job.succeeded} 件，失败 ${job.failed} 件${details ? `：${details}` : ''}`,
      }),
    }
  }
  if (job.succeeded === 0 && job.skipped > 0) {
    return {
      type: 'info',
      text: t('mainImageWorkbench.batchNotice.allSkipped', {
        count: job.skipped,
        defaultValue: `所选 ${job.skipped} 件商品当前状态均不支持生成操作`,
      }),
    }
  }
  if (job.succeeded > 0 && job.skipped > 0) {
    return {
      type: 'info',
      text: t('mainImageWorkbench.batchNotice.partial', {
        submitted: job.succeeded,
        skipped: job.skipped,
        defaultValue: `已提交 ${job.succeeded} 件，跳过 ${job.skipped} 件（状态不允许）`,
      }),
    }
  }
  return {
    type: 'success',
    text: t('mainImageWorkbench.batchNotice.success', {
      submitted: job.succeeded,
      defaultValue: `已成功提交 ${job.succeeded} 件商品处理`,
    }),
  }
}
