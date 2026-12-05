import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatVideoStudioError } from '../../videoStudioApi'
import type { VideoProject } from '../../videoStudioTypes'
import { reverseApi, type ReverseCapabilities, type ReverseOptions, type ReverseState, type TranscribeMode } from './reverseApi'
import { ReverseTables, TranscriptPreview } from './ReverseTables'

export interface ReverseMigratePanelProps {
  project: VideoProject
  busy: boolean
  onProjectUpdated: (project: VideoProject) => void
}
const defaults: ReverseOptions = {
  batch_enabled: false, transcribe_mode: 'auto', cloud_model: 'whisper-1',
  local_model: 'base', repair_max_rounds: 2,
}
const inputClass = 'border border-gray-300 rounded-lg px-2 py-1.5 text-xs bg-white disabled:opacity-50'
const buttonClass = 'border border-indigo-200 rounded-lg px-3 py-1.5 text-xs text-indigo-700 hover:bg-indigo-50 disabled:opacity-50'

export function ReverseMigratePanel(props: ReverseMigratePanelProps) {
  return <ProjectReverseMigratePanel key={props.project.id} {...props} />
}

function ProjectReverseMigratePanel({ project, busy, onProjectUpdated }: ReverseMigratePanelProps) {
  const { t } = useTranslation()
  const prefix = useId()
  const [state, setState] = useState<ReverseState | null>(null)
  const [options, setOptions] = useState<ReverseOptions>(defaults)
  const [capabilities, setCapabilities] = useState<ReverseCapabilities | null>(null)
  const [path, setPath] = useState('')
  const [facts, setFacts] = useState('')
  const [chosenIds, setChosenIds] = useState<string[] | null>(null)
  const [running, setRunning] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const mounted = useRef(true)
  const inFlight = useRef(false)
  const disabled = busy || running || loading
  const assetIds = chosenIds !== null
    ? chosenIds.filter(id => project.assets.some(asset => asset.asset_id === id))
    : project.confirmations.images.asset_ids.length
      ? project.confirmations.images.asset_ids.filter(id => project.assets.some(asset => asset.asset_id === id))
      : project.assets.map(asset => asset.asset_id).slice(0, 9)

  useEffect(() => {
    mounted.current = true
    const controller = new AbortController()
    void Promise.allSettled([
      reverseApi.getState(project.id, controller.signal),
      reverseApi.capabilities(controller.signal),
    ]).then(async ([stateResult, capsResult]) => {
      if (controller.signal.aborted) return
      if (stateResult.status === 'fulfilled') {
        setState(stateResult.value)
        setOptions(stateResult.value.options)
        setError(stateResult.value.last_error)
      } else setError(formatVideoStudioError(stateResult.reason))
      if (capsResult.status === 'fulfilled') setCapabilities(capsResult.value)
      if (stateResult.status === 'fulfilled' && stateResult.value.options.local_model !== 'base') {
        try {
          const caps = await reverseApi.capabilities(controller.signal, stateResult.value.options.local_model)
          if (!controller.signal.aborted) setCapabilities(caps)
        } catch (err) {
          if (!controller.signal.aborted) { setCapabilities(null); setError(formatVideoStudioError(err)) }
        }
      }
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => { mounted.current = false; controller.abort() }
  }, [project.id])

  async function run(action: () => Promise<void>) {
    if (inFlight.current) return
    inFlight.current = true
    setRunning(true)
    setError('')
    setNotice('')
    try { await action() }
    catch (err) {
      if (mounted.current) {
        setError(formatVideoStudioError(err))
        await reverseApi.getState(project.id).then(receive).catch(() => undefined)
      }
    } finally {
      inFlight.current = false
      if (mounted.current) setRunning(false)
    }
  }
  function receive(next: ReverseState) {
    if (mounted.current) setState(next)
  }
  async function saveOptions() {
    receive(await reverseApi.saveOptions(project.id, options))
    const caps = await reverseApi.capabilities(undefined, options.local_model)
    if (mounted.current) setCapabilities(caps)
  }
  async function analyze() {
    receive(await reverseApi.analyze(project.id, path.trim() || undefined, options))
  }
  async function transcribe() {
    await saveOptions()
    receive(await reverseApi.transcribe(project.id))
  }
  async function migrate() {
    receive(await reverseApi.migrate(project.id, {
      model: options.model, product_facts: facts, asset_ids: assetIds,
      repair_max_rounds: options.repair_max_rounds,
    }))
  }
  async function apply() {
    const updated = await reverseApi.apply(project.id, assetIds)
    if (mounted.current) {
      onProjectUpdated(updated)
      setNotice(t('videoReverse.applied', '已导入分镜草稿，请到脚本面板检查并确认'))
    }
  }
  const id = (name: string) => `${prefix}-${name}`

  return <section className="bg-white border border-gray-200 rounded-xl p-4 space-y-4" aria-labelledby={id('title')} aria-busy={running}>
    <div>
      <h3 id={id('title')} className="text-sm font-semibold text-gray-900">{t('videoReverse.title', '竞品视频拆解 → 迁移成自家商品')}</h3>
      <p className="text-xs text-gray-500 mt-1">{t('videoReverse.description', '提取四张原片表，再结合当前商品图片与资料生成中文淘宝口播双表。导入后可继续编辑分镜、配音与合成。')}</p>
    </div>
    {error ? <p role="alert" className="text-xs text-red-700 bg-red-50 rounded p-2">{error}</p> : null}
    {state?.last_issues?.length ? <ul className="text-xs text-red-700">{state.last_issues.map((issue, idx) => <li key={idx}>{issue.path}: {issue.message}</li>)}</ul> : null}
    {(running || notice) && <p role="status" className="text-xs text-indigo-700">{running ? t('videoReverse.working', '正在处理参考视频，请稍候…') : notice}</p>}
    <fieldset disabled={disabled} className="space-y-3">
      <legend className="text-xs font-medium mb-2">{t('videoReverse.reference', '1. 参考视频与音轨')}</legend>
      <div className="flex flex-wrap items-end gap-3">
        <label className="space-y-1 text-xs" htmlFor={id('upload')}>
          <span className="block">{t('videoReverse.upload', '上传参考视频（≤80MB）')}</span>
          <input id={id('upload')} type="file" accept=".mp4,.mov,.webm,.mkv" className="text-xs max-w-60" onChange={event => {
            const file = event.target.files?.[0]
            event.target.value = ''
            if (file) void run(async () => { receive(await reverseApi.upload(project.id, file)); setPath('') })
          }} />
        </label>
        <label className="flex-1 min-w-52 text-xs space-y-1" htmlFor={id('path')}>
          <span className="block">{t('videoReverse.path', '参考视频安全路径')}</span>
          <input id={id('path')} value={path} onChange={event => setPath(event.target.value)} className={`${inputClass} w-full`} placeholder={t('videoReverse.pathHint', '授权素材目录内的 MP4 / MOV / WebM / MKV')} />
        </label>
      </div>
      {state?.reference ? <p className="text-xs text-gray-600">{t('videoReverse.currentReference', '当前参考视频')}：{state.reference.filename}</p> : null}
      <div className="flex flex-wrap gap-3 items-end">
        <label htmlFor={id('mode')} className="text-xs space-y-1">
          <span className="block">{t('videoReverse.audioMode', '音频转写模式')}</span>
          <select id={id('mode')} className={inputClass} value={options.transcribe_mode} onChange={event => setOptions({ ...options, transcribe_mode: event.target.value as TranscribeMode })}>
            <option value="auto">{t('videoReverse.modeAuto', '智能自适应')}</option>
            <option value="model">{t('videoReverse.modeModel', '优先多模态')}</option>
            <option value="local" disabled={capabilities?.local.available === false}>{t('videoReverse.modeLocal', '强制本地 Whisper')}</option>
            <option value="cloud">{t('videoReverse.modeCloud', '强制云端 v1/audio')}</option>
          </select>
        </label>
        <label htmlFor={id('model')} className="text-xs space-y-1">
          <span className="block">{t('videoReverse.model', '拆解/迁移模型（留空跟随设置）')}</span>
          <input id={id('model')} className={inputClass} value={options.model ?? ''} onChange={event => setOptions({ ...options, model: event.target.value || null })} />
        </label>
        <button type="button" className={buttonClass} disabled={!state?.reference && !path.trim()} onClick={() => void run(analyze)}>{t('videoReverse.analyze', '拆解参考视频')}</button>
        <button type="button" className={buttonClass} disabled={!state?.reference} onClick={() => void run(transcribe)}>{t('videoReverse.transcribe', '仅转写音轨')}</button>
      </div>
      {capabilities ? <p className="text-xs text-gray-500">{capabilities.local.message}</p> : null}
      <details className="text-xs text-gray-600">
        <summary className="cursor-pointer">{t('videoReverse.advanced', '转写与批量选项')}</summary>
        <div className="flex flex-wrap items-end gap-3 mt-2">
          <label htmlFor={id('cloudModel')}>{t('videoReverse.cloudModel', '云端转写模型')}<input id={id('cloudModel')} className={`${inputClass} block`} value={options.cloud_model} onChange={event => setOptions({ ...options, cloud_model: event.target.value })} /></label>
          <label htmlFor={id('localModel')}>{t('videoReverse.localModel', '本地已缓存模型')}<input id={id('localModel')} className={`${inputClass} block`} value={options.local_model} onChange={event => setOptions({ ...options, local_model: event.target.value })} /></label>
          <label htmlFor={id('language')}>{t('videoReverse.language', '原音语言（留空自动识别）')}<input id={id('language')} className={`${inputClass} block w-32`} value={options.language ?? ''} onChange={event => setOptions({ ...options, language: event.target.value || null })} /></label>
          <label htmlFor={id('rounds')}>{t('videoReverse.rounds', '最多修复轮数')}<input id={id('rounds')} type="number" min={0} max={4} className={`${inputClass} block w-20`} value={options.repair_max_rounds} onChange={event => setOptions({ ...options, repair_max_rounds: Math.min(4, Math.max(0, Number(event.target.value))) })} /></label>
          <label className="inline-flex gap-2 items-center"><input type="checkbox" checked={options.batch_enabled} onChange={event => setOptions({ ...options, batch_enabled: event.target.checked })} />{t('videoReverse.batch', '本项目批量阶段1也执行四表拆解')}</label>
          <button type="button" className={buttonClass} onClick={() => void run(saveOptions)}>{t('videoReverse.saveOptions', '保存选项')}</button>
        </div>
      </details>
    </fieldset>
    {state?.transcription ? <TranscriptPreview result={state.transcription} /> : null}
    {state?.stage1 ? <ReverseTables result={state.stage1} /> : null}
    <fieldset disabled={disabled} className="border-t border-gray-100 pt-3 space-y-3">
      <legend className="text-xs font-medium">{t('videoReverse.product', '2. 用当前商品资料迁移')}</legend>
      <p className="text-xs">{project.product_name} · {project.selling_points.join(' / ')}</p>
      <p className="text-xs text-gray-500">{t('videoReverse.assetsHint', '复用商品素材面板的图片与已选资料，缺少用途、规格或优惠时请补充已确认事实。')}</p>
      <div className="flex flex-wrap gap-2">{project.assets.map(asset => <label key={asset.asset_id} className="flex gap-1 items-center text-xs border rounded p-1">
        <input type="checkbox" checked={assetIds.includes(asset.asset_id)} onChange={event => setChosenIds(event.target.checked ? [...assetIds, asset.asset_id] : assetIds.filter(value => value !== asset.asset_id))} />
        <img src={asset.preview_url} alt="" loading="lazy" className="w-10 h-10 object-contain" />{asset.source_name || asset.filename}
      </label>)}</div>
      <label htmlFor={id('facts')} className="block text-xs space-y-1"><span>{t('videoReverse.facts', '已确认的商品补充资料')}</span><textarea id={id('facts')} className={`${inputClass} w-full`} rows={3} maxLength={12000} value={facts} onChange={event => setFacts(event.target.value)} placeholder={t('videoReverse.factsHint', '产品类型、用途、使用动作、使用场景、规格、已确认优惠；未知项留空')} /></label>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={buttonClass} disabled={!state?.stage1 || assetIds.length === 0} onClick={() => void run(migrate)}>{t('videoReverse.migrate', '迁移成自家商品')}</button>
        <button type="button" className="bg-indigo-600 text-white rounded-lg px-3 py-1.5 text-xs disabled:opacity-50" disabled={!state?.stage2 || assetIds.length === 0} onClick={() => void run(apply)}>{t('videoReverse.apply', '导入分镜与口播草稿')}</button>
      </div>
    </fieldset>
    {state?.stage2 ? <ReverseTables result={state.stage2} /> : null}
  </section>
}
