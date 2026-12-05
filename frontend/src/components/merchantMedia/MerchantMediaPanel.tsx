import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { merchantMediaApi, mediaErrorMessage, type Capabilities, type Crop, type Quota, type VideoReuse } from './merchantMediaApi'

const section = 'space-y-2 rounded-lg border bg-white p-4'
const button = 'rounded bg-indigo-600 px-3 py-1.5 text-white disabled:opacity-50'
const input = 'w-24 rounded border px-2 py-1'

export function MerchantMediaPanel({ storeId }: { storeId: string }) {
  return <MerchantMediaBody key={storeId} storeId={storeId} />
}

function useRequestLifetime() {
  const controller = useRef<AbortController | null>(null)
  useEffect(() => {
    const scope = new AbortController()
    controller.current = scope
    return () => scope.abort()
  }, [])
  return controller
}

function MerchantMediaBody({ storeId }: { storeId: string }) {
  const { t } = useTranslation()
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const scope = new AbortController()
    void merchantMediaApi.capabilities(storeId, scope.signal)
      .then(value => { if (!scope.signal.aborted) setCapabilities(value) })
      .catch(reason => { if (!scope.signal.aborted) setError(mediaErrorMessage(reason)) })
    return () => scope.abort()
  }, [storeId])

  return <div className="space-y-3 text-sm text-gray-800">
    <h2 className="text-lg font-semibold">{t('merchantMedia.title', '千牛媒体工具')}</h2>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
    <QuotaSection storeId={storeId} capability={capabilities?.quota} />
    <CropSection storeId={storeId} capability={capabilities?.crop} />
    <VideoSection storeId={storeId} capability={capabilities?.video_reuse} />
  </div>
}

function QuotaSection({ storeId, capability }: { storeId: string; capability?: Capabilities['quota'] }) {
  const { t } = useTranslation()
  const [threshold, setThreshold] = useState('80')
  const [quota, setQuota] = useState<Quota | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const lifetime = useRequestLifetime()

  async function refresh(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted) return
    setPending(true)
    setError('')
    setQuota(null)
    try { setQuota(await merchantMediaApi.quota(storeId, threshold, signal)) }
    catch (reason) { if (!signal.aborted) setError(mediaErrorMessage(reason)) }
    finally { if (!signal.aborted) setPending(false) }
  }

  return <section className={section}>
    <h3 className="font-semibold">{t('merchantMedia.quota', '图片空间容量')}</h3>
    <p className="text-xs text-gray-600">{t('merchantMedia.quotaHint', '仅查询本店的淘宝开放平台授权。提醒在每次手动查询时计算，不做后台推送。')}</p>
    {capability && !capability.store_bound && <p className="text-amber-800">{t('merchantMedia.quotaUnconfigured', '当前店铺尚未配置图片容量查询的店铺绑定。')}</p>}
    <form onSubmit={refresh} className="flex flex-wrap items-center gap-2">
      <label className="flex items-center gap-2">{t('merchantMedia.threshold', '容量提醒阈值（%）')}
        <input className={input} type="number" min={1} max={100} step={1} required value={threshold} disabled={pending} onChange={event => { setThreshold(event.target.value); setQuota(null) }} />
      </label>
      <button className={button} disabled={!capability?.store_bound || pending}>{t('merchantMedia.refresh', '查询图片空间')}</button>
    </form>
    <div role="status" aria-live="polite">
      {pending && t('merchantMedia.quotaLoading', '正在核对授权并查询图片空间…')}
      {quota && <div className="space-y-2">
        <dl className="flex flex-wrap gap-3">
          <div><dt>{t('merchantMedia.used', '已用')}</dt><dd className="font-medium">{quota.used}</dd></div>
          <div><dt>{t('merchantMedia.total', '总容量')}</dt><dd className="font-medium">{quota.total}</dd></div>
          <div><dt>{t('merchantMedia.remaining', '剩余')}</dt><dd className="font-medium">{quota.remaining}</dd></div>
        </dl>
        {quota.usage_percent !== null && <p>{t('merchantMedia.usage', '已用比例约 {{percent}}%', { percent: quota.usage_percent })}</p>}
        {quota.status === 'full' && <p className="text-rose-700">{t('merchantMedia.full', '图片空间已满，请在千牛图片空间管理容量。')}</p>}
        {quota.status === 'warning' && <p className="text-amber-800">{t('merchantMedia.warning', '使用量已达 {{threshold}}% 提醒阈值。', { threshold: quota.warn_at })}</p>}
      </div>}
    </div>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}

function CropSection({ storeId, capability }: { storeId: string; capability?: Capabilities['crop'] }) {
  const { t } = useTranslation()
  const [file, setFile] = useState<File | null>(null)
  const [width, setWidth] = useState('')
  const [result, setResult] = useState<Crop | null>(null)
  const [url, setUrl] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const lifetime = useRequestLifetime()
  useEffect(() => {
    if (!result) return
    const objectUrl = URL.createObjectURL(result.image)
    setUrl(objectUrl)
    return () => URL.revokeObjectURL(objectUrl)
  }, [result])

  async function crop(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted) return
    if (!file || !capability?.available) return
    setError('')
    setResult(null)
    setUrl('')
    if (file.size > capability.max_bytes) {
      setError(t('merchantMedia.fileTooLarge', '文件超过 {{size}} MiB。', { size: capability.max_bytes / 1024 ** 2 }))
      return
    }
    setPending(true)
    try { setResult(await merchantMediaApi.crop(storeId, file, width, signal)) }
    catch (reason) { if (!signal.aborted) setError(mediaErrorMessage(reason)) }
    finally { if (!signal.aborted) setPending(false) }
  }

  return <section className={section}>
    <h3 className="font-semibold">{t('merchantMedia.crop', '3:4 快速裁切')}</h3>
    <p className="text-xs text-gray-600">{t('merchantMedia.cropHint', '在本机服务裁切并下载，不生成式重绘、不拉伸，也不上传千牛；官方裁切接口参数未验证。')}</p>
    {capability && !capability.available && <p className="text-amber-800">{t('merchantMedia.cropUnavailable', '本地服务缺少 Pillow，无法裁切。')}</p>}
    <form onSubmit={crop} className="space-y-2">
      <label className="block">{t('merchantMedia.selectImage', '选择 JPG、PNG 或 WebP 图片')}
        <input className="block max-w-full" type="file" accept="image/jpeg,image/png,image/webp" disabled={pending || !capability?.available} onChange={event => { setFile(event.target.files?.[0] ?? null); setResult(null); setUrl(''); setError('') }} />
      </label>
      <label className="flex flex-wrap items-center gap-2">{t('merchantMedia.cropWidth', '输出宽度（可选，留空自动）')}
        <input className={input} type="number" min={3} max={capability?.max_output_width} step={3} value={width} disabled={pending || !capability?.available} onChange={event => { setWidth(event.target.value); setResult(null); setUrl('') }} />
      </label>
      <button className={button} disabled={!capability?.available || !file || pending}>{t('merchantMedia.runCrop', '裁切图片')}</button>
    </form>
    <div role="status" aria-live="polite">
      {pending && t('merchantMedia.cropping', '正在裁切…')}
      {result && <p>{t('merchantMedia.cropSize', '输出尺寸：{{width}} × {{height}} px', { width: result.width, height: result.height })}</p>}
    </div>
    {result && url && <div className="space-y-2">
      <img src={url} alt={t('merchantMedia.preview', '3:4 裁切预览')} className="max-h-52 max-w-full rounded" />
      <a className="text-indigo-700 underline" href={url} download={result.image.type === 'image/png' ? 'crop-3x4.png' : 'crop-3x4.jpg'}>{t('merchantMedia.download', '下载裁切图')}</a>
    </div>}
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}

function VideoSection({ storeId, capability }: { storeId: string; capability?: Capabilities['video_reuse'] }) {
  const { t } = useTranslation()
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<VideoReuse | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const lifetime = useRequestLifetime()

  async function check(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const signal = lifetime.current?.signal
    if (!signal || signal.aborted) return
    if (!file || !capability?.adapter_configured) return
    setError('')
    setResult(null)
    if (file.size > capability.max_bytes) {
      setError(t('merchantMedia.fileTooLarge', '文件超过 {{size}} MiB。', { size: capability.max_bytes / 1024 ** 2 }))
      return
    }
    setPending(true)
    try { setResult(await merchantMediaApi.videoReuse(storeId, file, signal)) }
    catch (reason) { if (!signal.aborted) setError(mediaErrorMessage(reason)) }
    finally { if (!signal.aborted) setPending(false) }
  }

  const messages = {
    unconfigured: t('merchantMedia.videoUnconfigured', '当前店铺尚未配置可确认视频归属和就绪状态的适配器。'),
    miss: t('merchantMedia.videoMiss', '没有同店已核实的相同内容记录；未上传到千牛。'),
    reused: t('merchantMedia.videoHit', '平台已再次确认同店视频可复用：{{id}}。未上传或绑定。', { id: result?.video_id }),
    unconfirmed: t('merchantMedia.videoUnconfirmed', '有同店记录，但平台未确认仍可用；未复用或重新上传。'),
    index_unavailable: t('merchantMedia.videoIndexError', '本地视频摘要索引暂不可用；未查询或上传到平台。'),
  }
  return <section className={section}>
    <h3 className="font-semibold">{t('merchantMedia.video', '视频秒传复用检查')}</h3>
    <p className="text-xs text-gray-600">{t('merchantMedia.videoHint', '文件仅传给本机服务计算摘要。只有同店既有记录且平台再次确认才可复用；本功能不绑定商品，未实店验证。')}</p>
    {capability && !capability.adapter_configured && <p className="text-amber-800">{messages.unconfigured}</p>}
    <form onSubmit={check} className="space-y-2">
      <label className="block">{t('merchantMedia.selectVideo', '选择本地视频')}
        <input className="block max-w-full" type="file" accept="video/*" disabled={pending || !capability?.adapter_configured} onChange={event => { setFile(event.target.files?.[0] ?? null); setResult(null); setError('') }} />
      </label>
      <button className={button} disabled={!capability?.adapter_configured || !file || pending}>{t('merchantMedia.checkVideo', '检查同店视频复用')}</button>
    </form>
    <div role="status" aria-live="polite">{pending ? t('merchantMedia.videoLoading', '正在检查视频内容摘要…') : result && messages[result.status]}</div>
    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
