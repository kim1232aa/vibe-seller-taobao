import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { buyerShowApi } from '../buyerShowApi'
import type {
  BuyerShowAiModels,
  BuyerShowColorLibrary,
  BuyerShowStatus,
  BuyerShowTask,
} from '../buyerShowTypes'
import { BuyerShowWorkbench } from '../views/BuyerShowWorkbench'

beforeEach(async () => { await i18n.changeLanguage('zh') })

function makeColorLib(overrides: Partial<BuyerShowColorLibrary> = {}): BuyerShowColorLibrary {
  return {
    draw_count_default: 1,
    fallback_strategy: 'random',
    queues: [
      {
        id: 'color_black',
        name: '黑色',
        folder: '',
        current_index: 0,
        count: 1,
        images: [
          {
            index: 0,
            name: 'black_1.png',
            url: '/api/buyershow/assets/color/color_black/0',
            exists: true,
          },
        ],
      },
    ],
    ...overrides,
  }
}

function makeStatus(overrides: Partial<BuyerShowStatus> = {}): BuyerShowStatus {
  return {
    ok: true,
    gateway: {
      vision_ready: true,
      generation_ready: true,
      vision_reason: '',
      generation_reason: '',
      same_conv_available: false,
      same_conv_reason: '本地 chatgpt_core 模块未就绪，同会话模式不可用',
    },
    product_profile: {
      enabled: false,
      category: '',
      name: '',
      usage: '',
      image_id: null,
      image_url: null,
    },
    color_library_error: null,
    task_count: 0,
    succeeded_count: 0,
    approved_count: 0,
    failed_count: 0,
    ...overrides,
  }
}

function makeAiModels(overrides: Partial<BuyerShowAiModels> = {}): BuyerShowAiModels {
  return {
    generation_models: ['gptfree-pool/gpt-image-2.6'],
    default_generation_model: 'gptfree-pool/gpt-image-2.6',
    review_models: ['auto/gemini-4-hydrogen'],
    default_review_model: 'auto/gemini-4-hydrogen',
    provider_names: { magpie: 'Magpie' },
    model_labels: {},
    gateway: {
      vision_ready: true,
      generation_ready: true,
      vision_reason: '',
      generation_reason: '',
      same_conv_available: false,
      same_conv_reason: '本地 chatgpt_core 模块未就绪，同会话模式不可用',
    },
    ...overrides,
  }
}

function makeTask(overrides: Partial<BuyerShowTask> = {}): BuyerShowTask {
  return {
    task_id: 'bs_1',
    title: 'buyer_01',
    source_image_id: 'src_1',
    source_filename: 'buyer_01.png',
    source_url: '/api/buyershow/assets/source/src_1',
    mode: 'triptych',
    engine_mode: 'gateway',
    aspect_ratio: '9:16',
    status: 'pending',
    error_code: null,
    error_message: null,
    reverse_info: null,
    conversation_id: '',
    message_id: '',
    detected_color: '',
    matched_color_id: '',
    matched_color_name: '',
    is_fallback_color: false,
    decision_reason: '',
    drawn_images: [],
    panorama_url: null,
    panorama_download_url: null,
    panorama_width: null,
    panorama_height: null,
    splits: [],
    generation_model: '',
    review_model: '',
    custom_prompt: '',
    draw_count: '1',
    product_profile: null,
    human_review: null,
    export_allowed: false,
    elapsed_s: null,
    created_at: '2026-12-03T00:00:00Z',
    updated_at: '2026-12-03T00:00:00Z',
    ...overrides,
  }
}

afterEach(() => vi.restoreAllMocks())

describe('BuyerShowWorkbench', () => {
  it('shows unconfigured gateway warning without faking ready state', async () => {
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(
      makeStatus({
        gateway: {
          vision_ready: false,
          generation_ready: false,
          vision_reason: '未配置 AI 视觉网关地址',
          generation_reason: '未配置生图网关凭据，请先在设置中配置网关',
          same_conv_available: false,
          same_conv_reason: '本地 chatgpt_core 模块未就绪，同会话模式不可用',
        },
      }),
    )
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
    vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([])
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(
      makeAiModels({
        gateway: {
          vision_ready: false,
          generation_ready: false,
          vision_reason: '未配置 AI 视觉网关地址',
          generation_reason: '未配置生图网关凭据，请先在设置中配置网关',
          same_conv_available: false,
          same_conv_reason: '本地 chatgpt_core 模块未就绪，同会话模式不可用',
        },
      }),
    )

    render(<BuyerShowWorkbench />)

    expect(await screen.findByText(/未配置生图网关凭据/)).toBeInTheDocument()
    expect(screen.getByText('暂无买家秀任务')).toBeInTheDocument()
  })

  it('previews local color matches and fallback images before any source or generation task exists', async () => {
    const colors = makeColorLib()
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
    const getColors = vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(colors)
    vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([])
    const requests: unknown[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) !== '/api/buyershow/colors/match-preview' || init?.method !== 'POST') {
        throw new Error(`Unexpected request ${String(input)}`)
      }
      const body = JSON.parse(String(init.body))
      requests.push(body)
      const fallback = body.detected_text === '未知'
      return Response.json({ ok: true, matched_color_id: 'color_black', matched_color_name: '黑色',
        is_fallback: fallback, decision_reason: fallback ? '使用首个可用色系' : '命中主色',
        preview_images: [{ name: 'black_1.png', url: '/api/buyershow/assets/color/color_black/0',
          color_id: 'color_black', color_name: '黑色' }],
      })
    })

    render(<BuyerShowWorkbench />)
    const library = within(screen.getByRole('region', { name: '多色系商品参考图库' }))
    const queue = await library.findByTestId('color-queue-color_black')
    expect(requests).toEqual([])
    fireEvent.click(library.getByText('匹配预览'))
    const field = library.getByRole('textbox', { name: '颜色描述' })
    fireEvent.change(field, { target: { value: '  黑色  ' } })
    fireEvent.click(library.getByRole('button', { name: '预览匹配' }))
    await library.findByText('命中色系 黑色')
    const outcome = library.getByRole('status')
    expect(outcome).toHaveTextContent('命中色系 黑色')
    expect(within(outcome).getByRole('img', { name: 'black_1.png' })).toHaveAttribute('src', colors.queues[0].images[0].url)

    fireEvent.change(field, { target: { value: '未知' } })
    fireEvent.click(library.getByRole('button', { name: '预览匹配' }))
    await waitFor(() => expect(library.getByRole('status')).toHaveTextContent('回退色系 黑色'))
    expect(requests).toEqual([{ detected_text: '黑色', count: 1 }, { detected_text: '未知', count: 1 }])
    expect(queue).toHaveTextContent('待用 1/1')
    expect(getColors).toHaveBeenCalledTimes(1)
  })

  it('supports color queue management, reverse inference, triptych generation, and human-review export gate', async () => {
    const initialColors = makeColorLib()
    const withPink = makeColorLib({
      queues: [
        ...initialColors.queues,
        { id: 'c_pink', name: '粉色', folder: '', current_index: 0, count: 0, images: [] },
      ],
    })

    const pendingTask = makeTask()
    const reversedTask = makeTask({
      detected_color: '黑色',
      matched_color_id: 'color_black',
      matched_color_name: '黑色',
      decision_reason: '精确优先命中主色 [黑色]',
      reverse_info: {
        raw_report: '- 主色调：黑色\n- 中文场景提示词：居家茶几实拍',
        fields: { 主色调: '黑色' },
        main_color: '黑色',
        scene_prompt_cn: '居家茶几随手实拍',
        scene_prompt_en: 'Candid desk shot',
        model_used: 'auto/gemini-4-hydrogen',
      },
    })
    const succeededTask = makeTask({
      ...reversedTask,
      status: 'succeeded',
      drawn_images: [
        {
          name: 'black_1.png',
          url: '/api/buyershow/assets/color/color_black/0',
          color_id: 'color_black',
          color_name: '黑色',
        },
      ],
      panorama_url: '/api/buyershow/assets/task/bs_1/pano.png',
      panorama_width: 1604,
      panorama_height: 944,
      splits: [
        {
          index: 1,
          label: '连拍镜头 1 (9:16)',
          filename: 'buyer_01_01_连拍.png',
          url: '/api/buyershow/assets/task/bs_1/buyer_01_01_%E8%BF%9E%E6%8B%8D.png',
          download_url: '/api/buyershow/assets/task/bs_1/buyer_01_01_%E8%BF%9E%E6%8B%8D.png?download=1',
          width: 530,
          height: 944,
        },
        {
          index: 2,
          label: '连拍镜头 2 (9:16)',
          filename: 'buyer_01_02_连拍.png',
          url: '/api/buyershow/assets/task/bs_1/buyer_01_02_%E8%BF%9E%E6%8B%8D.png',
          download_url: '/api/buyershow/assets/task/bs_1/buyer_01_02_%E8%BF%9E%E6%8B%8D.png?download=1',
          width: 530,
          height: 944,
        },
        {
          index: 3,
          label: '连拍镜头 3 (9:16)',
          filename: 'buyer_01_03_连拍.png',
          url: '/api/buyershow/assets/task/bs_1/buyer_01_03_%E8%BF%9E%E6%8B%8D.png',
          download_url: '/api/buyershow/assets/task/bs_1/buyer_01_03_%E8%BF%9E%E6%8B%8D.png?download=1',
          width: 530,
          height: 944,
        },
      ],
      export_allowed: false,
    })
    const approvedTask = makeTask({
      ...succeededTask,
      human_review: {
        decision: 'approve',
        note: '画质自然',
        reviewed_at: '2026-12-03T00:01:00Z',
      },
      export_allowed: true,
    })

    let currentTasks: BuyerShowTask[] = []
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(initialColors)
    vi.spyOn(buyerShowApi, 'listTasks').mockImplementation(async () => currentTasks)

    const addColorSpy = vi.spyOn(buyerShowApi, 'addColorQueue').mockResolvedValue(withPink)
    const uploadSpy = vi.spyOn(buyerShowApi, 'uploadTasks').mockImplementation(async () => {
      currentTasks = [pendingTask]
      return currentTasks
    })
    vi.spyOn(buyerShowApi, 'startTasks').mockResolvedValue({ ok: true, stop_epoch: 0 })
    const reverseSpy = vi.spyOn(buyerShowApi, 'reverseTask').mockImplementation(async () => {
      currentTasks = [reversedTask]
      return reversedTask
    })
    const genSpy = vi.spyOn(buyerShowApi, 'generateTask').mockImplementation(async () => {
      currentTasks = [succeededTask]
      return succeededTask
    })
    const reviewSpy = vi.spyOn(buyerShowApi, 'humanReview').mockImplementation(async () => {
      currentTasks = [approvedTask]
      return approvedTask
    })

    render(<BuyerShowWorkbench />)

    await screen.findByTestId('buyershow-workbench')

    // 1. Add a color queue
    fireEvent.click(screen.getByTestId('buyershow-add-color-btn'))
    fireEvent.change(screen.getByPlaceholderText(/输入色系名称/), {
      target: { value: '粉色' },
    })
    fireEvent.click(screen.getByRole('button', { name: '确定' }))
    await waitFor(() => expect(addColorSpy).toHaveBeenCalledWith({ name: '粉色' }))
    expect(await screen.findByTestId('color-queue-c_pink')).toBeInTheDocument()

    // 2. Upload source image to create task
    const uploadInput = screen.getByLabelText('上传买家秀参考图')
    const file = new File(['img'], 'buyer_01.png', { type: 'image/png' })
    fireEvent.change(uploadInput, { target: { files: [file] } })
    await waitFor(() => expect(uploadSpy).toHaveBeenCalled())
    const card = await screen.findByTestId('buyershow-task-bs_1')

    // 3. Visual reverse inference
    fireEvent.click(within(card).getByRole('button', { name: '视觉反推' }))
    await waitFor(() =>
      expect(reverseSpy).toHaveBeenCalledWith('bs_1', {
        engineMode: 'gateway',
        reviewModel: 'auto/gemini-4-hydrogen',
      }),
    )
    expect(await within(card).findByText('居家茶几随手实拍')).toBeInTheDocument()

    // 4. Generate 27:16 triptych & 3 x 9:16 splits
    fireEvent.click(within(card).getByRole('button', { name: '生成买家秀' }))
    await waitFor(() => expect(genSpy).toHaveBeenCalled())
    expect(await within(card).findByText('连拍镜头 1 (9:16)')).toBeInTheDocument()
    expect(within(card).getByText('连拍镜头 3 (9:16)')).toBeInTheDocument()

    // 5. Before human approval, export button is locked
    const lockedBtn = within(card).getByTestId('buyershow-export-locked-bs_1')
    expect(lockedBtn).toBeDisabled()
    expect(within(card).queryByTestId('buyershow-export-bs_1')).not.toBeInTheDocument()

    // 6. Human approval unlocks ZIP export
    fireEvent.change(within(card).getByPlaceholderText(/审核备注/), {
      target: { value: '画质自然' },
    })
    fireEvent.click(within(card).getByRole('button', { name: '确认通过' }))
    await waitFor(() =>
      expect(reviewSpy).toHaveBeenCalledWith('bs_1', {
        decision: 'approve',
        note: '画质自然',
      }),
    )
    const exportLink = await within(card).findByTestId('buyershow-export-bs_1')
    expect(exportLink).toHaveAttribute('href', '/api/buyershow/tasks/bs_1/export.zip')
  })

  it('clears a stop before standalone same-conversation reverse without generating images', async () => {
    const gateway = { ...makeAiModels().gateway, same_conv_available: true, same_conv_reason: '' }
    const task = makeTask({ engine_mode: 'chatgpt_same_conv' })
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus({ gateway }))
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels({ gateway }))
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
    vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([task])
    let stopped = false
    vi.spyOn(buyerShowApi, 'stopTasks').mockImplementation(async () => {
      stopped = true
      return { ok: true, stop_epoch: 1, msg: '任务已停止' }
    })
    vi.spyOn(buyerShowApi, 'startTasks').mockImplementation(async () => {
      stopped = false
      return { ok: true, stop_epoch: 1 }
    })
    const reverse = vi.spyOn(buyerShowApi, 'reverseTask').mockImplementation(async () => {
      if (stopped) throw new Error('任务已被用户手动停止')
      return { ...task, detected_color: '黑色', matched_color_name: '黑色' }
    })
    const generate = vi.spyOn(buyerShowApi, 'generateTask').mockResolvedValue(task)
    render(<BuyerShowWorkbench />)
    await screen.findByText(task.source_filename)
    fireEvent.change(screen.getByLabelText('生成通道'), { target: { value: 'chatgpt_same_conv' } })
    fireEvent.click(screen.getByRole('button', { name: '停止任务' }))
    expect(await screen.findByText('任务已停止')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '视觉反推' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/反推完成.*黑色/))
    expect(reverse).toHaveBeenCalledWith(task.task_id, { engineMode: 'chatgpt_same_conv', reviewModel: makeAiModels().default_review_model })
    expect(generate).not.toHaveBeenCalled()
  })

  it('validates the 27:16 mother image and saved task model before single/batch dispatch, and accepts a compatible single photo', async () => {
    const model = 'demo:qwen-image-2.0'
    const task = makeTask({ generation_model: model })
    vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([task])
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels({ generation_models: [model], default_generation_model: 'example/unknown' }))
    const start = vi.spyOn(buyerShowApi, 'startTasks').mockResolvedValue({ ok: true, stop_epoch: 0 })
    const generate = vi.spyOn(buyerShowApi, 'generateTask').mockResolvedValue(task)
    const batch = vi.spyOn(buyerShowApi, 'batchGenerate').mockRejectedValue(new Error('unexpected batch'))
    render(<BuyerShowWorkbench />)
    const card = within(await screen.findByTestId(`buyershow-task-${task.task_id}`))
    fireEvent.click(card.getByRole('button', { name: '生成买家秀' }))
    expect(await screen.findByText(/27:16.*更换生图模型/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))
    expect(start).not.toHaveBeenCalled()
    expect(batch).not.toHaveBeenCalled()
    expect(generate).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('生图模型'), { target: { value: model } })
    fireEvent.change(screen.getByLabelText('生成模式'), { target: { value: 'single' } })
    expect(await screen.findByText(/1536×2688/)).toBeInTheDocument()
    fireEvent.click(card.getByRole('button', { name: '生成买家秀' }))
    await waitFor(() => expect(generate).toHaveBeenCalledWith(task.task_id, expect.objectContaining({ mode: 'single', aspect_ratio: '9:16', ai_model: model })))
  })

  it('displays explicit failure reason when generation fails without faking splits', async () => {
    const failedTask = makeTask({
      status: 'failed',
      error_code: 'gateway_not_configured',
      error_message: '未配置生图网关凭据',
      splits: [],
      export_allowed: false,
    })

    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
    vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([failedTask])

    render(<BuyerShowWorkbench />)

    const card = await screen.findByTestId('buyershow-task-bs_1')
    expect(within(card).getByText('生成失败')).toBeInTheDocument()
    expect(within(card).getByText(/未配置生图网关凭据/)).toBeInTheDocument()
    expect(within(card).getByTestId('buyershow-export-locked-bs_1')).toBeDisabled()
  })

  it('flags chatgpt_same_conv unavailability, corrupted color config, and offline images honestly', async () => {
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(
      makeStatus({
        color_library_error: '颜色图库配置已损坏，未覆盖原文件',
      }),
    )
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(
      makeColorLib({
        queues: [
          {
            id: 'color_black',
            name: '黑色',
            folder: '',
            current_index: 0,
            count: 0,
            images: [{ index: 0, name: 'nas_offline.png', url: '/x', exists: false }],
          },
        ],
      }),
    )
    vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([])
    const stopSpy = vi.spyOn(buyerShowApi, 'stopTasks').mockResolvedValue({
      ok: true,
      stop_epoch: 1,
      msg: '已发送停止信号并回收活跃会话',
    })

    const { unmount } = render(<BuyerShowWorkbench />)

    expect(await screen.findByText(/颜色图库配置保护提示/)).toBeInTheDocument()

    // Switch channel to chatgpt_same_conv and confirm explicit unavailable badge
    fireEvent.change(screen.getByLabelText('生成通道'), {
      target: { value: 'chatgpt_same_conv' },
    })
    expect(screen.getByTestId('buyershow-gateway-status')).toHaveTextContent(/同会话模式不可用/)

    // Trigger stop button
    fireEvent.click(screen.getByRole('button', { name: '停止任务' }))
    await waitFor(() => expect(stopSpy).toHaveBeenCalled())
    unmount()

    // When config is valid and contains an offline NAS path, ColorLibraryPanel shows 离线
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
    render(<BuyerShowWorkbench />)
    expect(await screen.findByText('离线')).toBeInTheDocument()
    expect(screen.getByText('nas_offline.png')).toBeInTheDocument()
  })

  it('passes concurrency, batch limit, and circuit breaker threshold and slices target tasks', async () => {
    const tasks = [
      makeTask({ task_id: 'bs_1', source_filename: 'a.png' }),
      makeTask({ task_id: 'bs_2', source_filename: 'b.png' }),
      makeTask({ task_id: 'bs_3', source_filename: 'c.png' }),
      makeTask({ task_id: 'bs_4', source_filename: 'd.png' }),
    ]
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
    vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue(tasks)
    vi.spyOn(buyerShowApi, 'startTasks').mockResolvedValue({ ok: true, stop_epoch: 0 })
    const batchSpy = vi.spyOn(buyerShowApi, 'batchGenerate').mockResolvedValue({
      ok: true,
      total: 3,
      succeeded_count: 3,
      failed_count: 0,
      tasks: tasks.slice(0, 3).map(t => ({ ...t, status: 'succeeded' })),
    })

    render(<BuyerShowWorkbench />)
    await screen.findByTestId('buyershow-batch-controls')

    const concurrencySel = screen.getByLabelText('并发数') as HTMLSelectElement
    const limitSel = screen.getByLabelText('批量上限') as HTMLSelectElement
    const thresholdInput = screen.getByLabelText('熔断阈值') as HTMLInputElement

    expect(concurrencySel.value).toBe('1')
    expect(Array.from(concurrencySel.options).map(o => o.value)).toEqual(['1', '2', '3', '5', '8'])
    expect(Array.from(limitSel.options).map(o => o.value)).toEqual(['0', '1', '3', '5', '10', '20', '50', '-1'])
    expect(thresholdInput.value).toBe('5')

    fireEvent.change(concurrencySel, { target: { value: '3' } })
    fireEvent.change(limitSel, { target: { value: '3' } })
    fireEvent.change(thresholdInput, { target: { value: '4' } })

    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))
    await waitFor(() => expect(batchSpy).toHaveBeenCalledTimes(1))
    expect(batchSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        task_ids: ['bs_1', 'bs_2', 'bs_3'],
        concurrency: 3,
        batch_limit: 3,
        circuit_breaker_threshold: 4,
      }),
    )
  })

  it('distinguishes failed vs circuit-broken tasks and allows stopping while batch is running', async () => {
    const initial = [
      makeTask({ task_id: 'bs_1', source_filename: 'fail_1.png' }),
      makeTask({ task_id: 'bs_2', source_filename: 'skip_2.png' }),
    ]
    const afterCircuit = [
      makeTask({
        task_id: 'bs_1',
        source_filename: 'fail_1.png',
        status: 'failed',
        error_code: 'generation_failed',
        error_message: '网关 502',
      }),
      makeTask({
        task_id: 'bs_2',
        source_filename: 'skip_2.png',
        status: 'skipped' as BuyerShowTask['status'],
        error_code: 'circuit_breaker',
        error_message: '连续失败达到 1 次触发自动熔断，本任务未执行',
      }),
    ]

    let current = initial
    vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
    vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
    vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
    vi.spyOn(buyerShowApi, 'listTasks').mockImplementation(async () => current)
    vi.spyOn(buyerShowApi, 'startTasks').mockResolvedValue({ ok: true, stop_epoch: 0 })

    let resolveBatch!: (val: unknown) => void
    const batchPromise = new Promise(resolve => {
      resolveBatch = resolve
    })
    vi.spyOn(buyerShowApi, 'batchGenerate').mockImplementation(
      () => batchPromise as ReturnType<typeof buyerShowApi.batchGenerate>,
    )
    const stopSpy = vi.spyOn(buyerShowApi, 'stopTasks').mockResolvedValue({
      ok: true,
      stop_epoch: 1,
      msg: '已发送停止信号并回收活跃会话',
    })

    render(<BuyerShowWorkbench />)
    await screen.findByTestId('buyershow-task-bs_1')

    // Start batch and verify stop button remains enabled while busy
    fireEvent.click(screen.getByRole('button', { name: '批量生成' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '批量生成' })).toBeDisabled())
    const stopBtn = screen.getByRole('button', { name: '停止任务' })
    expect(stopBtn).not.toBeDisabled()
    fireEvent.click(stopBtn)
    await waitFor(() => expect(stopSpy).toHaveBeenCalledTimes(1))

    // Resolve batch with circuit breaker triggered
    current = afterCircuit
    resolveBatch({
      ok: false,
      total: 2,
      succeeded_count: 0,
      failed_count: 1,
      skipped_count: 1,
      circuit_broken: true,
      circuit_breaker_threshold: 1,
      consecutive_failures: 1,
      tasks: afterCircuit,
    })

    expect(await screen.findByTestId('buyershow-circuit-banner')).toBeInTheDocument()
    expect(screen.getByTestId('buyershow-skipped-pill')).toHaveTextContent('熔断未执行 1')

    const failedCard = screen.getByTestId('buyershow-task-bs_1')
    const skippedCard = screen.getByTestId('buyershow-task-bs_2')
    expect(within(failedCard).getByText('生成失败')).toBeInTheDocument()
    expect(within(skippedCard).getByText('因熔断未执行')).toBeInTheDocument()
    expect(within(skippedCard).getByText(/触发自动熔断/)).toBeInTheDocument()
  })
})


it('only submits the five-image burst after confirming its call count', async () => {
  const task = makeTask()
  vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
  vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
  vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
  vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([task])
  vi.spyOn(buyerShowApi, 'startTasks').mockResolvedValue({ ok: true, stop_epoch: 1 })
  const generate = vi.spyOn(buyerShowApi, 'generateTask').mockResolvedValue(task)
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  render(<BuyerShowWorkbench />)
  const action = await screen.findByRole('button', { name: '生成买家秀' })
  fireEvent.change(screen.getByRole('combobox', { name: '生成模式' }), { target: { value: 'single' } })
  fireEvent.click(screen.getByTestId('buyershow-burst'))
  fireEvent.click(action)
  expect(confirm.mock.calls[0][0]).toMatch(/5/)
  expect(generate).not.toHaveBeenCalled()
  fireEvent.click(action)
  await waitFor(() => expect(generate).toHaveBeenCalledWith(task.task_id, expect.objectContaining({ enable_fission: true })))
})


it('uses imported paths for an approved local folder export', async () => {
  const task = makeTask({ status: 'succeeded', export_allowed: true })
  vi.spyOn(buyerShowApi, 'getAiModels').mockResolvedValue(makeAiModels())
  vi.spyOn(buyerShowApi, 'getStatus').mockResolvedValue(makeStatus())
  vi.spyOn(buyerShowApi, 'getColors').mockResolvedValue(makeColorLib())
  vi.spyOn(buyerShowApi, 'listTasks').mockResolvedValue([task])
  const file = new File(['fixture'], 'widget.png', { type: 'image/png' })
  Object.defineProperty(file, 'webkitRelativePath', { value: 'example/blue/widget.png' })
  const imported = vi.spyOn(buyerShowApi, 'importFolder').mockResolvedValue([
    { task, relative_path: file.webkitRelativePath, reused: true },
  ])
  const archive = new Blob(['fixture zip'])
  const exported = vi.spyOn(buyerShowApi, 'exportFolder').mockResolvedValue(archive)
  const write = vi.fn().mockResolvedValue(undefined)
  const close = vi.fn().mockResolvedValue(undefined)
  const save = vi.fn().mockResolvedValue({ createWritable: async () => ({ write, close }) })
  vi.stubGlobal('showSaveFilePicker', save)
  try {
    render(<BuyerShowWorkbench />)
    fireEvent.change(screen.getByLabelText('选择本地文件夹'), { target: { files: [file] } })
    await screen.findByText(/新建 0，复用 1/)
    expect(imported).toHaveBeenCalledWith([file], expect.any(Object))
    fireEvent.change(screen.getByLabelText('ZIP 内的输出目录'), { target: { value: '场景' } })
    fireEvent.click(screen.getByRole('button', { name: '下载已确认的目录素材 ZIP' }))
    await waitFor(() => expect(close).toHaveBeenCalled())
    expect(save).toHaveBeenCalledWith({ suggestedName: 'merchant-scenes.zip' })
    expect(exported).toHaveBeenCalledWith({ directory: '场景', keep_structure: true, entries: [{ task_id: task.task_id, relative_path: file.webkitRelativePath }] })
    expect(write).toHaveBeenCalledWith(archive)
  } finally {
    vi.unstubAllGlobals()
  }
})
