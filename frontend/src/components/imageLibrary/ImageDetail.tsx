import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatBytes, formatTime, limitationLabel, parseTags, promptOriginLabel, reviewLabel, sourceLabel } from './helpers'
import { ImagePreview } from './ImagePreview'
import { LibraryDialog } from './LibraryDialog'
import type { ImageLibraryImage } from './types'

const button = 'rounded border border-gray-300 bg-white px-3 py-2 text-xs hover:bg-gray-50 disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-indigo-500'

function referenceLink(value: string) {
  return /^https?:\/\//i.test(value) || /^\/api\/(?:buyershow|image-library|free-studio)\//.test(value) ? value : undefined
}

export function ImageDetail({ item, busy, onClose, onSaveTags, onDownload, onPackage, onRedraw, onFreeRedraw, onPsd, onFavorite, onCopyPrompt }: {
  item: ImageLibraryImage
  busy: boolean
  onClose: () => void
  onSaveTags: (tags: string[]) => Promise<void>
  onDownload: () => void
  onPackage: () => void
  onRedraw: () => void
  onFreeRedraw?: () => void
  onPsd: () => void
  onFavorite: () => void
  onCopyPrompt: () => void
}) {
  const { t, i18n } = useTranslation()
  const [tagsText, setTagsText] = useState(item.tags.join(', '))
  const [validation, setValidation] = useState('')
  const tagsId = useId()
  const missing = t('imageLibrary.notRecorded', '未记录')
  return (
    <LibraryDialog title={t('imageLibrary.detail', '图片与生成记录')} onClose={onClose}>
      <div className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-gray-200 bg-white px-4 py-3">
        <h2 className="text-sm font-semibold">{t('imageLibrary.detail', '图片与生成记录')}</h2>
        <button type="button" className={button} onClick={onClose}>{t('imageLibrary.close', '关闭')}</button>
      </div>
      <div className="grid gap-4 p-4 md:grid-cols-2">
        <div className="space-y-3">
          <div className="rounded-lg bg-gray-100 p-2"><ImagePreview url={item.image_url} label={item.title || item.name} /></div>
          <p className="break-words text-sm font-medium">{item.title || item.name}</p>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-2 text-xs">
            <dt className="text-gray-500">{t('imageLibrary.sourceLabel', '来源')}</dt><dd>{sourceLabel(t, item.source)}</dd>
            <dt className="text-gray-500">{t('imageLibrary.store', '店铺')}</dt><dd>{item.store_name || t('imageLibrary.unassigned', '未归属店铺')}</dd>
            <dt className="text-gray-500">{t('imageLibrary.model', '模型')}</dt><dd className="break-all">{item.model || missing}</dd>
            <dt className="text-gray-500">{t('imageLibrary.time', '时间')}</dt><dd>{formatTime(item.created_at, i18n.language)}</dd>
            <dt className="text-gray-500">{t('imageLibrary.reviewLabel', '审核状态')}</dt><dd>{reviewLabel(t, item.review_status)}</dd>
            <dt className="text-gray-500">{t('imageLibrary.dimensions', '尺寸 / 大小')}</dt><dd>{item.width && item.height ? `${item.width}×${item.height}` : '—'} / {item.size_bytes ? formatBytes(item.size_bytes) : '—'}</dd>
          </dl>
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={busy} className="rounded bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50" onClick={onRedraw}>
              {t('imageLibrary.redraw', '用此图重画')}
            </button>
            {onFreeRedraw && <button type="button" disabled={busy} className={button} onClick={onFreeRedraw}>{t('imageLibrary.freeRedraw', '到自由生图重画')}</button>}
            <button type="button" disabled={busy} className={button} onClick={onDownload}>{t('imageLibrary.download', '单图下载')}</button>
            {item.source !== 'imported' && <button type="button" disabled={busy} className={button} onClick={onPackage}>{t('imageLibrary.package', '打包提示词和图片')}</button>}
            <button type="button" disabled={busy} className={button} onClick={onPsd}>{t('imageLibrary.exportPsd', '下载 PSD（单层）')}</button>
            <button type="button" disabled={busy} className={button} onClick={onFavorite} aria-pressed={!!item.favorite}>
              {item.favorite ? t('imageLibrary.unfavorite', '取消收藏') : t('imageLibrary.favorite', '收藏素材与提示词')}
            </button>
          </div>
        </div>
        <div className="min-w-0 space-y-4 text-xs">
          <section>
            <h3 className="mb-2 font-semibold">{t('imageLibrary.prompt', '提示词')} · {promptOriginLabel(t, item.prompt_origin)}</h3>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-gray-200 bg-gray-50 p-3 font-sans leading-6">{item.prompt || missing}</pre>
            {item.prompt && <button type="button" className={`${button} mt-2`} onClick={onCopyPrompt}>{t('imageLibrary.copyPrompt', '复制提示词')}</button>}
            {item.custom_prompt && item.custom_prompt !== item.prompt && <p className="mt-2 whitespace-pre-wrap break-words text-gray-600">{t('imageLibrary.customPrompt', '用户附加词')}：{item.custom_prompt}</p>}
          </section>
          <section>
            <h3 className="mb-2 font-semibold">{t('imageLibrary.references', '参考图')}</h3>
            <ul className="space-y-1 break-all text-gray-600">
              {item.reference_images.length ? item.reference_images.map((reference, index) => (
                <li key={`${index}-${reference}`}>{referenceLink(reference)
                  ? <a className="text-indigo-600 underline" href={referenceLink(reference)} target="_blank" rel="noopener noreferrer">{reference}</a>
                  : reference}</li>
              )) : <li>{missing}</li>}
            </ul>
          </section>
          <section className="grid gap-3 sm:grid-cols-2">
            <div><h3 className="mb-2 font-semibold">{t('imageLibrary.aiReview', 'AI 审核')}</h3><pre className="max-h-44 overflow-auto whitespace-pre-wrap break-words rounded bg-gray-50 p-2">{item.ai_review ? JSON.stringify(item.ai_review, null, 2) : missing}</pre></div>
            <div><h3 className="mb-2 font-semibold">{t('imageLibrary.humanReview', '人工审核')}</h3><pre className="max-h-44 overflow-auto whitespace-pre-wrap break-words rounded bg-gray-50 p-2">{item.human_review ? JSON.stringify(item.human_review, null, 2) : missing}</pre></div>
          </section>
          {item.generation_note && <details><summary className="cursor-pointer font-medium">{t('imageLibrary.generationNote', '生成备注与处理参数')}</summary><pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded bg-gray-50 p-2">{item.generation_note}</pre></details>}
          <form className="space-y-2 border-t border-gray-200 pt-3" onSubmit={event => {
            event.preventDefault()
            const tags = parseTags(tagsText)
            if (tags.length > 32 || tags.some(tag => tag.length > 64)) {
              setValidation(t('imageLibrary.tagLimit', '最多 32 个标签，每个最多 64 字'))
              return
            }
            setValidation('')
            void onSaveTags(tags)
          }}>
            <label htmlFor={tagsId} className="block font-semibold">{t('imageLibrary.imageTags', '图片标签')}</label>
            <input id={tagsId} value={tagsText} onChange={event => setTagsText(event.target.value)}
              className="w-full rounded border border-gray-300 px-3 py-2" placeholder={t('imageLibrary.tagPlaceholder', '多个标签用逗号分隔')} />
            {validation && <p role="alert" className="text-rose-700">{validation}</p>}
            <button type="submit" disabled={busy} className={button}>{t('imageLibrary.saveTags', '保存标签')}</button>
          </form>
          {item.limitations.length > 0 && <ul className="space-y-1 rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-900">
            {item.limitations.map(limit => <li key={limit}>{limitationLabel(t, limit)}</li>)}
          </ul>}
        </div>
      </div>
    </LibraryDialog>
  )
}
