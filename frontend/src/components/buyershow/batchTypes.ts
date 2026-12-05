import type {
  BuyerShowBatchGenerateResponse,
  BuyerShowDrawCount,
  BuyerShowEngineMode,
  BuyerShowMode,
  BuyerShowProductProfile,
} from '../../buyerShowTypes'

export const BATCH_CONCURRENCY_OPTIONS = [1, 2, 3, 5, 8] as const
export const BATCH_LIMIT_OPTIONS = [0, 1, 3, 5, 10, 20, 50, -1] as const
export const DEFAULT_CONCURRENCY = 1
export const DEFAULT_BATCH_LIMIT = 0
export const DEFAULT_CIRCUIT_BREAKER_THRESHOLD = 5

export interface BuyerShowBatchGeneratePayload {
  task_ids: string[]
  mode?: BuyerShowMode
  engine_mode?: BuyerShowEngineMode
  aspect_ratio?: '9:16' | '16:9'
  draw_count?: BuyerShowDrawCount
  custom_prompt?: string
  enable_fission?: boolean
  ai_model?: string
  review_model?: string
  color_id?: string
  force_reverse?: boolean
  product_profile?: BuyerShowProductProfile
  concurrency?: number
  batch_limit?: number
  circuit_breaker_threshold?: number
}

export interface BuyerShowBatchGenerateResult extends BuyerShowBatchGenerateResponse {
  skipped_count?: number
  stopped_count?: number
  circuit_broken?: boolean
  circuit_breaker_threshold?: number
  consecutive_failures?: number
  stopped?: boolean
}

export interface BuyerShowCircuitState {
  consecutiveFailures: number
  threshold: number
  skippedCount: number
}

export function isCircuitBrokenTask(task: {
  status: string
  error_code?: string | null
}): boolean {
  return task.status === 'skipped' || task.error_code === 'circuit_breaker'
}

export function resolveEffectiveBatchLimit(
  batchLimit: number,
  customBatchLimit: string,
): { valid: boolean; limit: number } {
  if (batchLimit !== -1) {
    return { valid: true, limit: Math.max(0, batchLimit) }
  }
  const parsed = Number.parseInt(customBatchLimit.trim(), 10)
  if (!Number.isFinite(parsed) || parsed <= 0) {
    return { valid: false, limit: 0 }
  }
  return { valid: true, limit: Math.min(999, parsed) }
}
