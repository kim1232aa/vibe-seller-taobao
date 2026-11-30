import type { TFunction } from 'i18next'
import type { Main34BannerNotice } from '../../api'
import type { ScanJobOut } from '../../types'

export function isScanJobActive(job: ScanJobOut | null | undefined): boolean {
  return job?.status === 'queued' || job?.status === 'running'
}

export function canResumeScanJob(job: ScanJobOut | null | undefined): boolean {
  return Boolean(job && job.resumable && job.next_page && job.next_page >= 1)
}

export function scanJobProgressPct(job: ScanJobOut): number | null {
  if (job.status === 'completed') return 100
  if (job.total_items !== null && job.total_items > 0) {
    if (job.phase === 'scanning_shelf' || job.phase === 'reconciling') {
      return 95
    }
    const done = Math.min(job.persisted_count, job.total_items)
    return Math.min(95, Math.round((done / job.total_items) * 100))
  }
  if (job.total_pages !== null && job.total_pages > 0 && job.last_completed_page !== null) {
    return Math.min(95, Math.round((job.last_completed_page / job.total_pages) * 100))
  }
  return null
}

export function scanJobProgressText(job: ScanJobOut, t: TFunction): string {
  if (job.phase === 'preparing') {
    return t('mainImageWorkbench.scanJob.phasePreparing', '正在连接千牛并准备盘点…')
  }
  if (job.phase === 'scanning_shelf') {
    return t('mainImageWorkbench.scanJob.phaseShelf', {
      persisted: job.persisted_count,
      defaultValue: `已保存 ${job.persisted_count} 件商品，正在同步出售中 / 仓库中状态…`,
    })
  }
  if (job.phase === 'reconciling') {
    return t('mainImageWorkbench.scanJob.phaseReconciling', {
      persisted: job.persisted_count,
      defaultValue: `已保存 ${job.persisted_count} 件商品，正在核对已下架记录…`,
    })
  }
  const donePages = job.last_completed_page ?? 0
  if (job.total_pages !== null && job.total_pages > 0 && job.total_items !== null) {
    return t('mainImageWorkbench.scanJob.phasePagesWithTotal', {
      page: donePages,
      totalPages: job.total_pages,
      persisted: job.persisted_count,
      totalItems: job.total_items,
      defaultValue: `正在盘点：已完成 ${donePages}/${job.total_pages} 页 · 已保存 ${job.persisted_count}/${job.total_items} 件`,
    })
  }
  if (donePages > 0 || job.persisted_count > 0) {
    return t('mainImageWorkbench.scanJob.phasePagesPartial', {
      page: donePages,
      persisted: job.persisted_count,
      defaultValue: `正在盘点：已完成 ${donePages} 页 · 已保存 ${job.persisted_count} 件`,
    })
  }
  return t('mainImageWorkbench.scanJob.phaseStarting', '正在读取千牛商品列表…')
}

export function scanJobResumeSummary(job: ScanJobOut, t: TFunction): string {
  const donePages = job.last_completed_page ?? 0
  const nextPage = job.next_page ?? (donePages + 1)
  const countPart = job.total_items !== null
    ? `${job.persisted_count}/${job.total_items}`
    : `${job.persisted_count}`
  if (job.status === 'human_required') {
    return t('mainImageWorkbench.scanJob.resumeHumanRequired', {
      donePages,
      nextPage,
      countPart,
      defaultValue: `盘点在第 ${nextPage} 页触发安全验证（已保存 ${countPart} 件），请点下方「过验证」完成后点「继续盘点」。`,
    })
  }
  if (job.status === 'login_required') {
    return t('mainImageWorkbench.scanJob.resumeLoginRequired', {
      nextPage,
      countPart,
      defaultValue: `千牛登录已失效，盘点停在第 ${nextPage} 页（已保存 ${countPart} 件）。请先在店铺浏览器登录后点「继续盘点」。`,
    })
  }
  if (job.status === 'cancelled') {
    return t('mainImageWorkbench.scanJob.resumeCancelled', {
      donePages,
      nextPage,
      countPart,
      defaultValue: `盘点已取消，已保存前 ${donePages} 页共 ${countPart} 件，可从第 ${nextPage} 页继续。`,
    })
  }
  if (job.status === 'interrupted') {
    return t('mainImageWorkbench.scanJob.resumeInterrupted', {
      donePages,
      nextPage,
      countPart,
      defaultValue: `上次盘点停在第 ${nextPage} 页（已保存前 ${donePages} 页共 ${countPart} 件），可点击「继续盘点」接着读取。`,
    })
  }
  if (job.error_code === 'SCANNER_UNAVAILABLE') {
    return t('mainImageWorkbench.scanJob.resumeScannerUnavailable', {
      nextPage,
      countPart,
      defaultValue: `未连接到已登录的千牛浏览器会话（已保存 ${countPart} 件），请先启动店铺浏览器并登录千牛后点击「继续盘点」。`,
    })
  }
  return t('mainImageWorkbench.scanJob.resumeFailed', {
    nextPage,
    countPart,
    detail: job.detail || job.error_code || '',
    defaultValue: `盘点在第 ${nextPage} 页中断（已保存 ${countPart} 件）${job.detail ? `：${job.detail}` : ''}。`,
  })
}

export function scanJobOutcomeNotice(job: ScanJobOut, t: TFunction): Main34BannerNotice | null {
  if (job.status === 'completed') {
    if (job.total_items === 0) {
      return {
        type: 'info',
        text: t('mainImageWorkbench.scanJob.completedEmpty', '盘点完成：当前千牛店铺下暂无商品记录'),
      }
    }
    return {
      type: 'info',
      text: job.detail || t('mainImageWorkbench.scanJob.completedCount', {
        count: job.total_items ?? job.persisted_count,
        defaultValue: `盘点完成：已同步 ${job.total_items ?? job.persisted_count} 件商品`,
      }),
    }
  }
  if (job.status === 'human_required' || job.status === 'login_required' || job.status === 'cancelled' || job.status === 'interrupted') {
    return {
      type: 'info',
      text: scanJobResumeSummary(job, t),
    }
  }
  if (job.status === 'failed') {
    return {
      type: 'error',
      text: scanJobResumeSummary(job, t),
    }
  }
  return null
}
