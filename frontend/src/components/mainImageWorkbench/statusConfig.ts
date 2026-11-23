import type { Main34Item, WorkbenchItemStatus } from '../../types'

export type SlotVisualState = 'empty' | 'filled' | 'unverified'

export interface SlotResolution {
  state: SlotVisualState
  count: number
}

/**
 * Align the 3:4 slot badge strictly with backend confirmation:
 * - empty: no images in Qianniu 3:4 slot
 * - filled: slot has images AND backend confirmed item.status === 'done'
 * - unverified: slot has images, but backend has not confirmed 3:4 compliance
 */
export function resolveSlotState(item: Main34Item): SlotResolution {
  const images = Array.isArray(item.current_3_4_images) ? item.current_3_4_images : []
  const count = images.length
  if (count === 0) {
    return { state: 'empty', count: 0 }
  }
  if (item.status === 'done') {
    return { state: 'filled', count }
  }
  return { state: 'unverified', count }
}

export interface StatusDescriptionMeta {
  i18nKey: string
  defaultDesc: string
}

export const STATUS_DESCRIPTIONS: Record<WorkbenchItemStatus, StatusDescriptionMeta> = {
  unscanned: {
    i18nKey: 'mainImageWorkbench.statusDesc.unscanned',
    defaultDesc: '尚未扫描千牛后台 3:4 主图位，可点击重新盘点或直接生成',
  },
  missing_3_4: {
    i18nKey: 'mainImageWorkbench.statusDesc.missing_3_4',
    defaultDesc: '这件商品还没有符合 3:4 比例的主图',
  },
  generating: {
    i18nKey: 'mainImageWorkbench.statusDesc.generating',
    defaultDesc: '正在根据原图制作 3:4 主图，完成后会自动检查',
  },
  ai_reviewing: {
    i18nKey: 'mainImageWorkbench.statusDesc.ai_reviewing',
    defaultDesc: '正在自动检查商品外观、文字和画面质量',
  },
  ai_rejected: {
    i18nKey: 'mainImageWorkbench.statusDesc.ai_rejected',
    defaultDesc: '自动质检发现画面问题，可查看原因后重新生成',
  },
  pending_human_review: {
    i18nKey: 'mainImageWorkbench.statusDesc.pending_human_review',
    defaultDesc: '候选图已做好，需要你确认效果后再补到千牛',
  },
  human_rejected: {
    i18nKey: 'mainImageWorkbench.statusDesc.human_rejected',
    defaultDesc: '已退回这张图，可按修改意见重新生成',
  },
  pending_writeback: {
    i18nKey: 'mainImageWorkbench.statusDesc.pending_writeback',
    defaultDesc: '你已确认可用，点击按钮即可放到千牛 3:4 素材位',
  },
  writing: {
    i18nKey: 'mainImageWorkbench.statusDesc.writing',
    defaultDesc: '正在把已确认的 3:4 主图填进千牛商品位',
  },
  pending_publish: {
    i18nKey: 'mainImageWorkbench.statusDesc.pending_publish',
    defaultDesc: '图已放进千牛草稿位，需在千牛点「发布」才会真正生效',
  },
  readback_checking: {
    i18nKey: 'mainImageWorkbench.statusDesc.readback_checking',
    defaultDesc: '正在重新打开千牛页面核对图片是否已生效',
  },
  done: {
    i18nKey: 'mainImageWorkbench.statusDesc.done',
    defaultDesc: '千牛商品已生效合规的 3:4 主图，无需再处理',
  },
  readback_failed: {
    i18nKey: 'mainImageWorkbench.statusDesc.readback_failed',
    defaultDesc: '千牛页面显示的图与候选图不一致，已暂停自动重传',
  },
  skipped: {
    i18nKey: 'mainImageWorkbench.statusDesc.skipped',
    defaultDesc: '已暂时跳过这件商品，需要时可随时重新生成',
  },
}

export function getStatusDescriptionMeta(status: string): StatusDescriptionMeta | null {
  return (STATUS_DESCRIPTIONS as Record<string, StatusDescriptionMeta | undefined>)[status] ?? null
}
