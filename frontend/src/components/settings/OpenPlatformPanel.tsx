import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'

type Platform = 'taobao' | 'pdd' | 'douyin'
interface MethodInfo {
  method: string
  params: Record<string, unknown>
  required: string[]
  allowed: string[]
  warning: string
}
interface PlatformConfig {
  platform: Platform
  configured: boolean
  fields: Record<string, { set: boolean; masked: string }>
  methods: MethodInfo[]
  notice: string
}
interface OpenPlatformConfig { platforms: PlatformConfig[] }
export type VideoUploadChannel = 'page' | 'direct'

const openPlatformApi = {
  config: () => api.get('/api/open-platform/config') as Promise<OpenPlatformConfig>,
  save: (platform: Platform, body: Record<string, unknown>) =>
    api.put(`/api/open-platform/config/${platform}`, body) as Promise<PlatformConfig>,
  test: (platform: Platform) => api.post(`/api/open-platform/${platform}/test`),
  read: (platform: Platform, method: string, params: Record<string, unknown>) =>
    api.post(`/api/open-platform/${platform}/read`, { method, params }),
}

function errorMessage(error: unknown): string {
  if (error && typeof error === 'object' && 'detail' in error) {
    const detail = error.detail
    if (typeof detail === 'string') return detail
    if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') return detail.message
  }
  return error instanceof Error ? error.message : String(error)
}

export function VideoUploadChannelSelect({
  value = 'page', onChange, disabled = false, directAvailable = true,
}: {
  value?: VideoUploadChannel
  onChange: (value: VideoUploadChannel) => void
  disabled?: boolean
  directAvailable?: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-xs font-medium text-gray-700">
        {t('openPlatform.videoChannel', '视频上传通道')}
      </label>
      <select id={id} value={value} disabled={disabled}
        onChange={event => onChange(event.target.value as VideoUploadChannel)}
        className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm disabled:opacity-50">
        <option value="page">{t('openPlatform.videoPage', '页面上传（默认）')}</option>
        <option value="direct" disabled={!directAvailable}>{t('openPlatform.videoDirect', '直连分片上传（需配置适配器）')}</option>
      </select>
      <p className="text-xs text-gray-500">
        {t('openPlatform.videoHint', '直连失败会直接报错，不会自动切换通道；私有上传协议未验证时不可用。')}
      </p>
    </div>
  )
}

function PlatformForm({ config, isAdmin, onSaved }: {
  config: PlatformConfig
  isAdmin: boolean
  onSaved: (config: PlatformConfig) => void
}) {
  const { t } = useTranslation()
  const id = useId()
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [method, setMethod] = useState(config.methods[0]?.method ?? '')
  const [params, setParams] = useState(JSON.stringify(config.methods[0]?.params ?? {}, null, 2))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [result, setResult] = useState<unknown>(null)
  const selected = config.methods.find(entry => entry.method === method)
  const labels: Record<string, string> = {
    app_key: t('openPlatform.appKey', 'AppKey'),
    app_secret: t('openPlatform.appSecret', 'AppSecret'),
    session_key: t('openPlatform.sessionKey', 'SessionKey'),
    access_token: t('openPlatform.accessToken', 'AccessToken'),
  }

  const run = async (operation: () => Promise<void>) => {
    setBusy(true)
    setError('')
    setNotice('')
    setResult(null)
    try { await operation() } catch (failure) { setError(errorMessage(failure)) }
    finally { setBusy(false) }
  }
  const save = () => run(async () => {
    const patch = Object.fromEntries(Object.entries(draft).filter(([, value]) => value.trim()))
    onSaved(await openPlatformApi.save(config.platform, patch))
    setDraft({})
    setNotice(t('openPlatform.saved', '已保存，凭证已加密存储'))
  })
  const query = () => run(async () => {
    let parsed: unknown
    try { parsed = JSON.parse(params) } catch { throw new Error(t('openPlatform.invalidJson', '查询参数必须是合法的 JSON 对象')) }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error(t('openPlatform.invalidJson', '查询参数必须是合法的 JSON 对象'))
    }
    setResult(await openPlatformApi.read(config.platform, method, parsed as Record<string, unknown>))
  })

  return (
    <div className="space-y-4">
      <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
        {config.platform === 'taobao'
          ? t('openPlatform.topNotice', '仅天猫/企业店可用；淘宝 C 店不支持自研 TOP 接入。')
          : t('openPlatform.otherNotice', '需在对应开放平台创建应用并取得店铺授权；当前授权未实店验证。')}
      </p>
      <p className="text-xs text-gray-500">{t('openPlatform.isolatedApp', '每个平台保存一套应用及店铺授权，请核对 SessionKey / AccessToken 对应的店铺。')}</p>
      {isAdmin ? (
        <form onSubmit={event => { event.preventDefault(); void save() }} className="space-y-3">
          {Object.entries(config.fields).map(([field, state]) => (
            <div key={field}>
              <label htmlFor={`${id}-${field}`} className="mb-1 block text-xs font-medium text-gray-700">{labels[field] ?? field}</label>
              <input id={`${id}-${field}`} type="password" autoComplete="new-password" maxLength={8192}
                disabled={busy} value={draft[field] ?? ''} placeholder={state.masked || t('openPlatform.notSet', '未配置')}
                onChange={event => setDraft(previous => ({ ...previous, [field]: event.target.value }))}
                className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500" />
            </div>
          ))}
          <p className="text-xs text-gray-500">{t('openPlatform.keepSecret', '留空保留已有凭证，保存后仅显示掩码。授权到期后请在开放平台重新授权并更新。')}</p>
          <button type="submit" disabled={busy || !Object.values(draft).some(value => value.trim())}
            className="rounded-lg bg-indigo-600 px-3 py-2 text-xs text-white disabled:opacity-40">
            {t('openPlatform.save', '保存凭证')}
          </button>
        </form>
      ) : <p className="text-xs text-gray-500">{t('openPlatform.adminOnly', '仅管理员可配置凭证和执行查询。')}</p>}
      {isAdmin && (
        <div className="space-y-3 border-t border-gray-100 pt-3">
          <button type="button" disabled={busy || !config.configured}
            onClick={() => void run(async () => { setResult(await openPlatformApi.test(config.platform)) })}
            className="rounded-lg border border-gray-300 px-3 py-2 text-xs disabled:opacity-40">
            {t('openPlatform.test', '测试连通性')}
          </button>
          <label htmlFor={`${id}-method`} className="block text-xs font-medium text-gray-700">{t('openPlatform.method', '只读方法')}</label>
          <select id={`${id}-method`} value={method} disabled={busy} onChange={event => {
            const next = config.methods.find(entry => entry.method === event.target.value)
            setMethod(event.target.value)
            setParams(JSON.stringify(next?.params ?? {}, null, 2))
            setResult(null)
          }} className="w-full rounded-lg border border-gray-300 px-3 py-2 text-xs">
            {config.methods.map(entry => <option key={entry.method} value={entry.method}>{entry.method}</option>)}
          </select>
          {selected && <p className="text-xs text-amber-700">{selected.warning}</p>}
          {selected && <p className="break-words text-xs text-gray-500">
            {t('openPlatform.paramHint', '允许参数：{{allowed}}；必填：{{required}}', {
              allowed: selected.allowed.join(', '), required: selected.required.join(', ') || t('openPlatform.none', '无'),
            })}
          </p>}
          <label htmlFor={`${id}-params`} className="block text-xs font-medium text-gray-700">{t('openPlatform.params', '查询参数（JSON）')}</label>
          <textarea id={`${id}-params`} rows={6} value={params} disabled={busy}
            onChange={event => setParams(event.target.value)}
            className="w-full rounded-lg border border-gray-300 p-3 font-mono text-xs" />
          <button type="button" disabled={busy || !config.configured || !method} onClick={() => void query()}
            className="rounded-lg border border-indigo-300 px-3 py-2 text-xs text-indigo-700 disabled:opacity-40">
            {t('openPlatform.query', '执行只读查询')}
          </button>
        </div>
      )}
      {error && <p role="alert" className="break-words text-xs text-red-600">{error}</p>}
      {notice && <p role="status" className="text-xs text-green-700">{notice}</p>}
      {result !== null && <pre aria-label={t('openPlatform.result', '调用结果')} className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-3 text-xs">{JSON.stringify(result, null, 2)}</pre>}
    </div>
  )
}

export function OpenPlatformPanel({ isAdmin }: { isAdmin: boolean }) {
  const { t } = useTranslation()
  const id = useId()
  const [data, setData] = useState<OpenPlatformConfig | null>(null)
  const [platform, setPlatform] = useState<Platform>('taobao')
  const [error, setError] = useState('')
  useEffect(() => {
    let cancelled = false
    void openPlatformApi.config().then(config => {
      if (cancelled) return
      if (!Array.isArray(config?.platforms)) {
        throw new Error(t('openPlatform.configUnavailable'))
      }
      setData(config)
      setError('')
    }).catch(failure => { if (!cancelled) setError(errorMessage(failure)) })
    return () => { cancelled = true }
  }, [t])
  const config = data?.platforms.find(entry => entry.platform === platform)
  return (
    <section id="open-platform" className="space-y-4 rounded-xl border border-gray-200 bg-white p-4">
      <h3 className="text-sm font-semibold text-gray-800">{t('openPlatform.title', '开放平台（只读）')}</h3>
      {error && <p role="alert" className="text-xs text-red-600">{error}</p>}
      {!data && !error && <p role="status" className="text-xs text-gray-500">{t('openPlatform.loading', '正在读取配置…')}</p>}
      {data && <>
        <label htmlFor={id} className="block text-xs font-medium text-gray-700">{t('openPlatform.platform', '平台')}</label>
        <select id={id} value={platform} onChange={event => setPlatform(event.target.value as Platform)}
          className="w-full rounded-lg border border-gray-300 px-3 py-2 text-sm">
          <option value="taobao">{t('openPlatform.taobao', '淘宝 TOP')}</option>
          <option value="pdd">{t('openPlatform.pdd', '拼多多')}</option>
          <option value="douyin">{t('openPlatform.douyin', '抖音 / 抖店')}</option>
        </select>
        {config && <PlatformForm key={platform} config={config} isAdmin={isAdmin} onSaved={saved => setData(previous => previous && ({
          platforms: previous.platforms.map(entry => entry.platform === saved.platform ? saved : entry),
        }))} />}
      </>}
    </section>
  )
}
