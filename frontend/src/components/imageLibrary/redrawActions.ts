import { buildMain34MethodBody, main34Api } from '../../api'
import { buyerShowApi } from '../../buyerShowApi'
import { materialCenterApi } from '../../materialCenterApi'
import { RequestTimeoutError } from '../../lib/requestDeadline'
import type { FreeStudioDraft } from '../freeStudio/FreeStudioWorkbench'
import { freeStudioApi } from '../freeStudio/freeStudioApi'
import type { RedrawHandoff } from './types'

export function redrawTarget(item: RedrawHandoff) {
  if (item.target === 'buyershow' && item.task_id) return `buyer:${item.task_id}`
  if (item.target === 'main34' && item.store_id && item.item_id && item.slot_index) return `main:${item.store_id}:${item.item_id}`
  if (item.target === 'material' && item.store_id && item.item_id && isMaterial(item.material_type)) return `material:${item.store_id}:${item.item_id}`
  return null
}

function isMaterial(value: string | null): value is 'white_bg' | 'transparent' | 'scene' {
  return value === 'white_bg' || value === 'transparent' || value === 'scene'
}

export async function prepareFreeDraft(item: RedrawHandoff, prompt: string, signal: AbortSignal): Promise<FreeStudioDraft> {
  let reference
  let outputSize = item.source_options?.output_size || '2k'
  if (item.target === 'free_studio' && item.session_id && item.turn_id) {
    if (!item.source_options?.output_size) {
      const session = await freeStudioApi.getSession(item.session_id)
      outputSize = session.turns.find(turn => turn.id === item.turn_id)?.output_size || outputSize
    }
    signal.throwIfAborted()
    reference = await freeStudioApi.createReferenceFromImage({
      session_id: item.session_id, turn_id: item.turn_id, image_id: item.candidate_id, usage: 'product',
    })
  } else {
    const path = `/api/image-library/images/${encodeURIComponent(item.image_id)}/file`
    const response = await fetch(path, { credentials: 'same-origin', signal })
    if (!response.ok) throw new Error(`读取图库原图失败（HTTP ${response.status}）`)
    const blob = await response.blob()
    signal.throwIfAborted()
    const type = blob.type.split(';')[0]
    const extension = type.split('/')[1]
    if (!type.startsWith('image/') || !extension) throw new Error('图库原图不是支持的图片格式。')
    const [uploaded] = await freeStudioApi.uploadReferences([new File([blob], `reference.${extension}`, { type })], 'product')
    reference = uploaded
  }
  if (!reference) throw new Error('原图未被接收，请重试。')
  return { reference, prompt, model: item.model, aspect: item.target_aspect, outputSize, sessionId: item.session_id }
}

export class UnconfirmedRedraw extends Error {}

async function dispatch<T>(action: () => Promise<T>) {
  try { return await action() } catch (reason) {
    const status = (reason as { status?: number })?.status
    if (reason instanceof RequestTimeoutError || reason instanceof TypeError || (status !== undefined && status >= 500)) {
      throw new UnconfirmedRedraw('提交结果未确认。请先回原工作台检查任务状态，避免重复生成。')
    }
    throw reason
  }
}

export async function redrawInSource(item: RedrawHandoff, prompt: string, signal: AbortSignal) {
  const options = item.source_options
  const aspect: '1:1' | '3:4' | undefined = item.target_aspect === '1:1' || item.target_aspect === '3:4' ? item.target_aspect : undefined
  if (item.target === 'main34' && item.store_id && item.item_id && item.slot_index) {
    const { store_id, item_id, slot_index } = item
    const list = await main34Api.getItems(store_id, { q: item_id, limit: 50 })
    signal.throwIfAborted()
    const original = list.items.find(row => row.item_id === item_id)
    if (!original) throw new Error('原商品已不在主图工作台，请重新盘点。')
    if (original.status === 'generating') throw new Error('该商品正在生成，请在原工作台检查进度。')
    const body = {
      ...buildMain34MethodBody({ aiModel: item.model || undefined }),
      slot_indices: [slot_index], target_aspect: aspect, feedback: prompt,
      reference_slots: options?.reference_slots, borrow_source_slot: options?.borrow_source_slot,
    }
    const generate = ['missing_3_4', 'unscanned', 'ai_reviewing', 'pending_writeback', 'done'].includes(original.status)
      || (original.status === 'pending_human_review' && (aspect === '1:1' || Boolean(options?.reference_slots?.length)))
    const result = await dispatch(() => (generate ? main34Api.generate : main34Api.retry)(store_id, item_id, body))
    if (!['generating', 'ai_reviewing'].includes(result.status)) throw new Error('主图未进入生成或审核，请在原工作台查看结果。')
    return
  }
  if (item.target === 'material' && item.store_id && item.item_id && isMaterial(item.material_type)) {
    const { store_id, item_id, material_type } = item
    signal.throwIfAborted()
    await dispatch(() => materialCenterApi.generate(store_id, item_id, {
      material_type, target_aspect: aspect, reference_slots: options?.reference_slots,
      ai_model: item.model || undefined, review_model: options?.review_model, custom_prompt: prompt, auto_review: true,
      preset_slot_id: options?.preset_slot_id, text_mode: options?.text_mode, text_blocks: options?.text_blocks,
    }))
    return
  }
  if (item.target === 'buyershow' && item.task_id) {
    const task = await buyerShowApi.getTask(item.task_id)
    signal.throwIfAborted()
    if (task.status === 'running') throw new Error('该买家秀任务正在生成，请在原工作台检查进度。')
    const ratio = options?.aspect_ratio || task.aspect_ratio
    const result = await dispatch(() => buyerShowApi.regenerateTask(task.task_id, {
      mode: options?.mode === 'single' || options?.mode === 'triptych' ? options.mode : task.mode,
      engine_mode: options?.engine_mode || task.engine_mode,
      aspect_ratio: ratio === '16:9' || ratio === '9:16' ? ratio : undefined,
      draw_count: options?.draw_count || task.draw_count,
      enable_fission: options?.enable_fission ?? task.enable_fission,
      ai_model: item.model || task.generation_model || undefined,
      review_model: options?.review_model || task.review_model || undefined,
      custom_prompt: prompt, color_id: task.matched_color_id || undefined, product_profile: task.product_profile ?? undefined,
    }))
    if (['failed', 'stopped', 'skipped'].includes(result.status)) throw new Error('买家秀重跑未完成，请检查原工作台后重试。')
    return
  }
  throw new Error('找不到这张图对应的商品、格位或任务，可将原图带到自由生图。')
}
