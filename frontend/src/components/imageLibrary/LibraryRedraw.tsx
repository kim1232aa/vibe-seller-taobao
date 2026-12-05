import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { FreeStudioWorkbench, type FreeStudioDraft } from '../freeStudio/FreeStudioWorkbench'
import { imageLibraryApi } from './api'
import { promptOriginLabel, sourceLabel } from './helpers'
import { ImagePreview } from './ImagePreview'
import { prepareFreeDraft, redrawInSource, redrawTarget, UnconfirmedRedraw } from './redrawActions'
import type { RedrawHandoff } from './types'

const dispatched = new Set<string>()
const inFlight = new Set<string>()
const unconfirmed = new Set<string>()
const button = 'rounded-lg border border-gray-300 bg-white px-4 py-2 hover:bg-gray-50 disabled:opacity-50'

export function LibraryRedraw({ imageId, free }: { imageId: string; free: boolean }) {
  return <RedrawLoader key={JSON.stringify([imageId, free])} imageId={imageId} free={free} />
}

function RedrawLoader({ imageId, free }: { imageId: string; free: boolean }) {
  const { t } = useTranslation()
  const [item, setItem] = useState<RedrawHandoff | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    void imageLibraryApi.redraw(imageId, controller.signal).then(value => {
      if (!controller.signal.aborted) setItem(value)
    }).catch(reason => {
      if (!controller.signal.aborted) setError(String(reason))
    })
    return () => controller.abort()
  }, [imageId, attempt])
  if (item) return <RedrawForm item={item} free={free} />
  if (error) return <div className="p-4 text-sm" role="alert">{error}{' '}
    <button type="button" className={button} onClick={() => { setError(''); setAttempt(value => value + 1) }}>{t('common.retry', '重试')}</button>
  </div>
  return <p role="status" className="p-4 text-sm">{t('sellerTools.preparingImage', '正在读取图库原图…')}</p>
}

function RedrawForm({ item, free }: { item: RedrawHandoff; free: boolean }) {
  const { t } = useTranslation()
  const [prompt, setPrompt] = useState(item.prompt || item.custom_prompt)
  const [feedback, setFeedback] = useState(item.custom_prompt)
  const [draft, setDraft] = useState<FreeStudioDraft | null>(null)
  const target = free ? null : redrawTarget(item)
  const unknownMessage = t('imageLibrary.redrawUnconfirmed', '提交结果未确认。请先回原工作台检查任务状态，避免重复生成。')
  const [error, setError] = useState(() => target && unconfirmed.has(target) ? unknownMessage : '')
  const [busy, setBusy] = useState(false)
  const [sent, setSent] = useState(() => dispatched.has(item.image_id))
  const operation = useRef<AbortController | null>(null)
  useEffect(() => () => operation.current?.abort(), [])
  const run = async (withOriginal: boolean) => {
    if (operation.current || (!withOriginal && (!target || dispatched.has(item.image_id)))) return
    if (!withOriginal && target && unconfirmed.has(target)) { setError(unknownMessage); return }
    if (!withOriginal && target && inFlight.has(target)) {
      setError(t('imageLibrary.redrawAlreadyRunning', '该商品或任务已有重画请求在处理中，请稍后到原工作台检查。'))
      return
    }
    const controller = new AbortController()
    operation.current = controller
    if (!withOriginal && target) inFlight.add(target)
    setError('')
    setBusy(true)
    try {
      if (withOriginal) {
        const prepared = await prepareFreeDraft(item, prompt, controller.signal)
        if (!controller.signal.aborted) setDraft(prepared)
      } else {
        await redrawInSource(item, feedback, controller.signal)
        dispatched.add(item.image_id)
        if (!controller.signal.aborted) setSent(true)
      }
    } catch (reason) {
      if (reason instanceof UnconfirmedRedraw && target) unconfirmed.add(target)
      if (!controller.signal.aborted) setError(reason instanceof UnconfirmedRedraw ? unknownMessage : reason instanceof Error ? reason.message : String(reason))
    } finally {
      if (!withOriginal && target) inFlight.delete(target)
      operation.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  if (draft) return <FreeStudioWorkbench initialDraft={draft} />
  const fields = [
    [t('imageLibrary.sourceLabel', '来源'), sourceLabel(t, item.target)],
    [t('imageLibrary.redrawItem', '商品 / 任务'), item.item_id || item.task_id || item.session_id],
    [t('imageLibrary.redrawSlot', '格位 / 素材类型'), item.slot_index ? `#${item.slot_index}` : item.material_type],
    [t('imageLibrary.model', '模型'), item.model],
    [t('imageLibrary.redrawAspect', '比例 / 分辨率'), [item.target_aspect, item.source_options?.output_size].filter(Boolean).join(' · ')],
  ]
  return <section className="grid gap-5 p-4 text-sm md:grid-cols-[minmax(12rem,22rem)_minmax(0,1fr)]">
    <ImagePreview url={item.reference_image_url} label={t('sellerTools.original', '图库原图')} />
    <div className="min-w-0 space-y-3">
      <h2 className="text-lg font-semibold">{t('imageLibrary.redraw', '用此图重画')}</h2>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 break-all">
        {fields.map(([label, value]) => <div key={label} className="contents"><dt className="text-gray-500">{label}</dt><dd>{value || t('imageLibrary.notRecorded', '未记录')}</dd></div>)}
      </dl>
      {!!Object.keys(item.source_options || {}).length && <details>
        <summary>{t('imageLibrary.generationNote', '已保存的参数')}</summary>
        <pre className="overflow-auto rounded bg-gray-50 p-2">{JSON.stringify(item.source_options, null, 2)}</pre>
      </details>}
      <label className="block">{t('imageLibrary.prompt', '提示词')} · {promptOriginLabel(t, item.prompt_origin)}
        <textarea disabled={busy} className="mt-2 block w-full rounded-lg border p-3" rows={6} value={prompt} onChange={e => setPrompt(e.target.value)} />
      </label>
      <p className="text-gray-600">{t('imageLibrary.redrawFreeScope', '自由生图草稿以当前原图为参考，不会自动生成。')}</p>
      <button disabled={busy} type="button" className={button} onClick={() => void run(true)}>{t('imageLibrary.openDraft', '打开自由生图草稿')}</button>
      {target && <div className="space-y-2 border-t pt-3">
        <p className="text-gray-600">{t('imageLibrary.redrawSourceScope', '原工作台会使用该商品格位或任务的原有参考素材，不会把图库成图当作参考。')}</p>
        <label className="block">{t('imageLibrary.customPrompt', '用户附加词')}
          <textarea disabled={busy || sent} className="mt-2 block w-full rounded-lg border p-3" rows={3} value={feedback} onChange={e => setFeedback(e.target.value)} />
        </label>
        <button disabled={busy || sent || dispatched.has(item.image_id) || unconfirmed.has(target)} type="button" className={button} onClick={() => void run(false)}>{t('imageLibrary.runSource', '在原工作台重跑')}</button>
      </div>}
      {busy && <p role="status">{t('common.loading', '处理中…')}</p>}
      {sent && <p role="status">{t('sellerTools.redrawSubmitted', '重画已提交；请到原工作台查看进度。')}</p>}
      {error && <p role="alert" className="text-red-700">{error}</p>}
    </div>
  </section>
}
