import { buyerShowApi } from '../../buyerShowApi'
import type {
  BuyerShowBatchGeneratePayload,
  BuyerShowBatchGenerateResult,
} from './batchTypes'

export function submitBatchGenerate(
  payload: BuyerShowBatchGeneratePayload,
): Promise<BuyerShowBatchGenerateResult> {
  return buyerShowApi.batchGenerate(
    payload as Parameters<typeof buyerShowApi.batchGenerate>[0],
  ) as Promise<BuyerShowBatchGenerateResult>
}
