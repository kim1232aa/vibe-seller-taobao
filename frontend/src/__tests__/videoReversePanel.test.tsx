import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createInstance } from 'i18next'
import { initReactI18next } from 'react-i18next'
import { ReverseMigratePanel } from '../components/videoStudio/ReverseMigratePanel'
import { reverseApi, type ReverseState } from '../components/videoStudio/reverseApi'
import { makeProject } from './videoStudioFixtures'

await createInstance().use(initReactI18next).init({ lng: 'zh', resources: {} })

const emptyState: ReverseState = {
  options: { batch_enabled: false, transcribe_mode: 'auto', cloud_model: 'whisper-1', local_model: 'base', repair_max_rounds: 2 },
  reference: null, stage1: null, stage2: null, transcription: null, last_error: '', updated_at: '',
}
const stage1 = {
  ...emptyState,
  reference: { filename: 'reference.mp4', rel_path: 'reverse/source.mp4', sha256: 'abc' },
  stage1: {
    tables: { 基础设定: [{ 分类: '基础信息', 字段: '主要语言', 内容: 'Spanish' }], 逐句脚本: [], 真实镜头: [], 镜头整理: [] },
    markdown: '', frames: [], asset_ids: [], model_used: 'acme/vision', repair_rounds_used: 0, attempts: [],
  },
} satisfies ReverseState
const migrated = {
  ...stage1,
  stage2: {
    tables: { 迁移策略: '保留发现结构', 视轨: [{ 镜头编号: '镜头1', 改写后动作: '拿起收纳盒' }], 听轨: [{ 镜头编号: '镜头1', 改写后英文口播: '[旁白]: 看看这个。' }] },
    markdown: '', frames: [], asset_ids: ['asset_acme'], model_used: 'acme/vision', repair_rounds_used: 0, attempts: [],
  },
} satisfies ReverseState

function setup() {
  vi.spyOn(reverseApi, 'getState').mockResolvedValue(emptyState)
  vi.spyOn(reverseApi, 'capabilities').mockResolvedValue({ local: { available: false, message: '未安装本地 Whisper，此功能不可用' } })
  vi.spyOn(reverseApi, 'saveOptions').mockImplementation(async (_id, options) => ({ ...emptyState, options }))
  const project = makeProject({
    product_name: 'acme 收纳盒',
    assets: [{ asset_id: 'asset_acme', filename: 'widget-006.png', rel_path: 'assets/widget-006.png', preview_url: '/image.png', source_type: 'upload', source_name: 'widget-006.png', width: 20, height: 20, format: 'png', size_bytes: 10, sha256: 'image', created_at: '' }],
  })
  return project
}

afterEach(() => vi.restoreAllMocks())

describe('reference reverse and migration panel', () => {
  it('shows four audio modes and explains unavailable Whisper', async () => {
    const project = setup()
    render(<ReverseMigratePanel project={project} busy={false} onProjectUpdated={vi.fn()} />)
    const selector = await screen.findByLabelText('音频转写模式')
    await waitFor(() => expect(selector).not.toBeDisabled())
    expect(within(selector).getAllByRole('option')).toHaveLength(4)
    expect(await screen.findByText('未安装本地 Whisper，此功能不可用')).toBeInTheDocument()
    expect(within(selector).getByRole('option', { name: '强制本地 Whisper' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '迁移成自家商品' })).toBeDisabled()
  })

  it('drives analysis, product migration and explicit native-script import', async () => {
    const project = setup()
    vi.spyOn(reverseApi, 'analyze').mockResolvedValue(stage1)
    vi.spyOn(reverseApi, 'migrate').mockResolvedValue(migrated)
    const updated = makeProject({ ...project, status: 'script_ready', script: { ...project.script, summary: '已导入迁移双表' } })
    vi.spyOn(reverseApi, 'apply').mockResolvedValue(updated)
    const onUpdated = vi.fn()
    render(<ReverseMigratePanel project={project} busy={false} onProjectUpdated={onUpdated} />)
    const path = await screen.findByLabelText('参考视频安全路径')
    await waitFor(() => expect(path).not.toBeDisabled())
    fireEvent.change(path, { target: { value: 'reference.mp4' } })
    fireEvent.click(screen.getByRole('button', { name: '拆解参考视频' }))
    expect(await screen.findByRole('table', { name: '全片基础设定' })).toHaveTextContent('Spanish')
    fireEvent.change(screen.getByLabelText('已确认的商品补充资料'), { target: { value: '用途：桌面收纳' } })
    fireEvent.click(screen.getByRole('button', { name: '迁移成自家商品' }))
    expect(await screen.findByRole('table', { name: '迁移后听轨' })).toHaveTextContent('[旁白]: 看看这个。')
    fireEvent.click(screen.getByRole('button', { name: '导入分镜与口播草稿' }))
    await waitFor(() => expect(onUpdated).toHaveBeenCalledWith(updated))
    expect(await screen.findByRole('status')).toHaveTextContent('已导入分镜草稿，请到脚本面板检查并确认')
  })

  it('displays gateway errors and transcription failures without claiming success', async () => {
    const project = setup()
    vi.spyOn(reverseApi, 'getState').mockResolvedValue(stage1)
    vi.spyOn(reverseApi, 'transcribe').mockResolvedValue({ ...stage1, transcription: { status: 'failed', method: 'cloud', text: '', message: '/v1/audio/transcriptions HTTP 404', segments: [], attempts: [] } })
    vi.spyOn(reverseApi, 'analyze').mockRejectedValue(Object.assign(new Error('failed'), { detail: { code: 'INVALID_MODEL_OUTPUT', message: '参考帧越界' } }))
    render(<ReverseMigratePanel project={project} busy={false} onProjectUpdated={vi.fn()} />)
    const transcribe = await screen.findByRole('button', { name: '仅转写音轨' })
    await waitFor(() => expect(transcribe).not.toBeDisabled())
    fireEvent.click(transcribe)
    expect(await screen.findByText('/v1/audio/transcriptions HTTP 404')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '拆解参考视频' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('参考帧越界')
  })

  it('does not reuse tables when changing projects', async () => {
    const project = setup()
    vi.spyOn(reverseApi, 'getState').mockImplementation(async id => id === project.id ? migrated : emptyState)
    const onUpdated = vi.fn()
    const view = render(<ReverseMigratePanel project={project} busy={false} onProjectUpdated={onUpdated} />)
    expect(await screen.findByRole('table', { name: '迁移后听轨' })).toBeInTheDocument()
    view.rerender(<ReverseMigratePanel project={makeProject({ id: 'vs_other123456' })} busy={false} onProjectUpdated={onUpdated} />)
    await waitFor(() => expect(screen.queryByRole('table', { name: '迁移后听轨' })).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: '导入分镜与口播草稿' })).toBeDisabled()
  })
})

it('keeps an explicitly empty product selection empty', async () => {
  const project = setup()
  vi.spyOn(reverseApi, 'getState').mockResolvedValue(stage1)
  render(<ReverseMigratePanel project={project} busy={false} onProjectUpdated={vi.fn()} />)
  const migrate = await screen.findByRole('button', { name: '迁移成自家商品' })
  await waitFor(() => expect(migrate).not.toBeDisabled())
  fireEvent.click(screen.getByRole('checkbox', { name: 'widget-006.png' }))
  expect(migrate).toBeDisabled()
})

it('rechecks availability for a saved non-default local model', async () => {
  const project = setup()
  vi.spyOn(reverseApi, 'getState').mockResolvedValue({ ...emptyState, options: { ...emptyState.options, local_model: 'tiny' } })
  vi.spyOn(reverseApi, 'capabilities').mockImplementation(async (_signal, model) => ({ local: { available: model === 'tiny', message: model === 'tiny' ? 'tiny 权重已就绪' : '缺少 base 权重' } }))
  render(<ReverseMigratePanel project={project} busy={false} onProjectUpdated={vi.fn()} />)
  expect(await screen.findByText('tiny 权重已就绪')).toBeInTheDocument()
  expect(screen.getByRole('option', { name: '强制本地 Whisper' })).not.toBeDisabled()
})
