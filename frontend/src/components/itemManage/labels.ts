import { useTranslation } from 'react-i18next'

export function useItemManageLabels() {
  const { t } = useTranslation()
  const scope: Record<string, string> = {
    on_sale: t('itemManage.scopeOnSale', '出售中'),
    inventory: t('itemManage.scopeInventory', '仓库中'),
    recycle: t('itemManage.scopeRecycle', '回收站'),
  }
  const state: Record<string, string> = {
    preview: t('itemManage.statePreview', '待人工确认'),
    executing: t('itemManage.stateExecuting', '执行中或上次执行中断，请只读核对'),
    completed: t('itemManage.stateCompleted', '全部逐件回读通过'),
    blocked: t('itemManage.stateBlocked', '源商品变化，整批未执行'),
    needs_review: t('itemManage.stateReview', '结果需人工核对'),
    awaiting_import: t('itemManage.stateImport', '等待官方导入及结果文件'),
  }
  const result: Record<string, string> = {
    preview: t('itemManage.resultPreview', '预览'),
    verified: t('itemManage.resultVerified', '逐件回读一致'),
    unverified: t('itemManage.resultUnverified', '未验证，请核对'),
    human_required: t('itemManage.resultHuman', '暂停，请人工处理风控'),
    stale: t('itemManage.resultStale', '源商品已变化'),
    not_executed: t('itemManage.resultNotExecuted', '未执行'),
    failed: t('itemManage.resultFailed', '官方导入失败'),
    awaiting_import: t('itemManage.resultImport', '等待官方导入'),
  }
  return { scope, state, result, unknown: t('itemManage.unknown', '待核对') }
}
