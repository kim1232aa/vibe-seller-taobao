import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { bootApp } from '../test/appHarness'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('offers an imported pool account and submits its selection in a task conversation', async () => {
  window.history.replaceState(null, '', '/tasks/task-1')
  const profile = {
    id: 'chatgpt-pool:offline-id', name: 'ChatGPT 号池 / Plus · offline-id',
    backend: 'direct', api_format: 'openai', env: { OPENAI_MODEL: 'auto' },
  }
  const requests: unknown[] = []
  await bootApp({
    guideSeen: true,
    route: (url, init) => {
      if (url === '/api/profiles/chatgpt-pool') return { profiles: [profile] }
      if (url === '/api/tasks/task-1/messages' && init?.method === 'POST') {
        const input = JSON.parse(String(init.body))
        requests.push(input)
        return { ok: true, content: input.content, profile_id: input.profile_id }
      }
    },
  })
  await screen.findByRole('option', { name: profile.name })
  fireEvent.change(screen.getByRole('combobox', { name: i18n.t('chat.taskProvider') }), {
    target: { value: profile.id },
  })
  expect(screen.getByRole('combobox', { name: i18n.t('chat.taskModel') })).toHaveAttribute('placeholder', 'auto')
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Hello' } })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('tasks.send') }))
  await waitFor(() => expect(requests[0]).toMatchObject({ content: 'Hello', profile_id: profile.id }))
})
