import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { bootApp } from '../test/appHarness'
import { makeStore, makeTask } from '../test/factories'

const profiles = [
  { id: 'default', name: 'Default', env: {} },
  {
    id: 'example-direct', name: 'Example Direct', backend: 'direct',
    api_format: 'openai', env: { OPENAI_BASE_URL: 'https://example.com/v1', OPENAI_MODEL: 'example/default' },
  },
  {
    id: 'example-kimi', name: 'Example Kimi', backend: 'kimi',
    env: { ANTHROPIC_BASE_URL: 'https://example.com/kimi', KIMI_MODEL: 'example-kimi-default' },
  },
]

const presets = {
  example_kimi: {
    name: 'Example Kimi',
    env: { ANTHROPIC_BASE_URL: 'https://example.com/kimi' },
    models: [
      { id: 'example-kimi-pro', label: 'Example Kimi Pro' },
      { id: 'example-kimi-fast', label: 'Example Kimi Fast' },
    ],
  },
}

beforeEach(async () => {
  if (i18n.language !== 'en') await i18n.changeLanguage('en')
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('sends a task-local model, clears it on provider changes, and isolates task drafts', async () => {
  window.history.replaceState(null, '', '/tasks/task-1')
  const second = makeTask({ id: 'task-2', title: 'Other task', status: 'completed' })
  const sent: unknown[] = []
  const { router } = await bootApp({
    guideSeen: true,
    task: { ai_profile_id: 'example-direct', ai_model: 'example/saved' },
    route: (url, init) => {
      if (url === '/api/profiles') return { profiles }
      if (url === '/api/tasks/task-2') return second
      if (/\/api\/tasks\/task-[12]\/messages$/.test(url) && init?.method === 'POST') {
        const payload = JSON.parse(String(init.body))
        sent.push(payload)
        return { ok: true, content: payload.content, profile_id: payload.profile_id,
          model: payload.model ?? null, profile_switched: true }
      }
    },
  })
  const provider = () => screen.getByRole('combobox', { name: i18n.t('chat.taskProvider') })
  const model = () => screen.getByRole('combobox', { name: i18n.t('chat.taskModel') })
  const send = (content: string) => {
    fireEvent.change(screen.getByRole('textbox'), { target: { value: content } })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('tasks.send') }))
  }
  await waitFor(() => expect(provider()).toHaveValue('example-direct'))
  expect(model()).toHaveValue('example/saved')
  fireEvent.change(model(), { target: { value: 'example/new' } })
  send('First follow-up')
  await waitFor(() => expect(sent[0]).toMatchObject({
    content: 'First follow-up', profile_id: 'example-direct', model: 'example/new',
  }))

  await act(async () => { await router.navigate({ href: '/tasks/task-2' }) })
  await waitFor(() => expect(provider()).toHaveValue('default'))
  expect(model()).toHaveValue('')
  fireEvent.change(provider(), { target: { value: 'example-direct' } })
  fireEvent.change(model(), { target: { value: 'example/draft' } })
  fireEvent.change(provider(), { target: { value: 'default' } })
  expect(model()).toHaveValue('')
  send('Second follow-up')
  await waitFor(() => expect(sent[1]).toMatchObject({
    content: 'Second follow-up', profile_id: 'default',
  }))
  expect(sent[1]).not.toHaveProperty('model')
})

it('opens the create modal from TasksView and sends the chosen provider/model', async () => {
  window.history.replaceState(null, '', '/stores/store-tb/tools/skills')
  const tbStore = makeStore({ id: 'store-tb', name: 'TB Store', platforms: ['taobao'], platform_countries: { taobao: ['CN'] } })
  const created: unknown[] = []
  await bootApp({
    guideSeen: true,
    route: (url, init) => {
      if (url === '/api/stores') return [tbStore]
      if (url === '/api/profiles') return { profiles }
      if (url === '/api/profiles/readiness') return { ready: true }
      if (url === '/api/tasks' && init?.method === 'POST') {
        created.push(JSON.parse(String(init.body)))
        return makeTask({ id: 'task-new', title: 'Example prompt' })
      }
    },
  })
  fireEvent.click(await screen.findByRole('button', { name: /新建自定义 AI 任务/ }))
  fireEvent.change(await screen.findByLabelText(i18n.t('tasks.promptLabel')), {
    target: { value: 'Example prompt' },
  })
  const provider = screen.getAllByRole('combobox', { name: i18n.t('chat.taskProvider') }).at(-1)!
  const model = screen.getAllByRole('combobox', { name: i18n.t('chat.taskModel') }).at(-1)!
  fireEvent.change(provider, { target: { value: 'example-direct' } })
  fireEvent.change(model, { target: { value: 'example/new' } })
  fireEvent.keyDown(screen.getByLabelText(i18n.t('tasks.promptLabel')), { key: 'Enter', ctrlKey: true })
  await waitFor(() => expect(created[0]).toMatchObject({
    description: 'Example prompt', profile_id: 'example-direct', model: 'example/new',
  }))
})

it('shows preset model suggestions and profile default placeholder, and forwards overrides on Continue and Re-run', async () => {
  window.history.replaceState(null, '', '/tasks/task-1')
  const calls: { url: string; body: Record<string, unknown> }[] = []
  await bootApp({
    guideSeen: true,
    task: { status: 'failed', error: 'boom', ai_profile_id: 'example-kimi', ai_model: null },
    route: (url, init) => {
      if (url === '/api/profiles') return { profiles }
      if (url === '/api/profiles/presets') return { presets }
      if (/\/api\/tasks\/task-1\/(messages|retry)$/.test(url) && init?.method === 'POST') {
        const body = JSON.parse(String(init.body))
        calls.push({ url, body })
        return { ok: true, content: body.content, profile_id: body.profile_id, model: body.model ?? null }
      }
    },
  })

  const provider = () => screen.getByRole('combobox', { name: i18n.t('chat.taskProvider') })
  const model = () => screen.getByRole('combobox', { name: i18n.t('chat.taskModel') }) as HTMLInputElement
  await waitFor(() => expect(provider()).toHaveValue('example-kimi'))
  expect(model().placeholder).toBe('example-kimi-default')
  await waitFor(() => {
    const listId = model().getAttribute('list')
    const options = Array.from(document.querySelectorAll(`#${CSS.escape(listId!)} option`))
      .map(o => o.getAttribute('value'))
    expect(options).toEqual(['example-kimi-pro', 'example-kimi-fast', 'example-kimi-default'])
  })

  fireEvent.change(model(), { target: { value: 'example-kimi-pro' } })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('tasks.continue') }))
  await waitFor(() => expect(calls[0]).toEqual({
    url: '/api/tasks/task-1/messages',
    body: { content: i18n.t('tasks.continueMessage'), profile_id: 'example-kimi', model: 'example-kimi-pro' },
  }))

  vi.spyOn(window, 'confirm').mockReturnValue(true)
  fireEvent.change(provider(), { target: { value: 'example-direct' } })
  fireEvent.change(model(), { target: { value: 'example/retry-model' } })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('tasks.retry') }))
  await waitFor(() => expect(calls[1]).toEqual({
    url: '/api/tasks/task-1/retry',
    body: { profile_id: 'example-direct', model: 'example/retry-model' },
  }))
})

it('preserves selection draft on send failure and keeps CreateTaskModal open on error', async () => {
  window.history.replaceState(null, '', '/tasks/task-1')
  const tbStore = makeStore({ id: 'store-tb', name: 'TB Store', platforms: ['taobao'], platform_countries: { taobao: ['CN'] } })
  const { router } = await bootApp({
    guideSeen: true,
    task: { status: 'completed', ai_profile_id: 'example-direct', ai_model: 'example/saved' },
    route: (url, init) => {
      if (url === '/api/stores') return [tbStore]
      if (url === '/api/profiles') return { profiles }
      if (url === '/api/profiles/readiness') return { ready: true }
      if (url === '/api/tasks/task-1/messages' && init?.method === 'POST') {
        return Promise.resolve(new Response(JSON.stringify({ detail: 'Invalid AI provider or model ID.' }), {
          status: 422, headers: { 'Content-Type': 'application/json' },
        }))
      }
      if (url === '/api/tasks' && init?.method === 'POST') {
        return Promise.resolve(new Response(JSON.stringify({ detail: 'Invalid AI provider or model ID.' }), {
          status: 422, headers: { 'Content-Type': 'application/json' },
        }))
      }
    },
  })

  const model = screen.getByRole('combobox', { name: i18n.t('chat.taskModel') })
  fireEvent.change(model, { target: { value: 'bad model!' } })
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Check error preservation' } })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('tasks.send') }))
  await screen.findByTestId('chat-send-error')
  expect(model).toHaveValue('bad model!')

  // The create modal is the seller-tools new-task entry now.
  await act(async () => { await router.navigate({ href: '/stores/store-tb/tools/skills' }) })
  fireEvent.click(await screen.findByRole('button', { name: /新建自定义 AI 任务/ }))
  const prompt = await screen.findByLabelText(i18n.t('tasks.promptLabel'))
  const modalModel = screen.getAllByRole('combobox', { name: i18n.t('chat.taskModel') }).at(-1)!
  fireEvent.change(prompt, { target: { value: 'Keep my draft' } })
  fireEvent.change(modalModel, { target: { value: 'bad model!' } })
  fireEvent.keyDown(prompt, { key: 'Enter', ctrlKey: true })
  await screen.findByText(/Invalid AI provider or model ID\./)
  expect(prompt).toHaveValue('Keep my draft')
  expect(modalModel).toHaveValue('bad model!')
})

it('lists profile configured models for non-preset URLs (e.g. Magpie) and matches normalized preset URLs', async () => {
  const customProfiles = [
    {
      id: 'magpie-custom',
      name: 'Magpie Gateway',
      env: {
        ANTHROPIC_BASE_URL: 'https://gateway.example.com/v1',
        ANTHROPIC_MODEL: 'auto/gemini-4-hydrogen',
        ANTHROPIC_DEFAULT_OPUS_MODEL: 'auto/claude-opus-4',
        ANTHROPIC_DEFAULT_HAIKU_MODEL: 'auto/gemini-4-flash',
      },
    },
    {
      id: 'kimi-norm',
      name: 'Kimi Normalized',
      backend: 'kimi' as const,
      env: {
        ANTHROPIC_BASE_URL: 'http://example.com/kimi/',
        KIMI_MODEL: 'example-kimi-default',
      },
    },
  ]

  window.history.replaceState(null, '', '/tasks/task-1')
  await bootApp({
    guideSeen: true,
    task: { ai_profile_id: 'magpie-custom', ai_model: null },
    route: (url) => {
      if (url === '/api/profiles') return { profiles: customProfiles }
      if (url === '/api/profiles/presets') return { presets }
    },
  })

  const provider = () => screen.getByRole('combobox', { name: i18n.t('chat.taskProvider') })
  const model = () => screen.getByRole('combobox', { name: i18n.t('chat.taskModel') }) as HTMLInputElement
  await waitFor(() => expect(provider()).toHaveValue('magpie-custom'))
  const magpieOptions = () => {
    const listId = model().getAttribute('list')
    return Array.from(document.querySelectorAll(`#${CSS.escape(listId!)} option`))
      .map(o => o.getAttribute('value'))
  }
  await waitFor(() => {
    expect(magpieOptions()).toEqual([
      'auto/gemini-4-hydrogen',
      'auto/claude-opus-4',
      'auto/gemini-4-flash',
    ])
  })

  fireEvent.change(model(), { target: { value: 'custom/free-text-model' } })
  expect(model()).toHaveValue('custom/free-text-model')

  fireEvent.change(provider(), { target: { value: 'kimi-norm' } })
  await waitFor(() => {
    expect(magpieOptions()).toEqual([
      'example-kimi-pro',
      'example-kimi-fast',
      'example-kimi-default',
    ])
  })
})

it('loads the live model list when the model field is focused', async () => {
  window.history.replaceState(null, '', '/tasks/task-1')
  await bootApp({
    guideSeen: true,
    task: { ai_profile_id: 'example-direct', ai_model: null },
    route: (url) => {
      if (url === '/api/profiles') return { profiles }
      if (url === '/api/profiles/example-direct/models') {
        return {
          models: [
            { id: 'auto/kimi-k3.1-pro', label: 'Kimi K3.1 Pro' },
            { id: 'auto/glm-5.3', label: 'GLM 5.3' },
          ],
          error: null,
        }
      }
    },
  })

  const model = () => screen.getByRole('combobox', { name: i18n.t('chat.taskModel') }) as HTMLInputElement
  await waitFor(() => expect(model()).toHaveValue(''))
  fireEvent.focus(model())
  await waitFor(() => {
    const listId = model().getAttribute('list')
    const values = Array.from(
      document.querySelectorAll(`#${CSS.escape(listId!)} option`),
    ).map(option => option.getAttribute('value'))
    expect(values).toEqual([
      'auto/kimi-k3.1-pro',
      'auto/glm-5.3',
      'example/default',
    ])
  })
  expect(screen.getByRole('button', { name: i18n.t('chat.refreshModels') })).toBeTruthy()
})

it('preloads remote models for endpoint profiles without focus and clears pinned model', async () => {
  window.history.replaceState(null, '', '/tasks/task-1')
  await bootApp({
    guideSeen: true,
    task: { ai_profile_id: 'example-direct', ai_model: 'auto/kimi-k3.1-pro' },
    route: (url) => {
      if (url === '/api/profiles') return { profiles }
      if (url === '/api/profiles/example-direct/models') {
        return {
          models: [
            { id: 'auto/kimi-k3.1-pro', label: 'Kimi K3.1 Pro' },
            { id: 'auto/glm-5.3', label: 'GLM 5.3' },
          ],
          error: null,
        }
      }
    },
  })

  const model = () => screen.getByRole('combobox', { name: i18n.t('chat.taskModel') }) as HTMLInputElement
  await waitFor(() => {
    const listId = model().getAttribute('list')
    const values = Array.from(
      document.querySelectorAll(`#${CSS.escape(listId!)} option`),
    ).map(option => option.getAttribute('value'))
    expect(values).toContain('auto/glm-5.3')
  })
  expect(model()).toHaveValue('auto/kimi-k3.1-pro')
  fireEvent.click(screen.getByRole('button', { name: i18n.t('chat.clearModel', '恢复默认模型') }))
  expect(model()).toHaveValue('')
})
