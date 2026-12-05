import { t } from 'i18next'
import { api } from '../../api'
import type { ActionBody, Capabilities, DownloadFile, ExcelBody, HealthCandidate, ItemSnapshot, Plan, Scope, Workbook } from './types'

const base = (storeId: string) => `/api/stores/${encodeURIComponent(storeId)}/item-manage`
const url = (storeId: string, planId: string) => `${base(storeId)}/plans/${encodeURIComponent(planId)}`

export const itemManageApi = {
  capabilities: (storeId: string): Promise<Capabilities> => api.get(`${base(storeId)}/capabilities`),
  items: (storeId: string, scope: Scope): Promise<{ items: ItemSnapshot[] }> => api.post(`${base(storeId)}/items/query`, { scope }),
  preview: (storeId: string, body: ActionBody): Promise<Plan> => api.post(`${base(storeId)}/actions/preview`, body, { timeoutMs: 120000 }),
  plan: (storeId: string, planId: string): Promise<Plan> => api.get(url(storeId, planId)),
  readback: (storeId: string, planId: string): Promise<Plan> => api.post(`${url(storeId, planId)}/readback`, {}, { timeoutMs: 120000 }),
  execute: (storeId: string, plan: Plan, confirmation: string): Promise<Plan> => api.post(`${url(storeId, plan.id)}/${plan.kind === 'excel' ? 'import' : 'execute'}`, { confirmed: true, confirmation }, { timeoutMs: 120000 }),
  inspect: (storeId: string, file: DownloadFile): Promise<Workbook> => api.post(`${base(storeId)}/excel/inspect`, file, { timeoutMs: 120000 }),
  export: (storeId: string): Promise<Workbook> => api.post(`${base(storeId)}/excel/export`, {}, { timeoutMs: 120000 }),
  previewExcel: (storeId: string, body: ExcelBody): Promise<Plan> => api.post(`${base(storeId)}/excel/preview`, body, { timeoutMs: 120000 }),
  file: (storeId: string, planId: string): Promise<DownloadFile> => api.post(`${url(storeId, planId)}/file`, {}, { timeoutMs: 120000 }),
  importResults: (storeId: string, planId: string, file: DownloadFile): Promise<Plan> => api.post(`${url(storeId, planId)}/import-results`, file, { timeoutMs: 120000 }),
  health: (storeId: string, body: { report: unknown; previous_report: unknown; report_date: string | null; previous_date: string | null }): Promise<{ items: HealthCandidate[] }> => api.post(`${base(storeId)}/health/candidates`, body),
}

export function readFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result ?? ''))
    reader.onerror = () => reject(new Error(t('itemManage.fileReadFailed', '无法读取文件')))
    reader.readAsText(file, 'utf-8')
  })
}

export function uploadFile(file: File): Promise<DownloadFile> {
  return new Promise((resolve, reject) => {
    if (file.size > 12 * 1024 * 1024) { reject(new Error(t('itemManage.fileTooLarge', '文件超过 12 MiB'))); return }
    const reader = new FileReader()
    reader.onload = () => resolve({ filename: file.name, content_base64: String(reader.result).split(',')[1] ?? '' })
    reader.onerror = () => reject(new Error(t('itemManage.fileReadFailed', '无法读取文件')))
    reader.readAsDataURL(file)
  })
}

export function saveFile(file: DownloadFile) {
  const data = Uint8Array.from(atob(file.content_base64), c => c.charCodeAt(0))
  const objectUrl = URL.createObjectURL(new Blob([data], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }))
  const a = document.createElement('a')
  a.href = objectUrl
  a.download = file.filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
}

export function errorMessage(error: unknown): string {
  if (error && typeof error === 'object' && 'detail' in error) {
    const detail = error.detail
    if (detail && typeof detail === 'object' && 'message' in detail) return String(detail.message)
  }
  return error instanceof Error ? error.message : String(error)
}
